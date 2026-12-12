import heapq
import random
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from huffman import DECODERS, decode_file, encode_file


def optimal_bits(data):
    """Independent oracle: each merge adds its weight to the total path cost."""
    weights = list(Counter(data).values())
    if len(weights) == 1:
        return len(data)  # A single symbol has a one-bit code in this format.
    heapq.heapify(weights)
    total = 0
    while len(weights) > 1:
        weight = heapq.heappop(weights) + heapq.heappop(weights)
        total += weight
        heapq.heappush(weights, weight)
    return total


class HuffmanTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.source = Path(directory.name) / "input"
        self.packed = Path(directory.name) / "packed"
        self.restored = Path(directory.name) / "restored"

    def roundtrip(self, data, mode):
        self.source.write_bytes(data)
        stats = encode_file(self.source, self.packed, mode)
        for decoder in DECODERS:
            decode_file(self.packed, self.restored, decoder=decoder)
            self.assertEqual(self.restored.read_bytes(), data)
        self.assertEqual(stats["compressed_bytes"], self.packed.stat().st_size)
        self.assertEqual(stats["payload_bits"], optimal_bits(data))
        return stats

    def test_course_demo(self):
        cases = [
            ("path", ["1", "01", "00"], 30),
            ("canonical", ["0", "10", "11"], 29),
        ]
        for mode, words, header_bytes in cases:
            with self.subTest(mode=mode):
                stats = self.roundtrip(b"AAAAABBC", mode)
                self.assertEqual(stats["codes"], list(zip(b"ABC", (5, 2, 1), words)))
                self.assertEqual(stats["payload_bits"], 11)
                self.assertEqual(stats["payload_bytes"], 2)
                self.assertEqual(stats["header_bytes"], header_bytes)

    def test_equal_weights_prefer_leaves_then_byte_order(self):
        # Merging bytes 0 and 1 produces a node tied with the leaf for byte 2.
        stats = self.roundtrip(bytes([2, 1, 2, 0]), "path")
        self.assertEqual(stats["codes"], [(0, 1, "10"), (1, 1, "11"), (2, 2, "0")])

    def test_boundaries_and_seeded_inputs(self):
        rng = random.Random(37)
        samples = [b"", b"a", b"\xff" * 65539, bytes(range(256)) * 257]
        samples.extend(bytes(rng.choices(range(k), k=5000)) for k in (3, 13, 67))
        for data in samples:
            with self.subTest(length=len(data), symbols=len(set(data))):
                path = self.roundtrip(data, "path")
                canonical = self.roundtrip(data, "canonical")
                lengths = [len(code) for _, _, code in path["codes"]]
                self.assertEqual(lengths, [len(code) for _, _, code in canonical["codes"]])
                self.assertEqual(path["header_bytes"] - canonical["header_bytes"],
                                 (sum(lengths) + 7) // 8)

    def test_malformed_input_preserves_existing_output(self):
        for mode in ("path", "canonical"):
            self.roundtrip(b"AAAAABBC", mode)
            valid = self.packed.read_bytes()
            corruptions = {
                "truncation": valid[:-1],
                "bad magic": b"X" + valid[1:],
                "extra byte": valid + b"\0",
                "nonzero padding": valid[:-1] + bytes([valid[-1] | 1]),
            }
            for label, damaged in corruptions.items():
                self.packed.write_bytes(damaged)
                for decoder in DECODERS:
                    with self.subTest(mode=mode, damage=label, decoder=decoder):
                        self.restored.write_bytes(b"existing output")
                        with self.assertRaises(ValueError):
                            decode_file(self.packed, self.restored, decoder=decoder)
                        self.assertEqual(self.restored.read_bytes(), b"existing output")

    def test_prefix_lookup_falls_back_for_long_codes_across_chunks(self):
        frequencies = [1, 1]
        for _ in range(10):
            frequencies.append(sum(frequencies[-2:]))
        data = bytearray(b"".join(bytes([s]) * count for s, count in enumerate(frequencies)))
        random.Random(127).shuffle(data)
        for mode in ("path", "canonical"):
            with self.subTest(mode=mode), patch("huffman.CHUNK_SIZE", 3):
                stats = self.roundtrip(data, mode)
                long_symbols = sum(count for _, count, word in stats["codes"] if len(word) > 8)
                self.assertGreater(long_symbols, 0)
                metrics = {}
                decode_file(self.packed, self.restored, stats=metrics)
                self.assertEqual(self.restored.read_bytes(), data)
                self.assertEqual(metrics["output_bytes"], len(data))
                self.assertGreater(metrics["prefix_hits"], 0)
                self.assertLessEqual(metrics["prefix_hits"], len(data) - long_symbols)

    def test_prefix_lookup_rejects_unassigned_branch(self):
        self.roundtrip(b"A" * 8, "canonical")
        valid = self.packed.read_bytes()
        self.packed.write_bytes(valid[:-1] + b"\x80")
        self.restored.write_bytes(b"existing output")
        with self.assertRaisesRegex(ValueError, "invalid bit sequence"):
            decode_file(self.packed, self.restored)
        self.assertEqual(self.restored.read_bytes(), b"existing output")


if __name__ == "__main__":
    unittest.main()
