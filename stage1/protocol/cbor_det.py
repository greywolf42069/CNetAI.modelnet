"""Deterministic CBOR encoder/decoder (RFC 8949 core deterministic encoding).

Subset only: unsigned int, bytes, text, array, map with int keys... actually
manifest schema uses text keys for human readability, but RFC8949 deterministic
ordering applies to whatever keys exist. Supported types:
  int (>= 0), bytes, str, list, dict.
Negative ints are rejected (not needed for schema v1) to keep the subset tight.
No floats, no tags, no indefinite-length items.
"""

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


def _decode_at(data: bytes, pos: int):
    if pos >= len(data):
        raise ValueError("truncated CBOR")
    ib = data[pos]
    pos += 1
    major = ib >> 5
    info = ib & 0x1F
    if info < 24:
        val = info
    elif info == 24:
        val = data[pos]
        pos += 1
    elif info == 25:
        val = int.from_bytes(data[pos:pos + 2], "big")
        pos += 2
    elif info == 26:
        val = int.from_bytes(data[pos:pos + 4], "big")
        pos += 4
    elif info == 27:
        val = int.from_bytes(data[pos:pos + 8], "big")
        pos += 8
    else:
        raise ValueError("indefinite-length / reserved info unsupported")
    if pos > len(data):
        raise ValueError("truncated CBOR head")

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
        out = []
        for _ in range(val):
            item, pos = _decode_at(data, pos)
            out.append(item)
        return out, pos
    if major == 5:
        out = {}
        for _ in range(val):
            k, pos = _decode_at(data, pos)
            v, pos = _decode_at(data, pos)
            if k in out:
                raise ValueError("duplicate map key")
            out[k] = v
        return out, pos
    raise ValueError(f"unsupported major type {major}")
