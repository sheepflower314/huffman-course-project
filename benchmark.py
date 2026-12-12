"""Run the course corpus serially and measure each codec in a fresh process."""

import argparse
import csv
import ctypes
import filecmp
import json
import platform
import subprocess
import sys
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter

from huffman import DECODERS, decode_file, encode_file


def peak_mib():
    """Peak resident memory of this process, including the Python runtime."""
    if sys.platform == "win32":
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
                (name, ctypes.c_size_t) for name in
                ("peak_ws", "ws", "peak_paged", "paged", "peak_nonpaged",
                 "nonpaged", "pagefile", "peak_pagefile")]

        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        ok = ctypes.windll.psapi.GetProcessMemoryInfo(
            wintypes.HANDLE(-1), ctypes.byref(counters), counters.cb)
        if not ok:
            raise ctypes.WinError()
        return counters.peak_ws / (1024 ** 2)
    import resource
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak / (1024 ** 2 if sys.platform == "darwin" else 1024)


def worker(action, mode, source, target, decoder=None):
    start = perf_counter()
    if action == "encode":
        values = encode_file(Path(source), Path(target), mode)
    else:
        values = {}
        decode_file(Path(source), Path(target), decoder=decoder or "bitwise",
                    stats=values if decoder else None)
    values[action + "_ms"] = (perf_counter() - start) * 1000
    values[action + "_peak_mib"] = peak_mib()
    values.pop("codes", None)
    print(json.dumps(values))


def measure(action, mode, source, target, decoder=None):
    command = [sys.executable, str(Path(__file__).resolve()), "_worker", action,
               mode, str(source), str(target)]
    if decoder:
        command.append(decoder)
    result = subprocess.run(command, check=True, stdout=subprocess.PIPE, text=True)
    return json.loads(result.stdout)


def course_samples(data, destination):
    filenames = ["demo_input.txt"] + [
        f"{size}_{suffix}" for size in ("medium_1MiB", "large_5MiB")
        for suffix in ("skewed.bin", "uniform.bin", "logs.txt")]
    samples = [data / name for name in filenames]
    for sample in samples:
        if not sample.is_file():
            raise FileNotFoundError(sample)
        if destination.exists() and destination.samefile(sample):
            raise ValueError("output collides with an input file")
    return samples


def run(data, destination, runs):
    samples = course_samples(data, destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    metrics = ("preprocess_ms", "encode_ms", "decode_ms", "encode_peak_mib", "decode_peak_mib")
    with TemporaryDirectory(dir=destination.parent) as scratch:
        scratch = Path(scratch)
        compressed, restored = scratch / "sample.huf", scratch / "restored"
        table = scratch / "benchmark.tsv"
        with table.open("w", encoding="utf-8", newline="") as output:
            writer = None
            for source in samples:
                measurements = {"path": [], "canonical": []}
                for repetition in range(runs):
                    order = ("path", "canonical") if repetition % 2 == 0 else ("canonical", "path")
                    for mode in order:
                        entry = measure("encode", mode, source, compressed)
                        entry.update(measure("decode", mode, compressed, restored))
                        if (compressed.stat().st_size != entry["compressed_bytes"] or
                                not filecmp.cmp(source, restored, shallow=False)):
                            raise ValueError(f"verification failed for {source.name} ({mode})")
                        filecmp.clear_cache()
                        measurements[mode].append(entry)
                if measurements["path"][0]["payload_bits"] != measurements["canonical"][0]["payload_bits"]:
                    raise ValueError(f"payload bit counts differ for {source.name}")
                for mode, entries in measurements.items():
                    row = {"file": source.name, "mode": mode, "runs": runs, **entries[0]}
                    for metric in metrics:
                        row[metric] = round(median(item[metric] for item in entries), 3)
                    row["roundtrip_ok"] = "true"
                    if writer is None:
                        writer = csv.DictWriter(output, row.keys(), delimiter="\t", lineterminator="\n")
                        writer.writeheader()
                    writer.writerow(row)
                print(f"{source.name}: both modes passed ({runs} runs)", flush=True)
        table.replace(destination)


def compare_decoders(data, destination, runs):
    samples = course_samples(data, destination)[1:]
    destination.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    with TemporaryDirectory(dir=destination.parent) as scratch:
        scratch = Path(scratch)
        packed, restored = scratch / "sample.huf", scratch / "restored"
        result = scratch / "decoder_benchmark.tsv"
        for source in samples:
            encoded = measure("encode", "canonical", source, packed)
            output_bytes = encoded["input_bytes"]
            measurements = {decoder: [] for decoder in DECODERS}
            for repetition in range(runs):
                order = DECODERS if repetition % 2 == 0 else reversed(DECODERS)
                for decoder in order:
                    entry = measure("decode", "canonical", packed, restored, decoder)
                    if entry["output_bytes"] != output_bytes or not filecmp.cmp(source, restored, shallow=False):
                        raise ValueError(f"verification failed for {source.name} ({decoder})")
                    filecmp.clear_cache()
                    measurements[decoder].append(entry)
            for decoder, entries in measurements.items():
                duration = median(entry["decode_ms"] for entry in entries)
                build_ms = None
                hits = entries[0]["prefix_hits"]
                if decoder == "table":
                    build_ms = round(median(entry["table_build_ms"] for entry in entries), 6)
                rows.append({"file": source.name, "encoding_mode": "canonical", "decoder": decoder,
                             "runs": runs, "output_bytes": output_bytes,
                             "compressed_bytes": encoded["compressed_bytes"], "payload_bits": encoded["payload_bits"],
                             "decode_ms": round(duration, 3),
                             "throughput_mib_s": round(output_bytes / 1024 ** 2 * 1000 / duration, 3),
                             "table_build_ms": build_ms, "prefix_hits": hits,
                             "prefix_hit_rate_pct": None if hits is None else round(100 * hits / output_bytes, 6),
                             "roundtrip_ok": "true"})
            print(f"{source.name}: both decoders passed ({runs} runs)", flush=True)
        with result.open("w", encoding="utf-8", newline="") as output:
            writer = csv.DictWriter(output, rows[0].keys(), delimiter="\t", lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        result.replace(destination)


if __name__ == "__main__":
    if sys.argv[1:2] == ["_worker"]:
        worker(*sys.argv[2:])
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("--data", type=Path, default=Path("student_data/04_huffman"))
        parser.add_argument("--out", type=Path)
        parser.add_argument("--runs", type=int, default=3)
        parser.add_argument("--compare-decoders", action="store_true",
                            help="compare table and bitwise decoding on the same canonical files")
        args = parser.parse_args()
        if args.runs < 1:
            parser.error("--runs must be positive")
        print(f"Python {platform.python_version()} / {platform.system()} {platform.version()}", flush=True)
        if args.compare_decoders:
            compare_decoders(args.data, args.out or Path("results/decoder_benchmark.tsv"), args.runs)
        else:
            run(args.data, args.out or Path("results/benchmark.tsv"), args.runs)
