"""Deterministic CBOR encoder/decoder (RFC 8949 core deterministic encoding).

Subset only: unsigned int, bytes, text, array, map. Manifest/statement
schemas use text keys; the encoder also accepts int keys (pinned golden
vector), and RFC 8949 deterministic ordering applies to whatever keys
exist. Supported types: int (>= 0), bytes, str, list, dict.
Negative ints are rejected (not needed for schema v1) to keep the subset tight.
No floats, no tags, no indefinite-length items.

The decoder is hostile-input safe (v0.3 gate M1): nesting is capped at
MAX_DEPTH (matching Go cbordet), non-canonical heads (overlong int /
length encodings) and non-canonical map-key order are refused, and
unhashable (array/map) map keys raise ValueError — never RecursionError,
TypeError, or IndexError — so verify paths that catch ValueError stay
fail-closed on adversarial envelopes. Deterministic is a decoder
property too: one value, one byte form.
"""

MAX_DEPTH = 64  # statements nest ~4 deep; refuse pathological input

from typing import Any


def _encode_head(major: int, value: int) -> bytes:
    if value < 0:
        raise ValueError("negative length/value unsupported")
    base = major << 5
    if value < 24:
        return bytes([base | value])
    if value < 1 << 8:
        return bytes([base | 24, value])
    if value < 1 << 16:
        return bytes([base | 25]) + value.to_bytes(2, "big")
    if value < 1 << 32:
        return bytes([base | 26]) + value.to_bytes(4, "big")
    if value < 1 << 64:
        return bytes([base | 27]) + value.to_bytes(8, "big")
    raise ValueError("integer too large for CBOR uint64")


def encode(obj: Any) -> bytes:
    if isinstance(obj, bool):
        raise ValueError("bool unsupported in subset")
    if isinstance(obj, int):
        if obj < 0:
            raise ValueError("negative ints unsupported in subset")
        return _encode_head(0, obj)
    if isinstance(obj, bytes):
        return _encode_head(2, len(obj)) + obj
    if isinstance(obj, str):
        data = obj.encode("utf-8")
        return _encode_head(3, len(data)) + data
    if isinstance(obj, (list, tuple)):
        return _encode_head(4, len(obj)) + b"".join(encode(i) for i in obj)
    if isinstance(obj, dict):
        # RFC 8949 deterministic ordering: keys sorted first by encoded length,
        # then bytewise lexicographic on the encoded key.
        encoded_keys = sorted(
            ((encode(k), k) for k in obj), key=lambda t: (len(t[0]), t[0])
        )
        out = _encode_head(5, len(obj))
        for ek, k in encoded_keys:
            out += ek + encode(obj[k])
        return out
    raise ValueError(f"unsupported type: {type(obj).__name__}")


def decode(data: bytes) -> Any:
    obj, end = _decode_at(data, 0)
    if end != len(data):
        raise ValueError("trailing bytes after CBOR item")
    return obj


def _decode_at(data: bytes, pos: int, depth: int = 0):
    if depth > MAX_DEPTH:
        raise ValueError("CBOR nesting too deep")
    if pos >= len(data):
        raise ValueError("truncated CBOR")
    ib = data[pos]
    pos += 1
    major = ib >> 5
    info = ib & 0x1F
    if info < 24:
        val = info
    elif info in (24, 25, 26, 27):
        n = 1 << (info - 24)          # 1, 2, 4, 8 head bytes
        if pos + n > len(data):
            raise ValueError("truncated CBOR head")
        val = int.from_bytes(data[pos:pos + n], "big")
        pos += n
        # Canonical head: the value must not fit a shorter encoding.
        if val < (24, 1 << 8, 1 << 16, 1 << 32)[info - 24]:
            raise ValueError("non-canonical CBOR head (overlong)")
    else:
        raise ValueError("indefinite-length / reserved info unsupported")

    if major == 0:
        return val, pos
    if major == 2:
        end = pos + val
        if end > len(data):
            raise ValueError("truncated bytes")
        return data[pos:end], end
    if major == 3:
        end = pos + val
        if end > len(data):
            raise ValueError("truncated text")
        return data[pos:end].decode("utf-8"), end
    if major == 4:
        if val > len(data) - pos:     # each item costs >= 1 byte
            raise ValueError("array length implausible")
        out = []
        for _ in range(val):
            item, pos = _decode_at(data, pos, depth + 1)
            out.append(item)
        return out, pos
    if major == 5:
        if val > len(data) - pos:     # each pair costs >= 2 bytes
            raise ValueError("map length implausible")
        out = {}
        prev_key_enc = None
        for _ in range(val):
            key_start = pos
            k, pos = _decode_at(data, pos, depth + 1)
            if not isinstance(k, (int, str, bytes)) or isinstance(k, bool):
                raise ValueError("unsupported map key type")
            # Canonical key order: strictly increasing by (encoded
            # length, encoded bytes) — duplicates fail this too.
            key_enc = data[key_start:pos]
            order = (len(key_enc), key_enc)
            if prev_key_enc is not None and order <= prev_key_enc:
                raise ValueError("map keys not in canonical order")
            prev_key_enc = order
            v, pos = _decode_at(data, pos, depth + 1)
            out[k] = v
        return out, pos
    raise ValueError(f"unsupported major type {major}")
