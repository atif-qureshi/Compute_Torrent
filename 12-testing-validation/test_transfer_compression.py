"""Hidden states shrink on the wire; everything Petals adds around them survives."""
import importlib.util
import unittest
from pathlib import Path

try:
    import hivemind  # noqa: F401
    import torch
except ImportError as exc:
    raise unittest.SkipTest(f"needs the pinned Petals runtime: {exc}")

PATH = Path(__file__).resolve().parents[1] / "08-provider-node/06-petals-runtime/model_adapter.py"
spec = importlib.util.spec_from_file_location("ct_transfer", PATH)
adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adapter)


class TransferTests(unittest.TestCase):
    def setUp(self):
        torch.manual_seed(1)
        self.hidden = torch.randn(1, 64, 1024)
        self.hidden[..., 5] *= 80  # Real models have outlier dimensions.

    def test_size_and_error_of_each_format(self):
        for mode, size, error in (("none", 4, 0), ("float16", 2, 1e-3), ("8bit", 1.25, .03)):
            codec = adapter.TransferCodec(mode)
            back = codec.unpack(codec.pack(self.hidden))
            self.assertLessEqual(codec.sent, self.hidden.numel() * size + 1200, mode)
            self.assertLessEqual(float((back - self.hidden).norm() / self.hidden.norm()), error, mode)
            self.assertEqual((codec.sent, codec.uncompressed), (codec.received, 2 * 4 * self.hidden.numel()))

    def test_dummy_and_integer_tensors_pass_through_every_format(self):
        for mode in adapter.TRANSFER_CODECS:
            codec = adapter.TransferCodec(mode)
            ids = torch.arange(6)
            self.assertTrue(torch.equal(codec.unpack(codec.pack(ids)), ids))
            self.assertEqual(codec.unpack(codec.pack(torch.empty(0))).numel(), 0)
            half = self.hidden.to(torch.bfloat16)
            back = codec.unpack(codec.pack(half)).float()
            self.assertLess(float((back - half.float()).norm() / half.float().norm()), .03)
            self.assertEqual(codec.mode, mode)

    def test_one_token_of_a_small_model_uses_float16_instead_of_a_bigger_8bit(self):
        codec = adapter.TransferCodec("8bit")
        codec.pack(self.hidden[:, :1])
        self.assertEqual(codec.sent, 2 * 1024)

    def test_missing_library_falls_back_instead_of_failing(self):
        codec = adapter.TransferCodec("8bit")
        real = codec._pack

        def broken(tensor, compression, **options):
            if compression == codec.types.BLOCKWISE_8BIT:
                raise ImportError("no bitsandbytes")
            return real(tensor, compression, **options)
        codec._pack = broken
        codec.unpack(codec.pack(self.hidden))
        self.assertEqual((codec.mode, codec.sent), ("float16", 2 * self.hidden.numel()))


if __name__ == "__main__":
    unittest.main()
