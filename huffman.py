"""Byte-oriented Huffman coding using tree-path or canonical codewords."""

from collections import Counter, deque
from contextlib import contextmanager
from dataclasses import dataclass
from os import fstat, replace
from pathlib import Path
from struct import Struct
from tempfile import NamedTemporaryFile
from time import perf_counter


CHUNK_SIZE = 64 * 1024
FIXED_HEADER = Struct(">4sBQQH")
MAGIC = b"HUF1"
MODE_IDS = {"path": 0, "canonical": 1}
DECODERS = ("table", "bitwise")
PREFIX_BITS = 8


@dataclass
class Node:
    weight: int
    symbol: int | None = None
    left: "Node | None" = None
    right: "Node | None" = None


def _tree_codes(frequencies):
    """A sorted leaf queue and a nondecreasing queue of merged nodes."""
    leaves = deque(Node(frequencies[s], s) for s in
                   sorted(frequencies, key=lambda s: (frequencies[s], s)))
    merged = deque()

    def take_min():
        if leaves and (not merged or leaves[0].weight <= merged[0].weight):
            return leaves.popleft()
        return merged.popleft()

    if not leaves:
        return {}
    while len(leaves) + len(merged) > 1:
        left = take_min()
        right = take_min()
        merged.append(Node(left.weight + right.weight, left=left, right=right))

    result = {}
    stack = [(take_min(), 0, 0)]
    while stack:
        node, value, length = stack.pop()
        if node.symbol is not None:
            result[node.symbol] = (value, max(1, length))
        else:
            stack.append((node.right, (value << 1) | 1, length + 1))
            stack.append((node.left, value << 1, length + 1))
    return result


def _canonical_codes(lengths):
    codes = {}
    next_code = previous_length = 0
    for symbol in sorted(lengths, key=lambda s: (lengths[s], s)):
        length = lengths[symbol]
        next_code <<= length - previous_length
        if next_code >= 1 << length:
            raise ValueError("code lengths exceed prefix-code capacity")
        codes[symbol] = (next_code, length)
        next_code += 1
        previous_length = length
    return codes


def _header(codes, mode, original_size, payload_bits):
    symbols = sorted(codes)
    header = bytearray(FIXED_HEADER.pack(
        MAGIC, MODE_IDS[mode], original_size, payload_bits, len(codes)))
    for symbol in symbols:
        header.extend((symbol, codes[symbol][1]))
    if mode == "path":
        # The on-disk tree-path codebook packs all codewords end to end.
        bits = "".join(format(codes[s][0], f"0{codes[s][1]}b") for s in symbols)
        for start in range(0, len(bits), 8):
            header.append(int(bits[start:start + 8].ljust(8, "0"), 2))
    return header


@contextmanager
def _output(target):
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = NamedTemporaryFile(dir=target.parent, prefix=".huf-", delete=False)
    try:
        with temporary:
            yield temporary
        replace(temporary.name, target)
    finally:
        Path(temporary.name).unlink(missing_ok=True)


def _paths(source, target):
    source, target = Path(source), Path(target)
    if target.exists() and source.samefile(target):
        raise ValueError("input and output refer to the same file")
    return source, target


def _write_payload(reader, writer, codes):
    lookup = [codes.get(symbol) for symbol in range(256)]
    pending = pending_length = 0
    for chunk in iter(lambda: reader.read(CHUNK_SIZE), b""):
        output = bytearray()
        for symbol in chunk:
            entry = lookup[symbol]
            if entry is None:
                raise ValueError("input changed between encoding passes")
            value, length = entry
            pending = (pending << length) | value
            pending_length += length
            while pending_length >= 8:
                pending_length -= 8
                output.append(pending >> pending_length)
                pending &= (1 << pending_length) - 1
        writer.write(output)
    if pending_length:
        writer.write(bytes([pending << (8 - pending_length)]))


def encode_file(source: Path, target: Path, mode: str) -> dict:
    """Write a self-contained HUF1 file and return frequency/code/size statistics."""
    if mode not in MODE_IDS:
        raise ValueError("mode must be path or canonical")
    source, target = _paths(source, target)
    started = perf_counter()
    with source.open("rb") as reader:
        before = fstat(reader.fileno())
        frequencies = Counter()
        for chunk in iter(lambda: reader.read(CHUNK_SIZE), b""):
            frequencies.update(chunk)
        original_size = sum(frequencies.values())
        codes = _tree_codes(frequencies)
        if mode == "canonical":
            codes = _canonical_codes({s: length for s, (_, length) in codes.items()})
        preprocess_ms = (perf_counter() - started) * 1000
        payload_bits = sum(frequencies[s] * length for s, (_, length) in codes.items())
        payload_bytes = (payload_bits + 7) // 8
        header = _header(codes, mode, original_size, payload_bits)
        reader.seek(0)
        with _output(target) as writer:
            writer.write(header)
            _write_payload(reader, writer, codes)
            after = fstat(reader.fileno())
            if (before.st_mtime_ns != after.st_mtime_ns or reader.tell() != original_size
                    or writer.tell() != len(header) + payload_bytes):
                raise ValueError("input changed between encoding passes")

    return {
        "codes": [(s, frequencies[s], format(codes[s][0], f"0{codes[s][1]}b"))
                  for s in sorted(codes)],
        "input_bytes": original_size,
        "distinct_symbols": len(codes),
        "payload_bits": payload_bits,
        "payload_bytes": payload_bytes,
        "header_bytes": len(header),
        "compressed_bytes": len(header) + payload_bytes,
        "preprocess_ms": preprocess_ms,
    }


def _read_exact(reader, size):
    data = reader.read(size)
    if len(data) != size:
        raise ValueError("truncated Huffman file")
    return data


def _read_header(reader):
    magic, mode, size, bits, count = FIXED_HEADER.unpack(_read_exact(reader, FIXED_HEADER.size))
    if magic != MAGIC or mode not in MODE_IDS.values() or count > 256:
        raise ValueError("invalid Huffman header")
    if (count == 0) != (size == 0) or count > size or (size == 0) != (bits == 0):
        raise ValueError("inconsistent symbol count or size")
    entries = _read_exact(reader, 2 * count)
    lengths = {}
    previous = -1
    for symbol, length in zip(entries[::2], entries[1::2]):
        if symbol <= previous or not length:
            raise ValueError("invalid symbol or code length")
        lengths[symbol] = length
        previous = symbol
    if lengths and not size * min(lengths.values()) <= bits <= size * max(lengths.values()):
        raise ValueError("payload length incompatible with code lengths")
    if mode == MODE_IDS["canonical"]:
        codes = _canonical_codes(lengths)
    else:
        table_bits = sum(lengths.values())
        table = _read_exact(reader, (table_bits + 7) // 8)
        value = int.from_bytes(table, "big")
        remaining = len(table) * 8
        codes = {}
        for symbol, length in lengths.items():
            remaining -= length
            codes[symbol] = ((value >> remaining) & ((1 << length) - 1), length)
        if value & ((1 << remaining) - 1):
            raise ValueError("nonzero codebook padding")
    if count == 1 and next(iter(codes.values())) != (0, 1):
        raise ValueError("invalid single-symbol code")
    return size, bits, codes


def _decode_tree(codes):
    # Nonnegative child entries point to internal nodes. Negative entries
    # encode leaves as ~symbol, and None marks an unassigned branch.
    nodes = [[None, None]]
    for symbol, (value, length) in codes.items():
        node = 0
        for shift in range(length - 1, -1, -1):
            side = (value >> shift) & 1
            child = nodes[node][side]
            if shift == 0:
                if child is not None:
                    raise ValueError("duplicate or overlapping codeword")
                nodes[node][side] = ~symbol
            else:
                if child is None:
                    child = len(nodes)
                    nodes[node][side] = child
                    nodes.append([None, None])
                if child < 0:
                    raise ValueError("a codeword is a prefix of another")
                node = child
    if len(codes) > 1 and len(nodes) != len(codes) - 1:
        raise ValueError("incomplete Huffman tree")
    return nodes


def _payload_chunks(reader, bits_left):
    while bits_left:
        chunk = _read_exact(reader, min(CHUNK_SIZE, (bits_left + 7) // 8))
        valid_bits = min(bits_left, len(chunk) * 8)
        padding = len(chunk) * 8 - valid_bits
        if padding and chunk[-1] & ((1 << padding) - 1):
            raise ValueError("nonzero payload padding")
        bits_left -= valid_bits
        yield chunk, valid_bits, bits_left == 0


def _read_payload(reader, writer, nodes, original_size, payload_bits):
    node = decoded = 0
    for chunk, bits_left, _ in _payload_chunks(reader, payload_bits):
        output = bytearray()
        for byte in chunk:
            count = min(bits_left, 8)
            for shift in range(7, 7 - count, -1):
                node = nodes[node][(byte >> shift) & 1]
                if node is None:
                    raise ValueError("invalid bit sequence")
                if node < 0:
                    output.append(~node)
                    node = 0
            bits_left -= count
        decoded += len(output)
        if decoded > original_size:
            raise ValueError("decoded length exceeds header")
        writer.write(output)
    if node != 0 or decoded != original_size or reader.read(1):
        raise ValueError("incomplete codeword, incorrect output length or trailing data")


def _prefix_table(codes):
    table = [None] * (1 << PREFIX_BITS)
    for symbol, (code, length) in codes.items():
        if length <= PREFIX_BITS:
            suffix_count = 1 << (PREFIX_BITS - length)
            start = code * suffix_count
            table[start:start + suffix_count] = [(symbol, length)] * suffix_count
    return table


def _read_payload_table(reader, writer, nodes, original_size, payload_bits, table):
    buffer = buffered = node = decoded = fallback_symbols = 0
    prefix_mask = (1 << PREFIX_BITS) - 1
    for chunk, bits_left, final_chunk in _payload_chunks(reader, payload_bits):
        output = bytearray()
        for byte in chunk:
            count = min(bits_left, 8)
            bits_left -= count
            buffer = (buffer << count) | (byte >> (8 - count))
            buffered += count
            # Keep up to seven bits for the next byte, except at end of input.
            minimum = 1 if final_chunk and bits_left == 0 else PREFIX_BITS
            while buffered >= minimum:
                if node == 0 and buffered >= PREFIX_BITS:
                    entry = table[(buffer >> (buffered - PREFIX_BITS)) & prefix_mask]
                    if entry is not None:
                        symbol, length = entry
                        output.append(symbol)
                        buffered -= length
                        continue
                # Long codes and the final short window use the validated tree.
                buffered -= 1
                node = nodes[node][(buffer >> buffered) & 1]
                if node is None:
                    raise ValueError("invalid bit sequence")
                if node < 0:
                    output.append(~node)
                    fallback_symbols += 1
                    node = 0
            buffer &= (1 << buffered) - 1
        decoded += len(output)
        if decoded > original_size:
            raise ValueError("decoded length exceeds header")
        writer.write(output)
    if node != 0 or decoded != original_size or reader.read(1):
        raise ValueError("incomplete codeword, incorrect output length or trailing data")
    return decoded - fallback_symbols


def decode_file(source: Path, target: Path, *, decoder: str = "table", stats: dict | None = None) -> None:
    """Restore an HUF1 file and populate optional decode metrics after success."""
    if decoder not in DECODERS:
        raise ValueError("decoder must be table or bitwise")
    source, target = _paths(source, target)
    prefix_hits = table_build_ms = None
    with source.open("rb") as reader:
        size, bits, codes = _read_header(reader)
        nodes = _decode_tree(codes)
        with _output(target) as writer:
            if decoder == "table":
                started = perf_counter()
                table = _prefix_table(codes)
                table_build_ms = (perf_counter() - started) * 1000
                prefix_hits = _read_payload_table(reader, writer, nodes, size, bits, table)
            else:
                _read_payload(reader, writer, nodes, size, bits)
    if stats is not None:
        stats.update(output_bytes=size, table_build_ms=table_build_ms, prefix_hits=prefix_hits)
