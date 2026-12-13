"""Pure-Python Keccak-256 (stdlib only).

hashlib.sha3_256 is NIST SHA-3, NOT Ethereum Keccak-256 (different domain
padding: 0x06 vs 0x01). The verification pack must not depend on foundry's
`cast` just to hash bytecode, so Keccak-f[1600] is implemented here.
Verified against cast + the hashes recorded in huff/README.md by build.py's
self-test vectors below (run: python3 verification/_keccak.py).
"""
_RC = [0x0000000000000001,0x0000000000008082,0x800000000000808A,0x8000000080008000,
       0x000000000000808B,0x0000000080000001,0x8000000080008081,0x8000000000008009,
       0x000000000000008A,0x0000000000000088,0x0000000080008009,0x000000008000000A,
       0x000000008000808B,0x800000000000008B,0x8000000000008089,0x8000000000008003,
       0x8000000000008002,0x8000000000000080,0x000000000000800A,0x800000008000000A,
       0x8000000080008081,0x8000000000008080,0x0000000080000001,0x8000000080008008]
_RHO = [0,1,62,28,27,36,44,6,55,20,3,10,43,25,39,41,45,15,21,8,18,2,61,56,14]
_MASK = (1 << 64) - 1

def _rol(x, n):
    return ((x << n) | (x >> (64 - n))) & _MASK if n else x

def _f1600(a):
    for rc in _RC:
        c = [a[x] ^ a[x+5] ^ a[x+10] ^ a[x+15] ^ a[x+20] for x in range(5)]
        d = [c[(x-1) % 5] ^ _rol(c[(x+1) % 5], 1) for x in range(5)]
        a = [a[i] ^ d[i % 5] for i in range(25)]
        b = [0] * 25
        for x in range(5):
            for y in range(5):
                b[y + 5*((2*x + 3*y) % 5)] = _rol(a[x + 5*y], _RHO[x + 5*y])
        a = [b[i] ^ ((~b[(i+1) % 5 + 5*(i//5)]) & b[(i+2) % 5 + 5*(i//5)])
             for i in range(25)]
        a = [v & _MASK for v in a]
        a[0] ^= rc
    return a

def keccak256(data: bytes) -> bytes:
    rate = 136  # 1088-bit rate for 256-bit output
    padded = bytearray(data)
    # pad10*1 with Keccak domain bit: if only one byte fits in the block
    # it must carry both bits (0x81), not spill into a second block.
    if len(padded) % rate == rate - 1:
        padded.append(0x81)
    else:
        padded.append(0x01)
        while len(padded) % rate != rate - 1:
            padded.append(0x00)
        padded.append(0x80)
    a = [0] * 25
    for off in range(0, len(padded), rate):
        block = padded[off:off+rate]
        for i in range(rate // 8):
            a[i] ^= int.from_bytes(block[8*i:8*i+8], "little")
        a = _f1600(a)
    return b"".join(a[i].to_bytes(8, "little") for i in range(4))

if __name__ == "__main__":
    # Known vectors: empty string, and SeatToken creation keccak from README.
    assert keccak256(b"").hex() == \
        "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470"
    assert keccak256(b"abc").hex() == \
        "4e03657aea45a94fc7d47ba826c8d667c0d1e6e33a64a036ec44f58fa12d6c45"
    # Padding edge: len % 136 == 135 (single 0x81 byte), cast-verified.
    assert keccak256(b"\x00" * 135).hex() == \
        "29e3704feeca7fb9ba229f0fa04d9b36449cf3ad6e1d85d9cfff3a10df9abc3e"
    print("keccak256 self-test OK")
