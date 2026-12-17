"""Standard-library unit tests for pure-Python AES, AES-GCM (NIST vectors), HKDF-SHA256, and P-256 ECDH."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_TOOLS_DIR = str(Path(__file__).resolve().parents[2])
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

from pairing.crypto import (  # noqa: E402
    CryptoError,
    aes_encrypt_block,
    aes_gcm_decrypt,
    aes_gcm_encrypt,
    hkdf_expand,
    hkdf_extract,
    hkdf_sha256,
    p256_ecdh,
    p256_generate_private_key,
    p256_public_key_bytes,
    p256_validate_public_key,
)


def _h(s: str) -> bytes:
    return bytes.fromhex(s.replace(" ", "").replace("\n", ""))


class TestAESFIPS197(unittest.TestCase):
    def test_aes128_appendix_c1(self) -> None:
        key = _h("000102030405060708090a0b0c0d0e0f")
        pt = _h("00112233445566778899aabbccddeeff")
        ct = _h("69c4e0d86a7b0430d8cdb78070b4c55a")
        self.assertEqual(aes_encrypt_block(key, pt), ct)

    def test_aes192_appendix_c2(self) -> None:
        key = _h("000102030405060708090a0b0c0d0e0f1011121314151617")
        pt = _h("00112233445566778899aabbccddeeff")
        ct = _h("dda97ca4864cdfe06eaf70a0ec0d7191")
        self.assertEqual(aes_encrypt_block(key, pt), ct)

    def test_aes256_appendix_c3(self) -> None:
        key = _h("000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f")
        pt = _h("00112233445566778899aabbccddeeff")
        ct = _h("8ea2b7ca516745bfeafc49904b496089")
        self.assertEqual(aes_encrypt_block(key, pt), ct)


class TestAESGCMNISTVectors(unittest.TestCase):
    """Official McGrew/Viega & NIST SP 800-38D AES-GCM Known Answer Tests."""

    def _check_vector(self, key_hex: str, iv_hex: str, pt_hex: str, aad_hex: str, ct_hex: str, tag_hex: str) -> None:
        key = _h(key_hex)
        iv = _h(iv_hex)
        pt = _h(pt_hex)
        aad = _h(aad_hex)
        expected_ct = _h(ct_hex)
        expected_tag = _h(tag_hex)

        ct, tag = aes_gcm_encrypt(key, iv, pt, aad)
        self.assertEqual(ct, expected_ct)
        self.assertEqual(tag, expected_tag)
        self.assertEqual(aes_gcm_decrypt(key, iv, ct, tag, aad), pt)

    def test_case_1_aes128_empty(self) -> None:
        self._check_vector(
            key_hex="00000000000000000000000000000000",
            iv_hex="000000000000000000000000",
            pt_hex="",
            aad_hex="",
            ct_hex="",
            tag_hex="58e2fccefa7e3061367f1d57a4e7455a",
        )

    def test_case_2_aes128_zero_block(self) -> None:
        self._check_vector(
            key_hex="00000000000000000000000000000000",
            iv_hex="000000000000000000000000",
            pt_hex="00000000000000000000000000000000",
            aad_hex="",
            ct_hex="0388dace60b6a392f328c2b971b2fe78",
            tag_hex="ab6e47d42cec13bdf53a67b21257bddf",
        )

    def test_case_3_aes128_64bytes(self) -> None:
        self._check_vector(
            key_hex="feffe9928665731c6d6a8f9467308308",
            iv_hex="cafebabefacedbaddecaf888",
            pt_hex=(
                "d9313225f88406e5a55909c5aff5269a"
                "86a7a9531534f7da2e4c303d8a318a72"
                "1c3c0c95956809532fcf0e2449a6b525"
                "b16aedf5aa0de657ba637b391aafd255"
            ),
            aad_hex="",
            ct_hex=(
                "42831ec2217774244b7221b784d0d49c"
                "e3aa212f2c02a4e035c17e2329aca12e"
                "21d514b25466931c7d8f6a5aac84aa05"
                "1ba30b396a0aac973d58e091473f5985"
            ),
            tag_hex="4d5c2af327cd64a62cf35abd2ba6fab4",
        )

    def test_case_4_aes128_with_aad_non_block_aligned(self) -> None:
        self._check_vector(
            key_hex="feffe9928665731c6d6a8f9467308308",
            iv_hex="cafebabefacedbaddecaf888",
            pt_hex=(
                "d9313225f88406e5a55909c5aff5269a"
                "86a7a9531534f7da2e4c303d8a318a72"
                "1c3c0c95956809532fcf0e2449a6b525"
                "b16aedf5aa0de657ba637b39"
            ),
            aad_hex="feedfacedeadbeeffeedfacedeadbeefabaddad2",
            ct_hex=(
                "42831ec2217774244b7221b784d0d49c"
                "e3aa212f2c02a4e035c17e2329aca12e"
                "21d514b25466931c7d8f6a5aac84aa05"
                "1ba30b396a0aac973d58e091"
            ),
            tag_hex="5bc94fbc3221a5db94fae95ae7121a47",
        )

    def test_case_5_aes128_non_96bit_iv(self) -> None:
        self._check_vector(
            key_hex="feffe9928665731c6d6a8f9467308308",
            iv_hex="cafebabefacedbad",
            pt_hex=(
                "d9313225f88406e5a55909c5aff5269a"
                "86a7a9531534f7da2e4c303d8a318a72"
                "1c3c0c95956809532fcf0e2449a6b525"
                "b16aedf5aa0de657ba637b39"
            ),
            aad_hex="feedfacedeadbeeffeedfacedeadbeefabaddad2",
            ct_hex=(
                "61353b4c2806934a777ff51fa22a4755"
                "699b2a714fcdc6f83766e5f97b6c7423"
                "73806900e49f24b22b097544d4896b42"
                "4989b5e1ebac0f07c23f4598"
            ),
            tag_hex="3612d2e79e3b0785561be14aaca2fccb",
        )

    def test_case_13_aes256_empty(self) -> None:
        self._check_vector(
            key_hex="0000000000000000000000000000000000000000000000000000000000000000",
            iv_hex="000000000000000000000000",
            pt_hex="",
            aad_hex="",
            ct_hex="",
            tag_hex="530f8afbc74536b9a963b4f1c4cb738b",
        )

    def test_case_14_aes256_zero_block(self) -> None:
        self._check_vector(
            key_hex="0000000000000000000000000000000000000000000000000000000000000000",
            iv_hex="000000000000000000000000",
            pt_hex="00000000000000000000000000000000",
            aad_hex="",
            ct_hex="cea7403d4d606b6e074ec5d3baf39d18",
            tag_hex="d0d1c8a799996bf0265b98b5d48ab919",
        )

    def test_case_15_aes256_64bytes(self) -> None:
        self._check_vector(
            key_hex="feffe9928665731c6d6a8f9467308308feffe9928665731c6d6a8f9467308308",
            iv_hex="cafebabefacedbaddecaf888",
            pt_hex=(
                "d9313225f88406e5a55909c5aff5269a"
                "86a7a9531534f7da2e4c303d8a318a72"
                "1c3c0c95956809532fcf0e2449a6b525"
                "b16aedf5aa0de657ba637b391aafd255"
            ),
            aad_hex="",
            ct_hex=(
                "522dc1f099567d07f47f37a32a84427d"
                "643a8cdcbfe5c0c97598a2bd2555d1aa"
                "8cb08e48590dbb3da7b08b1056828838"
                "c5f61e6393ba7a0abcc9f662898015ad"
            ),
            tag_hex="b094dac5d93471bdec1a502270e3cc6c",
        )

    def test_case_16_aes256_with_aad(self) -> None:
        self._check_vector(
            key_hex="feffe9928665731c6d6a8f9467308308feffe9928665731c6d6a8f9467308308",
            iv_hex="cafebabefacedbaddecaf888",
            pt_hex=(
                "d9313225f88406e5a55909c5aff5269a"
                "86a7a9531534f7da2e4c303d8a318a72"
                "1c3c0c95956809532fcf0e2449a6b525"
                "b16aedf5aa0de657ba637b39"
            ),
            aad_hex="feedfacedeadbeeffeedfacedeadbeefabaddad2",
            ct_hex=(
                "522dc1f099567d07f47f37a32a84427d"
                "643a8cdcbfe5c0c97598a2bd2555d1aa"
                "8cb08e48590dbb3da7b08b1056828838"
                "c5f61e6393ba7a0abcc9f662"
            ),
            tag_hex="76fc6ece0f4e1768cddf8853bb2d551b",
        )

    def test_tamper_rejection(self) -> None:
        key = _h("feffe9928665731c6d6a8f9467308308feffe9928665731c6d6a8f9467308308")
        iv = _h("cafebabefacedbaddecaf888")
        ct, tag = aes_gcm_encrypt(key, iv, b"hello muse", b"aad")

        # Flip 1 bit in ciphertext
        bad_ct = bytes([ct[0] ^ 1]) + ct[1:]
        with self.assertRaises(CryptoError):
            aes_gcm_decrypt(key, iv, bad_ct, tag, b"aad")

        # Flip 1 bit in tag
        bad_tag = bytes([tag[0] ^ 1]) + tag[1:]
        with self.assertRaises(CryptoError):
            aes_gcm_decrypt(key, iv, ct, bad_tag, b"aad")

        # Different AAD
        with self.assertRaises(CryptoError):
            aes_gcm_decrypt(key, iv, ct, tag, b"aad2")

        # Short tag
        with self.assertRaises(CryptoError):
            aes_gcm_decrypt(key, iv, ct, tag[:12], b"aad")


class TestHKDFRFC5869(unittest.TestCase):
    def test_rfc5869_case_1(self) -> None:
        ikm = _h("0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b")
        salt = _h("000102030405060708090a0b0c")
        info = _h("f0f1f2f3f4f5f6f7f8f9")
        expected_prk = _h("077709362c2e32df0ddc3f0dc47bba6390b6c73bb50f9c3122ec844ad7c2b3e5")
        expected_okm = _h(
            "3cb25f25faacd57a90434f64d0362f2a"
            "2d2d0a90cf1a5a4c5db02d56ecc4c5bf"
            "34007208d5b887185865"
        )
        prk = hkdf_extract(salt, ikm)
        self.assertEqual(prk, expected_prk)
        self.assertEqual(hkdf_expand(prk, info, 42), expected_okm)
        self.assertEqual(hkdf_sha256(ikm, salt, info, 42), expected_okm)

    def test_rfc5869_case_3_empty_salt_and_info(self) -> None:
        ikm = _h("0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b")
        expected_okm = _h(
            "8da4e775a563c18f715f802a063c5a31"
            "b8a11f5c5ee1879ec3454e5f3c738d2d"
            "9d201395faa4b61a96c8"
        )
        self.assertEqual(hkdf_sha256(ikm, b"", b"", 42), expected_okm)


class TestP256ECDH(unittest.TestCase):
    def test_generator_and_double(self) -> None:
        priv1 = (1).to_bytes(32, "big")
        pub1 = p256_public_key_bytes(priv1)
        self.assertEqual(len(pub1), 65)
        self.assertEqual(pub1[0], 0x04)
        self.assertEqual(
            pub1[1:33].hex(),
            "6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296",
        )
        self.assertEqual(
            pub1[33:65].hex(),
            "4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5",
        )

    def test_ecdh_symmetry(self) -> None:
        priv_a = p256_generate_private_key()
        priv_b = p256_generate_private_key()
        pub_a = p256_public_key_bytes(priv_a)
        pub_b = p256_public_key_bytes(priv_b)
        self.assertEqual(p256_ecdh(priv_a, pub_b), p256_ecdh(priv_b, pub_a))

    def test_rejects_invalid_public_keys(self) -> None:
        # Wrong length
        with self.assertRaises(CryptoError):
            p256_validate_public_key(b"\x04" + b"\x00" * 32)
        # Wrong prefix
        with self.assertRaises(CryptoError):
            p256_validate_public_key(b"\x02" + b"\x00" * 64)
        # Point not on curve (0, 0)
        with self.assertRaises(CryptoError):
            p256_validate_public_key(b"\x04" + b"\x00" * 64)
        # Modified Y coordinate of valid point
        pub = bytearray(p256_public_key_bytes((2).to_bytes(32, "big")))
        pub[-1] ^= 1
        with self.assertRaises(CryptoError):
            p256_validate_public_key(bytes(pub))


if __name__ == "__main__":
    unittest.main()
