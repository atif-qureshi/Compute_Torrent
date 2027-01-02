"""Validate Petals' concrete distributed block adapter before probing capacity."""

ADAPTERS = {
    "bloom": {"id": "petals-bloom-v1", "block_prefixes": {"h"}},
    "llama": {"id": "petals-llama-v1", "block_prefixes": {"model.layers", "layers", "h"}},
}


def refuse_pickle_weights():
    """Stop torch.load: a pickle checkpoint (.bin/.pt) can run code while it is loaded.

    The coordinator already refuses such models. This also covers every fallback inside
    Petals and Transformers on the computer that would run the code.
    """
    import torch

    def refused(*args, **kwargs):
        raise RuntimeError("Pickle weights (.bin/.pt) are refused because loading them can run code. "
                           "Use a model with .safetensors weights.")

    torch.load = refused


def inspect_distributed_config(config):
    model_type = str(getattr(config, "model_type", "") or "").lower()
    adapter = ADAPTERS.get(model_type)
    if adapter is None:
        supported = ", ".join(sorted(ADAPTERS))
        raise ValueError(
            f"Petals capacity probe does not support model type '{model_type or 'unknown'}'; "
            f"supported types: {supported}"
        )
    block_prefix = str(getattr(config, "block_prefix", "") or "")
    if block_prefix not in adapter["block_prefixes"]:
        raise ValueError(
            f"Petals adapter {adapter['id']} resolved unsupported block prefix "
            f"'{block_prefix or 'missing'}'"
        )
    layers = getattr(config, "num_hidden_layers", None)
    hidden_size = getattr(config, "hidden_size", None)
    heads = getattr(config, "num_attention_heads", None)
    kv_groups = getattr(config, "num_key_value_groups", None)
    if type(layers) is not int or layers <= 0 or type(hidden_size) is not int or hidden_size <= 0:
        raise ValueError(f"Petals adapter {adapter['id']} returned invalid layer/hidden-size metadata")
    if type(heads) is not int or heads <= 0 or hidden_size % heads:
        raise ValueError(f"Petals adapter {adapter['id']} returned invalid attention head metadata")
    if type(kv_groups) is not int or kv_groups <= 0:
        raise ValueError(f"Petals adapter {adapter['id']} returned invalid KV grouping value")
    return {
        "adapter_id": adapter["id"],
        "model_type": model_type,
        "block_prefix": block_prefix,
        "num_hidden_layers": layers,
        "hidden_size": hidden_size,
        "num_attention_heads": heads,
        "num_key_value_groups": kv_groups,
        "num_key_value_heads": heads // kv_groups,
        "head_dim": hidden_size // heads,
    }


# CUDA itself needs memory that PyTorch cannot cap; rent_limits.py plans with the same amount.
CUDA_OVERHEAD_MIB = 512


def limit_vram(limit_mib):
    """Cap this process at the GPU memory its owner rents out, and prove that it holds.

    Docker cannot limit GPU memory. Returns the bytes PyTorch may use. This starts
    CUDA in this process, so call it after forking helpers that must not inherit it.
    """
    import torch
    total = torch.cuda.get_device_properties(0).total_memory
    allowed = min(int(limit_mib) * 2**20, total) - CUDA_OVERHEAD_MIB * 2**20
    if allowed <= 0:
        raise RuntimeError(f"A GPU memory limit of {limit_mib} MiB is too small")
    torch.cuda.set_per_process_memory_fraction(allowed / total, 0)
    try:
        torch.empty(allowed + 64 * 2**20, dtype=torch.uint8, device="cuda:0")
    except torch.cuda.OutOfMemoryError:
        return allowed
    raise RuntimeError(f"The GPU memory limit of {limit_mib} MiB is not enforced")


# name -> (dtype of activations, KV cache and unquantized weights; Petals QuantType)
WEIGHT_FORMATS = {
    "float32": ("float32", "NONE"),
    "bfloat16": ("bfloat16", "NONE"),
    "float16": ("float16", "NONE"),
    "int8": ("float16", "INT8"),  # LLM.int8(), as in the Petals paper
    "nf4": ("float16", "NF4"),  # 4-bit, as in QLoRA
}
CPU_FORMATS = ("float32", "bfloat16")  # bitsandbytes and float16 kernels need CUDA.


def weight_format(spec, device):
    """Return (name, dtype name, quant type name) the coordinator asked for."""
    name = spec.get("weights") or "float32"
    if name not in WEIGHT_FORMATS or (device == "cpu" and name not in CPU_FORMATS):
        raise ValueError(f"Weight format {name!r} cannot run on {device}")
    return (name, *WEIGHT_FORMATS[name])


# What the coordinator can ask for, and the hivemind codec behind it.
TRANSFER_CODECS = {
    "none": "NONE",
    "float16": "FLOAT16",
    "8bit": "BLOCKWISE_8BIT",  # Dynamic blockwise quantization, as in the Petals paper.
}


class TransferCodec:
    """Compress hidden states on their way out and count the bytes both ways.

    Petals applies one codec to every tensor of a request, but the dummy integer
    tensors it adds cannot be float-compressed, and bfloat16 has no codec, so
    neither can simply be switched on.
    """

    def __init__(self, mode):
        from hivemind import deserialize_torch_tensor, serialize_torch_tensor
        from hivemind.proto.runtime_pb2 import CompressionType
        self.mode = mode if mode in TRANSFER_CODECS else "none"
        self.types = CompressionType
        self._pack, self._unpack = serialize_torch_tensor, deserialize_torch_tensor
        self.sent = self.received = self.uncompressed = 0

    def _codec(self, values):
        # 8-bit adds a 1 KiB table to every 4096 values, so for one token of a
        # small model float16 is no larger and more exact.
        name = TRANSFER_CODECS[self.mode]
        if self.mode == "8bit" and values <= 1024 * -(-values // 4096):
            name = "FLOAT16"
        return getattr(self.types, name)

    def pack(self, tensor, compression=None, **options):
        import torch
        while self.mode != "none" and tensor.is_floating_point() and tensor.numel():
            try:
                message = self._pack(tensor.float() if tensor.dtype == torch.bfloat16 else tensor,
                                     self._codec(tensor.numel()), **options)
                self.sent += len(message.buffer)
                self.uncompressed += tensor.numel() * 4
                return message
            except Exception as exc:  # For example bitsandbytes is missing.
                weaker = "float16" if self.mode == "8bit" else "none"
                print(f"[ct-transfer] {self.mode} compression is unavailable ({type(exc).__name__}: {exc}); "
                      f"using {weaker}", flush=True)
                self.mode = weaker
        message = self._pack(tensor, self.types.NONE, **options)
        self.sent += len(message.buffer)
        self.uncompressed += tensor.numel() * (4 if tensor.is_floating_point() else tensor.element_size())
        return message

    def unpack(self, message):
        tensor = self._unpack(message)
        self.received += len(message.buffer)
        self.uncompressed += tensor.numel() * (4 if tensor.is_floating_point() else tensor.element_size())
        return tensor

    def install(self, module):
        """Use this codec for everything `module` sends and receives."""
        module.serialize_torch_tensor = self.pack
        module.deserialize_torch_tensor = self.unpack
        return self
