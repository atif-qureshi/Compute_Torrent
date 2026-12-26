"""Tests for Complete Pre-Submit Model Preflight (#9)."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "orchestrator" / "app"))

from model_architectures import inspect_hf_config, validate_checkpoint_weights


class ModelPreflightTests(unittest.TestCase):
    def test_accepts_valid_llama_and_bloom_configs(self):
        llama = inspect_hf_config({
            "model_type": "llama",
            "architectures": ["LlamaForCausalLM"],
            "num_hidden_layers": 24,
            "hidden_size": 2048,
            "num_attention_heads": 32,
            "num_key_value_heads": 8,
            "torch_dtype": "bfloat16",
        })
        self.assertEqual(llama["adapter_id"], "petals-llama-v1")
        self.assertEqual(llama["head_dim"], 64)

        bloom = inspect_hf_config({
            "model_type": "bloom",
            "architectures": ["BloomForCausalLM"],
            "n_layer": 24,
            "n_embed": 1024,
            "num_attention_heads": 16,
            "torch_dtype": "float16",
        })
        self.assertEqual(bloom["adapter_id"], "petals-bloom-v1")
        self.assertEqual(bloom["hidden_size"], 1024)
        self.assertEqual(bloom["head_dim"], 64)

    def test_rejects_prequantized_gptq_awq_and_unsupported_dtype(self):
        with self.assertRaisesRegex(ValueError, "Unsupported pre-quantized checkpoint format 'gptq'"):
            inspect_hf_config({
                "model_type": "llama",
                "architectures": ["LlamaForCausalLM"],
                "num_hidden_layers": 24,
                "hidden_size": 2048,
                "num_attention_heads": 32,
                "quantization_config": {"quant_method": "gptq"},
            })

        with self.assertRaisesRegex(ValueError, "Unsupported model torch_dtype 'fp8'"):
            inspect_hf_config({
                "model_type": "llama",
                "architectures": ["LlamaForCausalLM"],
                "num_hidden_layers": 24,
                "hidden_size": 2048,
                "num_attention_heads": 32,
                "torch_dtype": "fp8",
            })

    def test_validate_checkpoint_weights_accepts_safetensors_and_rejects_gguf_only(self):
        ok = validate_checkpoint_weights([
            {"rfilename": "model-00001-of-00002.safetensors", "size": 4_000_000_000},
            {"rfilename": "model-00002-of-00002.safetensors", "size": 2_000_000_000},
        ], "org/sharded")
        self.assertEqual(ok["weight_format"], "safetensors")
        self.assertEqual(ok["weight_file_count"], 2)
        self.assertEqual(ok["weights_bytes"], 6_000_000_000)

        with self.assertRaisesRegex(ValueError, "only contains GGUF weights"):
            validate_checkpoint_weights([{"rfilename": "model.Q4_K_M.gguf", "size": 1_000_000}], "org/gguf-only")

        with self.assertRaisesRegex(ValueError, "no non-empty|does not expose any non-empty"):
            validate_checkpoint_weights([{"rfilename": "README.md", "size": 500}], "org/empty")


if __name__ == "__main__":
    unittest.main()
