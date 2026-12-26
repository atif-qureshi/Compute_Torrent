"""Coordinator-side preflight adapters for Petals-supported HF architectures.

Petals executes the model-specific block implementation. This registry validates
the Hub config early and supplies the coordinator with canonical shape metadata.
"""
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ArchitectureAdapter:
    model_type: str
    architecture_names: frozenset[str]
    adapter_id: str
    block_prefixes: tuple[str, ...]


ADAPTERS = {
    "bloom": ArchitectureAdapter(
        model_type="bloom",
        architecture_names=frozenset({"BloomForCausalLM"}),
        adapter_id="petals-bloom-v1",
        block_prefixes=("h",),
    ),
    "llama": ArchitectureAdapter(
        model_type="llama",
        architecture_names=frozenset({"LlamaForCausalLM"}),
        adapter_id="petals-llama-v1",
        block_prefixes=("model.layers", "layers", "h"),
    ),
}


_SUPPORTED_DTYPES = {"", "unknown", "float32", "float16", "bfloat16", "fp32", "fp16", "bf16"}
_UNSUPPORTED_QUANT_METHODS = {"gptq", "awq", "exl2", "fp8", "gguf", "mlx", "aqlm", "eetq", "hqq", "marlin"}


def validate_checkpoint_weights(siblings: Any, repo_name: str = "model") -> dict:
    """Verify Hugging Face sibling metadata contains Petals-loadable checkpoint weights."""
    items = [s for s in (siblings or ()) if isinstance(s, dict)]
    st_files = [
        (str(s["rfilename"]), int(s["size"]))
        for s in items
        if str(s.get("rfilename", "")).endswith(".safetensors")
        and isinstance(s.get("size"), int) and not isinstance(s.get("size"), bool) and s["size"] > 0
    ]
    bin_files = [
        (str(s["rfilename"]), int(s["size"]))
        for s in items
        if str(s.get("rfilename", "")).endswith(".bin")
        and isinstance(s.get("size"), int) and not isinstance(s.get("size"), bool) and s["size"] > 0
    ]
    if st_files:
        return {
            "weight_format": "safetensors",
            "weight_file_count": len(st_files),
            "weights_bytes": sum(sz for _, sz in st_files),
        }
    if bin_files:
        return {
            "weight_format": "pytorch_bin",
            "weight_file_count": len(bin_files),
            "weights_bytes": sum(sz for _, sz in bin_files),
        }
    names = [str(s.get("rfilename", "")).lower() for s in items]
    if any(n.endswith(".gguf") for n in names):
        raise ValueError(
            f"Model '{repo_name}' only contains GGUF weights; Petals requires unquantized .safetensors or .bin checkpoint weights"
        )
    if any(n.endswith(".onnx") for n in names):
        raise ValueError(
            f"Model '{repo_name}' only contains ONNX weights; Petals requires .safetensors or .bin checkpoint weights"
        )
    raise ValueError(
        f"Model '{repo_name}' does not expose any non-empty .safetensors or .bin checkpoint weight files"
    )


def inspect_hf_config(config: Any) -> dict:
    """Validate a Hugging Face config object and return normalized metadata."""
    if not isinstance(config, dict):
        raise ValueError("Model config must be a JSON object")
    qcfg = config.get("quantization_config")
    if isinstance(qcfg, dict):
        qmethod = str(qcfg.get("quant_method") or qcfg.get("quant_type") or "").strip().lower()
        if qmethod in _UNSUPPORTED_QUANT_METHODS:
            raise ValueError(
                f"Unsupported pre-quantized checkpoint format '{qmethod}'; "
                "Petals runtime requires unquantized float16/bfloat16/float32 weights"
            )
    raw_dtype = str(config.get("torch_dtype") or "unknown").strip().lower()
    if raw_dtype not in _SUPPORTED_DTYPES:
        raise ValueError(
            f"Unsupported model torch_dtype '{raw_dtype}'; supported dtypes: float32, float16, bfloat16"
        )
    architectures = config.get("architectures")
    if not isinstance(architectures, list) or not architectures or not all(isinstance(x, str) for x in architectures):
        raise ValueError("Model config is missing a valid architectures list")
    model_type = str(config.get("model_type") or "").strip().lower()
    # A few Llama-format checkpoints omit model_type even though they declare
    # the standard LlamaForCausalLM architecture. Infer only when exactly one
    # registered adapter matches; never guess among multiple model families.
    if not model_type:
        inferred = [name for name, candidate in ADAPTERS.items()
                    if candidate.architecture_names.intersection(architectures)]
        if len(inferred) == 1:
            model_type = inferred[0]
    adapter = ADAPTERS.get(model_type)
    if adapter is None:
        supported = ", ".join(sorted(ADAPTERS))
        raise ValueError(f"Petals runtime does not support model type '{model_type or 'unknown'}'; supported types: {supported}")
    matched = sorted(adapter.architecture_names.intersection(architectures))
    if not matched:
        raise ValueError(
            f"Petals adapter '{adapter.adapter_id}' does not support architecture(s) "
            f"{', '.join(architectures)}"
        )
    # BLOOM's Transformers config uses the original names `n_layer`, `n_embed`,
    # and `n_head`; Llama-style configs generally use `num_hidden_layers`,
    # `hidden_size`, and `num_attention_heads`. Normalize both forms before
    # capacity planning.
    layers_value = config.get("num_hidden_layers")
    if layers_value is None:
        layers_value = config.get("n_layer")
    hidden_value = config.get("hidden_size")
    if hidden_value is None:
        hidden_value = config.get("n_embed")
    if hidden_value is None:
        hidden_value = config.get("d_model")
    heads_value = config.get("num_attention_heads")
    if heads_value is None:
        heads_value = config.get("n_head")
    try:
        layers = int(layers_value)
        hidden_size = int(hidden_value)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "Model config must define integer num_hidden_layers (or n_layer) and hidden_size (or n_embed)"
        ) from exc
    if layers <= 0 or hidden_size <= 0:
        raise ValueError("Model config layer count and hidden size must be positive")
    num_heads = heads_value
    num_kv_heads = config.get("num_key_value_heads", num_heads)
    try:
        num_heads, num_kv_heads = int(num_heads), int(num_kv_heads)
    except (TypeError, ValueError) as exc:
        raise ValueError("Model config must define valid attention head counts") from exc
    if num_heads <= 0 or num_kv_heads <= 0 or hidden_size % num_heads:
        raise ValueError("Model config has invalid attention head dimensions")
    if num_heads % num_kv_heads:
        raise ValueError("Model config attention heads must be divisible by KV heads")
    return {
        "adapter_id": adapter.adapter_id,
        "model_type": model_type,
        "architecture": matched[0],
        "layers": layers,
        "hidden_size": hidden_size,
        "num_attention_heads": num_heads,
        "num_key_value_heads": num_kv_heads,
        "head_dim": hidden_size // num_heads,
        "block_prefixes": list(adapter.block_prefixes),
        "dtype": str(config.get("torch_dtype") or "unknown"),
    }
