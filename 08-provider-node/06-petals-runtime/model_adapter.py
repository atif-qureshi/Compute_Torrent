"""Validate Petals' concrete distributed block adapter before probing capacity."""

ADAPTERS = {
    "bloom": {"id": "petals-bloom-v1", "block_prefixes": {"h"}},
    "llama": {"id": "petals-llama-v1", "block_prefixes": {"model.layers", "layers", "h"}},
}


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
