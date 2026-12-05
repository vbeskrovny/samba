"""NT password hash: MD4 over the UTF-16LE password.

OpenSSL 3 no longer offers MD4 by default, so hashlib can't be used here.
"""

import struct

_MASK = 0xFFFFFFFF
_ROUNDS = (
    (lambda x, y, z: (x & y) | (~x & z), 0x00000000, (3, 7, 11, 19),
     (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15)),
    (lambda x, y, z: (x & y) | (x & z) | (y & z), 0x5A827999, (3, 5, 9, 13),
     (0, 4, 8, 12, 1, 5, 9, 13, 2, 6, 10, 14, 3, 7, 11, 15)),
    (lambda x, y, z: x ^ y ^ z, 0x6ED9EBA1, (3, 9, 11, 15),
     (0, 8, 4, 12, 2, 10, 6, 14, 1, 9, 5, 13, 3, 11, 7, 15)),
)


def md4(data: bytes) -> bytes:
    padded = data + b"\x80" + b"\x00" * ((55 - len(data)) % 64)
    padded += struct.pack("<Q", len(data) * 8)
    state = [0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476]
    for offset in range(0, len(padded), 64):
        words = struct.unpack("<16I", padded[offset:offset + 64])
        a, b, c, d = state
        for func, constant, shifts, order in _ROUNDS:
            for step, index in enumerate(order):
                total = (a + func(b, c, d) + words[index] + constant) & _MASK
                shift = shifts[step % 4]
                rotated = ((total << shift) | (total >> (32 - shift))) & _MASK
                a, b, c, d = d, rotated, b, c
        state = [(old + new) & _MASK for old, new in zip(state, (a, b, c, d))]
    return struct.pack("<4I", *state)


def nt_hash(password: str) -> str:
    return md4(password.encode("utf-16-le")).hex().upper()
