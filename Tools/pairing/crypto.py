"""Pure-Python cryptographic primitives for Muse Community Pairing v5.

Implements:
- AES-128 / AES-192 / AES-256 block cipher (FIPS 197)
- AES-GCM authenticated encryption (NIST SP 800-38D)
- HKDF-SHA256 (RFC 5869) using Python's stdlib hashlib/hmac
- NIST P-256 (secp256r1) ECDH key agreement

Zero external dependencies so protocol and crypto tests run with stdlib only.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets


class CryptoError(Exception):
    """Raised on invalid keys, malformed inputs, or failed GCM authentication."""


# ---------------------------------------------------------------------------
# AES (FIPS 197)
# ---------------------------------------------------------------------------

_SBOX: tuple[int, ...] = (
    0x63, 0x7C, 0x77, 0x7B, 0xF2, 0x6B, 0x6F, 0xC5, 0x30, 0x01, 0x67, 0x2B, 0xFE, 0xD7, 0xAB, 0x76,
    0xCA, 0x82, 0xC9, 0x7D, 0xFA, 0x59, 0x47, 0xF0, 0xAD, 0xD4, 0xA2, 0xAF, 0x9C, 0xA4, 0x72, 0xC0,
    0xB7, 0xFD, 0x93, 0x26, 0x36, 0x3F, 0xF7, 0xCC, 0x34, 0xA5, 0xE5, 0xF1, 0x71, 0xD8, 0x31, 0x15,
    0x04, 0xC7, 0x23, 0xC3, 0x18, 0x96, 0x05, 0x9A, 0x07, 0x12, 0x80, 0xE2, 0xEB, 0x27, 0xB2, 0x75,
    0x09, 0x83, 0x2C, 0x1A, 0x1B, 0x6E, 0x5A, 0xA0, 0x52, 0x3B, 0xD6, 0xB3, 0x29, 0xE3, 0x2F, 0x84,
    0x53, 0xD1, 0x00, 0xED, 0x20, 0xFC, 0xB1, 0x5B, 0x6A, 0xCB, 0xBE, 0x39, 0x4A, 0x4C, 0x58, 0xCF,
    0xD0, 0xEF, 0xAA, 0xFB, 0x43, 0x4D, 0x33, 0x85, 0x45, 0xF9, 0x02, 0x7F, 0x50, 0x3C, 0x9F, 0xA8,
    0x51, 0xA3, 0x40, 0x8F, 0x92, 0x9D, 0x38, 0xF5, 0xBC, 0xB6, 0xDA, 0x21, 0x10, 0xFF, 0xF3, 0xD2,
    0xCD, 0x0C, 0x13, 0xEC, 0x5F, 0x97, 0x44, 0x17, 0xC4, 0xA7, 0x7E, 0x3D, 0x64, 0x5D, 0x19, 0x73,
    0x60, 0x81, 0x4F, 0xDC, 0x22, 0x2A, 0x90, 0x88, 0x46, 0xEE, 0xB8, 0x14, 0xDE, 0x5E, 0x0B, 0xDB,
    0xE0, 0x32, 0x3A, 0x0A, 0x49, 0x06, 0x24, 0x5C, 0xC2, 0xD3, 0xAC, 0x62, 0x91, 0x95, 0xE4, 0x79,
    0xE7, 0xC8, 0x37, 0x6D, 0x8D, 0xD5, 0x4E, 0xA9, 0x6C, 0x56, 0xF4, 0xEA, 0x65, 0x7A, 0xAE, 0x08,
    0xBA, 0x78, 0x25, 0x2E, 0x1C, 0xA6, 0xB4, 0xC6, 0xE8, 0xDD, 0x74, 0x1F, 0x4B, 0xBD, 0x8B, 0x8A,
    0x70, 0x3E, 0xB5, 0x66, 0x48, 0x03, 0xF6, 0x0E, 0x61, 0x35, 0x57, 0xB9, 0x86, 0xC1, 0x1D, 0x9E,
    0xE1, 0xF8, 0x98, 0x11, 0x69, 0xD9, 0x8E, 0x94, 0x9B, 0x1E, 0x87, 0xE9, 0xCE, 0x55, 0x28, 0xDF,
    0x8C, 0xA1, 0x89, 0x0D, 0xBF, 0xE6, 0x42, 0x68, 0x41, 0x99, 0x2D, 0x0F, 0xB0, 0x54, 0xBB, 0x16,
)

_RCON: tuple[int, ...] = (0x00, 0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)


def _xtime(a: int) -> int:
    return ((a << 1) ^ 0x1B) & 0xFF if (a & 0x80) else (a << 1)


def _expand_key(key: bytes) -> list[bytes]:
    if len(key) not in (16, 24, 32):
        raise CryptoError("AES key must be 16, 24, or 32 bytes")
    nk = len(key) // 4
    nr = nk + 6
    words = [list(key[i : i + 4]) for i in range(0, len(key), 4)]
    total_words = 4 * (nr + 1)
    for i in range(nk, total_words):
        temp = words[i - 1][:]
        if i % nk == 0:
            temp = [_SBOX[temp[1]] ^ _RCON[i // nk], _SBOX[temp[2]], _SBOX[temp[3]], _SBOX[temp[0]]]
        elif nk > 6 and i % nk == 4:
            temp = [_SBOX[b] for b in temp]
        prev = words[i - nk]
        words.append([prev[j] ^ temp[j] for j in range(4)])
    return [bytes(b for w in words[r * 4 : (r + 1) * 4] for b in w) for r in range(nr + 1)]


def _aes_encrypt_block_with_rkeys(round_keys: list[bytes], block: bytes) -> bytes:
    if len(block) != 16:
        raise CryptoError("AES block must be 16 bytes")
    rk0 = round_keys[0]
    s = [block[i] ^ rk0[i] for i in range(16)]
    nr = len(round_keys) - 1
    for r in range(1, nr):
        # SubBytes + ShiftRows
        t = [
            _SBOX[s[0]], _SBOX[s[5]], _SBOX[s[10]], _SBOX[s[15]],
            _SBOX[s[4]], _SBOX[s[9]], _SBOX[s[14]], _SBOX[s[3]],
            _SBOX[s[8]], _SBOX[s[13]], _SBOX[s[2]], _SBOX[s[7]],
            _SBOX[s[12]], _SBOX[s[1]], _SBOX[s[6]], _SBOX[s[11]],
        ]
        # MixColumns + AddRoundKey
        rk = round_keys[r]
        for c in range(0, 16, 4):
            a0, a1, a2, a3 = t[c], t[c + 1], t[c + 2], t[c + 3]
            xor_all = a0 ^ a1 ^ a2 ^ a3
            s[c] = a0 ^ xor_all ^ _xtime(a0 ^ a1) ^ rk[c]
            s[c + 1] = a1 ^ xor_all ^ _xtime(a1 ^ a2) ^ rk[c + 1]
            s[c + 2] = a2 ^ xor_all ^ _xtime(a2 ^ a3) ^ rk[c + 2]
            s[c + 3] = a3 ^ xor_all ^ _xtime(a3 ^ a0) ^ rk[c + 3]
    # Final round (no MixColumns)
    rkl = round_keys[nr]
    return bytes((
        _SBOX[s[0]] ^ rkl[0], _SBOX[s[5]] ^ rkl[1], _SBOX[s[10]] ^ rkl[2], _SBOX[s[15]] ^ rkl[3],
        _SBOX[s[4]] ^ rkl[4], _SBOX[s[9]] ^ rkl[5], _SBOX[s[14]] ^ rkl[6], _SBOX[s[3]] ^ rkl[7],
        _SBOX[s[8]] ^ rkl[8], _SBOX[s[13]] ^ rkl[9], _SBOX[s[2]] ^ rkl[10], _SBOX[s[7]] ^ rkl[11],
        _SBOX[s[12]] ^ rkl[12], _SBOX[s[1]] ^ rkl[13], _SBOX[s[6]] ^ rkl[14], _SBOX[s[11]] ^ rkl[15],
    ))


def aes_encrypt_block(key: bytes, block: bytes) -> bytes:
    """Encrypt a single 16-byte block with AES-128/192/256."""
    return _aes_encrypt_block_with_rkeys(_expand_key(key), block)


# ---------------------------------------------------------------------------
# AES-GCM (NIST SP 800-38D)
# ---------------------------------------------------------------------------

_GCM_R = 0xE1000000000000000000000000000000


def _gf_mul(x: int, y: int) -> int:
    z = 0
    v = y
    for i in range(127, -1, -1):
        if (x >> i) & 1:
            z ^= v
        if v & 1:
            v = (v >> 1) ^ _GCM_R
        else:
            v >>= 1
    return z


def _ghash_blocks(h_int: int, data: bytes) -> bytes:
    y = 0
    for i in range(0, len(data), 16):
        block = int.from_bytes(data[i : i + 16], "big")
        y = _gf_mul(y ^ block, h_int)
    return y.to_bytes(16, "big")


def _ghash(h_int: int, aad: bytes, ciphertext: bytes) -> bytes:
    aad_pad = (-len(aad)) % 16
    ct_pad = (-len(ciphertext)) % 16
    lengths = (len(aad) * 8).to_bytes(8, "big") + (len(ciphertext) * 8).to_bytes(8, "big")
    buf = aad + (b"\x00" * aad_pad) + ciphertext + (b"\x00" * ct_pad) + lengths
    return _ghash_blocks(h_int, buf)


def _inc32(counter_block: bytes) -> bytes:
    ctr = (int.from_bytes(counter_block[12:16], "big") + 1) & 0xFFFFFFFF
    return counter_block[:12] + ctr.to_bytes(4, "big")


def _gctr(round_keys: list[bytes], icb: bytes, data: bytes) -> bytes:
    if not data:
        return b""
    out = bytearray(len(data))
    cb = icb
    for offset in range(0, len(data), 16):
        ks = _aes_encrypt_block_with_rkeys(round_keys, cb)
        chunk = data[offset : offset + 16]
        for i, b in enumerate(chunk):
            out[offset + i] = b ^ ks[i]
        cb = _inc32(cb)
    return bytes(out)


def _derive_j0(h_int: int, nonce: bytes) -> bytes:
    if not nonce:
        raise CryptoError("GCM nonce must not be empty")
    if len(nonce) == 12:
        return nonce + b"\x00\x00\x00\x01"
    s = (-len(nonce)) % 16
    buf = nonce + (b"\x00" * (s + 8)) + (len(nonce) * 8).to_bytes(8, "big")
    return _ghash_blocks(h_int, buf)


def aes_gcm_encrypt(key: bytes, nonce: bytes, plaintext: bytes, aad: bytes = b"") -> tuple[bytes, bytes]:
    """Encrypt and authenticate plaintext with AES-GCM. Returns (ciphertext, 16-byte tag)."""
    round_keys = _expand_key(key)
    h_int = int.from_bytes(_aes_encrypt_block_with_rkeys(round_keys, b"\x00" * 16), "big")
    j0 = _derive_j0(h_int, nonce)
    ciphertext = _gctr(round_keys, _inc32(j0), plaintext)
    s = _ghash(h_int, aad, ciphertext)
    tag = _gctr(round_keys, j0, s)
    return ciphertext, tag


def aes_gcm_decrypt(
    key: bytes,
    nonce: bytes,
    ciphertext: bytes,
    tag: bytes,
    aad: bytes = b"",
) -> bytes:
    """Verify AES-GCM authentication tag and decrypt ciphertext."""
    if len(tag) != 16:
        raise CryptoError("GCM tag must be 16 bytes")
    round_keys = _expand_key(key)
    h_int = int.from_bytes(_aes_encrypt_block_with_rkeys(round_keys, b"\x00" * 16), "big")
    j0 = _derive_j0(h_int, nonce)
    s = _ghash(h_int, aad, ciphertext)
    expected_tag = _gctr(round_keys, j0, s)
    if not hmac.compare_digest(tag, expected_tag):
        raise CryptoError("GCM authentication failed")
    return _gctr(round_keys, _inc32(j0), ciphertext)


# ---------------------------------------------------------------------------
# HKDF-SHA256 (RFC 5869)
# ---------------------------------------------------------------------------

def hkdf_extract(salt: bytes, ikm: bytes) -> bytes:
    """HKDF-Extract using SHA-256."""
    actual_salt = salt if salt else b"\x00" * 32
    return hmac.new(actual_salt, ikm, hashlib.sha256).digest()


def hkdf_expand(prk: bytes, info: bytes, length: int) -> bytes:
    """HKDF-Expand using SHA-256."""
    if length < 0 or length > 255 * 32:
        raise CryptoError("HKDF output length out of range")
    out = bytearray()
    t = b""
    counter = 1
    while len(out) < length:
        t = hmac.new(prk, t + info + bytes([counter]), hashlib.sha256).digest()
        out.extend(t)
        counter += 1
    return bytes(out[:length])


def hkdf_sha256(ikm: bytes, salt: bytes, info: bytes, length: int) -> bytes:
    """HKDF-SHA256 (Extract + Expand)."""
    return hkdf_expand(hkdf_extract(salt, ikm), info, length)


# ---------------------------------------------------------------------------
# NIST P-256 (secp256r1) ECDH
# ---------------------------------------------------------------------------

_P256_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
_P256_A = _P256_P - 3
_P256_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
_P256_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
_P256_GX = 0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296
_P256_GY = 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5

_INFINITY = (0, 1, 0)


def _jdouble(p: tuple[int, int, int]) -> tuple[int, int, int]:
    x1, y1, z1 = p
    if z1 == 0 or y1 == 0:
        return _INFINITY
    mod = _P256_P
    # A = -3 shortcut: M = 3 * (X1 - Z1^2) * (X1 + Z1^2)
    z1_sq = (z1 * z1) % mod
    y1_sq = (y1 * y1) % mod
    s = (4 * x1 * y1_sq) % mod
    m = (3 * (x1 - z1_sq) * (x1 + z1_sq)) % mod
    x3 = (m * m - 2 * s) % mod
    y3 = (m * (s - x3) - 8 * y1_sq * y1_sq) % mod
    z3 = (2 * y1 * z1) % mod
    return (x3, y3, z3)


def _jadd(p: tuple[int, int, int], q: tuple[int, int, int]) -> tuple[int, int, int]:
    x1, y1, z1 = p
    x2, y2, z2 = q
    if z1 == 0:
        return q
    if z2 == 0:
        return p
    mod = _P256_P
    z1_sq = (z1 * z1) % mod
    z2_sq = (z2 * z2) % mod
    u1 = (x1 * z2_sq) % mod
    u2 = (x2 * z1_sq) % mod
    s1 = (y1 * z2_sq * z2) % mod
    s2 = (y2 * z1_sq * z1) % mod
    if u1 == u2:
        if s1 != s2:
            return _INFINITY
        return _jdouble(p)
    h = (u2 - u1) % mod
    r = (s2 - s1) % mod
    h_sq = (h * h) % mod
    h_cu = (h_sq * h) % mod
    u1_h_sq = (u1 * h_sq) % mod
    x3 = (r * r - h_cu - 2 * u1_h_sq) % mod
    y3 = (r * (u1_h_sq - x3) - s1 * h_cu) % mod
    z3 = (h * z1 * z2) % mod
    return (x3, y3, z3)


def _to_affine(p: tuple[int, int, int]) -> tuple[int, int]:
    x, y, z = p
    if z == 0:
        raise CryptoError("Point at infinity")
    z_inv = pow(z, _P256_P - 2, _P256_P)
    z_inv2 = (z_inv * z_inv) % _P256_P
    z_inv3 = (z_inv2 * z_inv) % _P256_P
    return ((x * z_inv2) % _P256_P, (y * z_inv3) % _P256_P)


def _scalar_mult(k: int, affine_point: tuple[int, int]) -> tuple[int, int]:
    if not (1 <= k < _P256_N):
        raise CryptoError("P-256 scalar out of range")
    # Montgomery ladder in Jacobian coordinates over fixed 256 bits.
    r0 = _INFINITY
    r1 = (affine_point[0], affine_point[1], 1)
    for bit in range(255, -1, -1):
        if (k >> bit) & 1:
            r0 = _jadd(r0, r1)
            r1 = _jdouble(r1)
        else:
            r1 = _jadd(r0, r1)
            r0 = _jdouble(r0)
    return _to_affine(r0)


def p256_generate_private_key() -> bytes:
    """Generate a random 32-byte P-256 private scalar."""
    d = secrets.randbelow(_P256_N - 1) + 1
    return d.to_bytes(32, "big")


def p256_validate_public_key(pub_bytes: bytes) -> tuple[int, int]:
    """Validate an uncompressed SEC1 (X9.63) P-256 public key (0x04 || X || Y)."""
    if len(pub_bytes) != 65 or pub_bytes[0] != 0x04:
        raise CryptoError("Invalid P-256 uncompressed public key framing")
    x = int.from_bytes(pub_bytes[1:33], "big")
    y = int.from_bytes(pub_bytes[33:65], "big")
    if x >= _P256_P or y >= _P256_P:
        raise CryptoError("P-256 public key coordinate out of field")
    lhs = (y * y) % _P256_P
    rhs = (pow(x, 3, _P256_P) + _P256_A * x + _P256_B) % _P256_P
    if lhs != rhs:
        raise CryptoError("P-256 public key is not on curve")
    return (x, y)


def p256_public_key_bytes(priv_bytes: bytes) -> bytes:
    """Derive the 65-byte uncompressed X9.63 public key from a 32-byte private key."""
    if len(priv_bytes) != 32:
        raise CryptoError("P-256 private key must be 32 bytes")
    d = int.from_bytes(priv_bytes, "big")
    x, y = _scalar_mult(d, (_P256_GX, _P256_GY))
    return b"\x04" + x.to_bytes(32, "big") + y.to_bytes(32, "big")


def p256_ecdh(priv_bytes: bytes, peer_pub_bytes: bytes) -> bytes:
    """Compute the 32-byte big-endian ECDH shared secret (X coordinate)."""
    if len(priv_bytes) != 32:
        raise CryptoError("P-256 private key must be 32 bytes")
    d = int.from_bytes(priv_bytes, "big")
    peer_point = p256_validate_public_key(peer_pub_bytes)
    shared_x, _ = _scalar_mult(d, peer_point)
    return shared_x.to_bytes(32, "big")
