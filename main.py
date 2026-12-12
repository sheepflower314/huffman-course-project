"""Command-line interface for the course Huffman compressor."""

import argparse
import csv
import filecmp
import sys
from itertools import combinations
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from time import perf_counter

from huffman import DECODERS, MODE_IDS, decode_file, encode_file


def write_tsv(path, columns, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = NamedTemporaryFile(mode="w", encoding="utf-8", newline="",
                                dir=path.parent, prefix=".tsv-", delete=False)
    temporary = Path(stream.name)
    try:
        with stream:
            writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
            writer.writerow(columns)
            writer.writerows(rows)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def distinct_paths(paths):
    for first, second in combinations((p for p in paths if p is not None), 2):
        if first.resolve() == second.resolve() or (
                first.exists() and second.exists() and first.samefile(second)):
            raise ValueError(f"input and outputs must have distinct paths: {first}, {second}")


def execute(args):
    if args.command == "decode":
        distinct_paths([args.input, args.out, args.stats])
        metrics = {} if args.stats else None
        started = perf_counter()
        decode_file(args.input, args.out, decoder=args.decoder, stats=metrics)
        seconds = perf_counter() - started
        if metrics is not None:
            size = metrics["output_bytes"]
            hits = metrics["prefix_hits"]
            build_ms = metrics["table_build_ms"]
            row = {"file": args.input.name, "decoder": args.decoder, "output_bytes": size,
                   "decode_ms": round(seconds * 1000, 3),
                   "throughput_mib_s": round(size / (1024 ** 2 * seconds), 3),
                   "table_build_ms": None if build_ms is None else round(build_ms, 3),
                   "prefix_hits": hits,
                   "prefix_hit_rate_pct": None if hits is None or not size else round(100 * hits / size, 6)}
            write_tsv(args.stats, row.keys(), [row.values()])
        print(f"Restored {args.out.stat().st_size} bytes to {args.out}")
        return

    distinct_paths([args.input, args.out, args.stats, args.codes])
    started = perf_counter()
    result = encode_file(args.input, args.out, args.mode)
    encode_ms = (perf_counter() - started) * 1000
    codes = result.pop("codes")
    if args.stats:
        with TemporaryDirectory(dir=args.out.parent) as scratch:
            restored = Path(scratch) / "restored"
            started = perf_counter()
            decode_file(args.out, restored)
            decode_ms = (perf_counter() - started) * 1000
            if not filecmp.cmp(args.input, restored, shallow=False):
                raise ValueError("round-trip verification failed")
        result["preprocess_ms"] = round(result["preprocess_ms"], 3)
        row = {"file": args.input.name, "mode": args.mode, **result,
               "encode_ms": round(encode_ms, 3), "decode_ms": round(decode_ms, 3),
               "roundtrip_ok": "true"}
        write_tsv(args.stats, row.keys(), [row.values()])
    if args.codes:
        write_tsv(args.codes, ("byte", "frequency", "code"), codes)
    print(f"{args.mode}: {result['input_bytes']} input bytes, "
          f"{result['payload_bits']} payload bits, {result['header_bytes']} header bytes, "
          f"{result['compressed_bytes']} bytes on disk")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    encode = commands.add_parser("encode", help="compress raw input bytes")
    encode.add_argument("--mode", choices=MODE_IDS, default="path")
    encode.add_argument("--codes", type=Path, help="write byte, frequency and code as TSV")
    encode.add_argument("--stats", type=Path, help="verify by decoding, then write a TSV")
    decode = commands.add_parser("decode", help="restore using only the HUF1 file")
    decode.add_argument("--decoder", choices=DECODERS, default="table",
                        help="use the 8-bit prefix table (default) or the bitwise reference decoder")
    decode.add_argument("--stats", type=Path, help="write decoding time, throughput and prefix-table metrics as TSV")
    for command in (encode, decode):
        command.add_argument("input", type=Path)
        command.add_argument("--out", type=Path, required=True)
    try:
        execute(parser.parse_args())
    except (OSError, ValueError) as exc:
        print(f"huffman: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
