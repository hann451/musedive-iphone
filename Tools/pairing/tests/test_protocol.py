"""Standard-library unit tests for Muse Community Pairing v5, BLE framing, handler, and CLI."""

from __future__ import annotations

import io
import json
import os
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

_TOOLS_DIR = str(Path(__file__).resolve().parents[2])
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

from pairing import ble_server, cli  # noqa: E402
from pairing.crypto import (  # noqa: E402
    aes_gcm_decrypt,
    aes_gcm_encrypt,
    p256_ecdh,
    p256_generate_private_key,
    p256_public_key_bytes,
)
from pairing.protocol import (  # noqa: E402
    MuseBLEChunkAssembler,
    MuseBLEFraming,
    MuseBase64URL,
    MusePairingError,
    MusePairingRecord,
    MusePairingSession,
    MuseServerHosts,
    MuseVM,
    MuseVMSelector,
    PairingProtocolHandler,
    _StripAuthRedirectHandler,
    build_no_auth_redirect_opener,
    default_pairing_out_path,
    load_sdk_token,
)


def _reassemble(packets: list[bytes]) -> list[bytes]:
    asm = MuseBLEChunkAssembler()
    messages: list[bytes] = []
    for pkt in packets:
        msg = asm.feed(pkt)
        if msg is not None:
            messages.append(msg)
    return messages


class TestOfficialV5Vector(unittest.TestCase):
    """Official link_pairing_v5.json `community_app_v5` test vector (matches Tests/MuseProtocolTests.swift)."""

    def test_community_app_v5_vector(self) -> None:
        device_priv = bytes.fromhex("0000000000000000000000000000000000000000000000000000000000000002")
        session = MusePairingSession(
            node_id="homelink-000001",
            device_id="hatch-link:02:00:00:00:00:01",
            mac="02:00:00:00:00:01",
            firmware_version="1.0.0",
            sdk_token="mgst_testtoken",
        )
        mobile_pub = "BGsX0fLhLEJH-Lzm5WOkQPJ3A32BLeszoPShOUXYmMKWT-NC4v4af5uO5-tKfA-eFivOM1drMV7Oy7ZAaDe_UfU"
        mobile_nonce = "AAECAwQFBgcICQoLDA0ODw"
        device_nonce = MuseBase64URL.decode("EBESExQVFhcYGRobHB0eHw")

        ready = session.handle_hello(
            {
                "action": "pairing_client_hello",
                "version": 5,
                "pairing_auth": "none",
                "pairing_policy": "confirm_app",
                "mobile_pub": mobile_pub,
                "mobile_nonce": mobile_nonce,
            },
            device_private_key=device_priv,
            device_nonce=device_nonce,
        )

        self.assertEqual(
            ready["device_pub"],
            "BHzyexiNA09-ilI4AwS1GsPAiWnid_IbNaYLSPxHZpl4B3dVENuO0EApPZrGn3Qw27p9reY86YIpngS3nSJ4c9E",
        )
        self.assertEqual(ready["transcript_hash"], "18Rs196tzddPGuj18pZ8rWObWYpwoDUIwocjnUASj_0")
        self.assertEqual(ready["session_id"], "z0eNLGw5mczvD4a1F2ubSQ")

        mobile_tx, mobile_rx, _ = MusePairingSession.derive_session_keys(
            ecdh_secret=bytes.fromhex("7cf27b188d034f7e8a52380304b51ac3c08969e277f21b35a60b48fc47669978"),
            mobile_nonce=MuseBase64URL.decode(mobile_nonce),
            device_nonce=device_nonce,
            transcript_hash=MuseBase64URL.decode("18Rs196tzddPGuj18pZ8rWObWYpwoDUIwocjnUASj_0"),
        )
        self.assertEqual(mobile_tx.hex(), "ee25e7f1eb3c05cc8465634e5f634deed858862b1c4c35fa434dc926f7facaeb")
        self.assertEqual(mobile_rx.hex(), "9abb2954b05e2f5f7112e9bfd41fd970602e27ed07453c1cff51f575de5d0b4e")

        decrypted = session.decrypt(
            {
                "type": "pairing_encrypted",
                "session_id": "z0eNLGw5mczvD4a1F2ubSQ",
                "counter": "0",
                "ciphertext": "uwNX3KEkix5T6nWce3s2SKPPh-5E31x-UIHFSK6MpMUg562B",
                "tag": "zT4kU6XK-rM7rvt3VEITLg",
            }
        )
        self.assertEqual(decrypted, '{"action":"pairing_client_finished"}')
        self.assertTrue(session.handle_client_finished(json.loads(decrypted)))
        self.assertTrue(session.is_confirmed)

        confirmed = session.encrypt_status("pairing_confirmed")
        self.assertIsNotNone(confirmed)
        assert confirmed is not None
        ct = MuseBase64URL.decode(confirmed["ciphertext"])
        tag = MuseBase64URL.decode(confirmed["tag"])
        nonce = MusePairingSession.record_nonce(direction=1, counter=0)
        aad = MusePairingSession.record_aad("z0eNLGw5mczvD4a1F2ubSQ", direction=1, counter=0)
        plain = aes_gcm_decrypt(mobile_rx, nonce, ct, tag, aad)
        obj = json.loads(plain.decode("utf-8"))
        self.assertEqual(obj["status"], "pairing_confirmed")
        self.assertEqual(obj["sdk_token"], "mgst_testtoken")

    def test_rejects_boolean_version(self) -> None:
        session = MusePairingSession("gadget-000001", "hatch-link:02:ad:70:00:00:01", "02:ad:70:00:00:01", "0.2.0", None)
        with self.assertRaises(MusePairingError) as ctx:
            session.handle_hello(
                {
                    "action": "pairing_client_hello",
                    "version": True,
                    "pairing_auth": "none",
                    "pairing_policy": "confirm_app",
                    "mobile_pub": "BGsX0fLhLEJH-Lzm5WOkQPJ3A32BLeszoPShOUXYmMKWT-NC4v4af5uO5-tKfA-eFivOM1drMV7Oy7ZAaDe_UfU",
                    "mobile_nonce": "AAECAwQFBgcICQoLDA0ODw",
                }
            )
        self.assertEqual(ctx.exception.status, "error_pairing_invalid_hello")


class TestBLEFramingAndVMSelector(unittest.TestCase):
    def test_chunk_round_trip(self) -> None:
        payload = bytes(i & 0xFF for i in range(400))
        chunks = MuseBLEFraming.encode_chunks(payload, mtu=23)
        self.assertGreater(len(chunks), 10)
        asm = MuseBLEChunkAssembler()
        result = None
        for pkt in chunks:
            result = asm.feed(pkt)
        self.assertEqual(result, payload)

    def test_empty_payload_chunk(self) -> None:
        chunks = MuseBLEFraming.encode_chunks(b"", mtu=23)
        self.assertEqual(chunks, [bytes([0xFE, 0, 1])])
        asm = MuseBLEChunkAssembler()
        self.assertEqual(asm.feed(chunks[0]), b"")

    def test_non_chunked_passthrough(self) -> None:
        asm = MuseBLEChunkAssembler()
        self.assertEqual(asm.feed(b'{"action":"get_device_info"}'), b'{"action":"get_device_info"}')

    def test_vm_selector_vectors(self) -> None:
        vms = [
            MuseVM("default", "Primary", "wss://default.example/", "t1", True),
            MuseVM("", "Kitchen", "wss://vm-two.example/", "t2", False),
        ]
        sel1 = MuseVMSelector.select(vms, "vm-two")
        assert sel1 is not None
        self.assertEqual((sel1[0].vm_name, sel1[1]), ("Kitchen", "vm-two"))

        sel2 = MuseVMSelector.select(vms, "Kitchen")
        assert sel2 is not None
        self.assertEqual((sel2[0].vm_name, sel2[1]), ("Primary", "default"))

        sel3 = MuseVMSelector.select(vms, "gone")
        assert sel3 is not None
        self.assertEqual((sel3[0].vm_name, sel3[1]), ("Primary", "default"))

    def test_host_allowlist(self) -> None:
        self.assertTrue(MuseServerHosts.api_allowed("https://api.muse.ai"))
        self.assertTrue(MuseServerHosts.api_allowed("https://hatch-api.meta.ai"))
        self.assertFalse(MuseServerHosts.api_allowed("https://evil.example"))
        self.assertTrue(MuseServerHosts.noise_allowed("hatch.metaaivm.com"))
        self.assertFalse(MuseServerHosts.noise_allowed("evil.example"))


class TestEndToEndPairingFlow(unittest.TestCase):
    def _encrypt_m2d(self, key: bytes, session_id_b64: str, counter: int, obj: dict) -> dict:
        plaintext = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
        nonce = MusePairingSession.record_nonce(direction=0, counter=counter)
        aad = MusePairingSession.record_aad(session_id_b64, direction=0, counter=counter)
        ct, tag = aes_gcm_encrypt(key, nonce, plaintext, aad)
        return {
            "action": "pairing_encrypted",
            "session_id": session_id_b64,
            "counter": str(counter),
            "ciphertext": MuseBase64URL.encode(ct),
            "tag": MuseBase64URL.encode(tag),
        }

    def _decrypt_d2m(self, key: bytes, session_id_b64: str, expected_counter: int, env: dict) -> dict:
        self.assertEqual(env["type"], "pairing_encrypted")
        self.assertEqual(env["session_id"], session_id_b64)
        self.assertEqual(env["counter"], str(expected_counter))
        ct = MuseBase64URL.decode(env["ciphertext"])
        tag = MuseBase64URL.decode(env["tag"])
        nonce = MusePairingSession.record_nonce(direction=1, counter=expected_counter)
        aad = MusePairingSession.record_aad(session_id_b64, direction=1, counter=expected_counter)
        plain = aes_gcm_decrypt(key, nonce, ct, tag, aad)
        return json.loads(plain.decode("utf-8"))

    def test_full_pairing_and_0600_file_and_no_secret_logs(self) -> None:
        secret_sdk = "mgst_super_secret_sdk_token_123"
        secret_access = "access_secret_value_abc"
        secret_refresh = "refresh_secret_value_xyz"
        logs: list[str] = []

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "muse-pairing.json"
            session = MusePairingSession(
                node_id="gadget-a1b2c3",
                device_id="hatch-link:02:ad:70:a1:b2:c3",
                mac="02:ad:70:a1:b2:c3",
                firmware_version="0.2.0",
                sdk_token=secret_sdk,
            )
            handler = PairingProtocolHandler(
                session=session,
                out_path=out_path,
                mtu=23,
                verify_token=lambda rec: (True, "HTTP 200"),
                log=logs.append,
            )

            # 0. Unencrypted sensitive command rejected
            resp0 = _reassemble(handler.handle_message(json.dumps({"action": "provision_v2"}).encode(), decrypted=False))
            self.assertEqual(resp0, [b"error_encryption_required"])

            # 1. get_device_info
            resp1 = _reassemble(handler.handle_message(json.dumps({"action": "get_device_info"}).encode(), decrypted=False))
            info = json.loads(resp1[0].decode())
            self.assertEqual(info["type"], "device_info")
            self.assertEqual(info["node_id"], "gadget-a1b2c3")

            # 2. pairing_client_hello (over chunked BLE writes!)
            mobile_priv = p256_generate_private_key()
            mobile_pub = p256_public_key_bytes(mobile_priv)
            mobile_nonce = bytes(range(16))
            hello = {
                "action": "pairing_client_hello",
                "version": 5,
                "pairing_auth": "none",
                "pairing_policy": "confirm_app",
                "mobile_pub": MuseBase64URL.encode(mobile_pub),
                "mobile_nonce": MuseBase64URL.encode(mobile_nonce),
            }
            out_pkts: list[bytes] = []
            for chunk in MuseBLEFraming.encode_chunks(json.dumps(hello).encode(), mtu=23):
                out_pkts.extend(handler.handle_ble_write(chunk))
            ready = json.loads(_reassemble(out_pkts)[0].decode())
            self.assertEqual(ready["type"], "pairing_ready")

            # Derive mobile-side keys
            device_pub = MuseBase64URL.decode(ready["device_pub"])
            device_nonce = MuseBase64URL.decode(ready["device_nonce"])
            transcript_hash = MuseBase64URL.decode(ready["transcript_hash"])
            ecdh_secret = p256_ecdh(mobile_priv, device_pub)
            mobile_tx, mobile_rx, sid = MusePairingSession.derive_session_keys(
                ecdh_secret=ecdh_secret,
                mobile_nonce=mobile_nonce,
                device_nonce=device_nonce,
                transcript_hash=transcript_hash,
            )
            sid_b64 = MuseBase64URL.encode(sid)
            self.assertEqual(sid_b64, ready["session_id"])

            # Plaintext sensitive commands are ignored once pairing started
            self.assertEqual(
                handler.handle_message(json.dumps({"action": "wifi_scan"}).encode(), decrypted=False),
                [],
            )

            # 3. pairing_client_finished (m2d counter=0 -> d2m counter=0 pairing_confirmed + sdk_token)
            fin_env = self._encrypt_m2d(mobile_tx, sid_b64, 0, {"action": "pairing_client_finished"})
            fin_resp = json.loads(_reassemble(handler.handle_message(json.dumps(fin_env).encode(), decrypted=False))[0].decode())
            confirmed = self._decrypt_d2m(mobile_rx, sid_b64, 0, fin_resp)
            self.assertEqual(confirmed["status"], "pairing_confirmed")
            self.assertEqual(confirmed["sdk_token"], secret_sdk)

            # 4. wifi_scan (m2d counter=1 -> d2m counter=1)
            scan_env = self._encrypt_m2d(mobile_tx, sid_b64, 1, {"action": "wifi_scan"})
            scan_resp = json.loads(_reassemble(handler.handle_message(json.dumps(scan_env).encode(), decrypted=False))[0].decode())
            scan_plain = self._decrypt_d2m(mobile_rx, sid_b64, 1, scan_resp)
            self.assertEqual(scan_plain["type"], "wifi_scan_result")

            # 5. provision_v2 (m2d counter=2 -> d2m counters 2, 3, 4)
            prov_env = self._encrypt_m2d(
                mobile_tx,
                sid_b64,
                2,
                {
                    "action": "provision_v2",
                    "ssid": "Use current connection",
                    "password": "",
                    "token_type": "device",
                    "access_token": secret_access,
                    "refresh_token": secret_refresh,
                    "username": "alice",
                    "api_url": "",
                    "api_url_v2": "https://api.muse.ai",
                    "noise_host": "hatch.metaaivm.com",
                    "preferred_vm_id": "vm-123",
                },
            )
            prov_msgs = _reassemble(handler.handle_message(json.dumps(prov_env).encode(), decrypted=False))
            self.assertEqual(len(prov_msgs), 3)
            statuses = [
                self._decrypt_d2m(mobile_rx, sid_b64, 2 + i, json.loads(m.decode()))["status"]
                for i, m in enumerate(prov_msgs)
            ]
            self.assertEqual(statuses, ["wifi_connecting", "wifi_connected", "auth_ok"])
            self.assertTrue(handler.completed)

            # Check saved JSON content & permissions
            saved = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["node_id"], "gadget-a1b2c3")
            self.assertEqual(saved["access_token"], secret_access)
            self.assertEqual(saved["refresh_token"], secret_refresh)
            self.assertEqual(saved["sdk_token"], secret_sdk)
            self.assertEqual(saved["preferred_vm_id"], "vm-123")
            self.assertEqual(MusePairingRecord.from_dict(saved), handler.saved_record)

            if os.name == "posix":
                mode = stat.S_IMODE(out_path.stat().st_mode)
                self.assertEqual(mode, 0o600)

            # Verify no secret leaked into logs or repr()
            all_logs = "\n".join(logs) + repr(handler.saved_record)
            for secret in (secret_sdk, secret_access, secret_refresh):
                self.assertNotIn(secret, all_logs)

    def test_failed_vm_verify_does_not_write_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "muse-pairing.json"
            session = MusePairingSession("gadget-111111", "hatch-link:02:ad:70:11:11:11", "02:ad:70:11:11:11", "0.2.0", "mgst_12345678")
            handler = PairingProtocolHandler(
                session=session,
                out_path=out_path,
                verify_token=lambda rec: (False, "HTTP 401"),
                log=lambda _: None,
            )
            mobile_priv = p256_generate_private_key()
            mobile_pub = p256_public_key_bytes(mobile_priv)
            mobile_nonce = bytes(range(16))
            ready = json.loads(
                _reassemble(
                    handler.handle_message(
                        json.dumps(
                            {
                                "action": "pairing_client_hello",
                                "version": 5,
                                "pairing_auth": "none",
                                "pairing_policy": "confirm_app",
                                "mobile_pub": MuseBase64URL.encode(mobile_pub),
                                "mobile_nonce": MuseBase64URL.encode(mobile_nonce),
                            }
                        ).encode(),
                        decrypted=False,
                    )
                )[0].decode()
            )
            ecdh_secret = p256_ecdh(mobile_priv, MuseBase64URL.decode(ready["device_pub"]))
            mobile_tx, mobile_rx, sid = MusePairingSession.derive_session_keys(
                ecdh_secret=ecdh_secret,
                mobile_nonce=mobile_nonce,
                device_nonce=MuseBase64URL.decode(ready["device_nonce"]),
                transcript_hash=MuseBase64URL.decode(ready["transcript_hash"]),
            )
            sid_b64 = MuseBase64URL.encode(sid)
            handler.handle_message(json.dumps(self._encrypt_m2d(mobile_tx, sid_b64, 0, {"action": "pairing_client_finished"})).encode(), decrypted=False)
            prov = self._encrypt_m2d(
                mobile_tx,
                sid_b64,
                1,
                {
                    "action": "provision_v2",
                    "ssid": "s",
                    "password": "p",
                    "token_type": "device",
                    "access_token": "tok",
                    "refresh_token": "ref",
                },
            )
            stderr_buf = io.StringIO()
            with redirect_stderr(stderr_buf):
                msgs = _reassemble(handler.handle_message(json.dumps(prov).encode(), decrypted=False))
            statuses = [
                self._decrypt_d2m(mobile_rx, sid_b64, 1 + i, json.loads(m.decode()))["status"]
                for i, m in enumerate(msgs)
            ]
            self.assertEqual(statuses, ["wifi_connecting", "wifi_connected", "error_auth_failed"])
            self.assertFalse(out_path.exists())
            self.assertFalse(handler.completed)


class TestCLIAndTokenLoading(unittest.TestCase):
    def test_load_sdk_token_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            p = Path(tmpdir) / "token.txt"
            p.write_text("  mgst_valid_token_999 \n", encoding="utf-8")
            self.assertEqual(load_sdk_token(p), "mgst_valid_token_999")

            p.write_text("bad_prefix_123456", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_sdk_token(p)

            p.write_text("mgst_short", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_sdk_token(p)

    def test_cli_without_bless_prints_install_guide(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tok = Path(tmpdir) / "token.txt"
            tok.write_text("mgst_secret_do_not_log_12345\n", encoding="utf-8")
            out = Path(tmpdir) / "muse-pairing.json"
            stderr_buf = io.StringIO()
            with mock.patch.object(ble_server, "import_bless", return_value=None):
                with redirect_stderr(stderr_buf):
                    code = cli.main(["--token-file", str(tok), "--out", str(out)])
            self.assertEqual(code, 3)
            err = stderr_buf.getvalue()
            self.assertIn("pip install bless", err)
            self.assertNotIn("mgst_secret_do_not_log_12345", err)

    def test_default_out_path_is_user_private_outside_repo(self) -> None:
        p_posix = default_pairing_out_path(
            is_windows=False,
            env={"XDG_CONFIG_HOME": "/tmp/custom-xdg"},
        )
        self.assertEqual(p_posix, Path("/tmp/custom-xdg/musedive/muse-pairing.json"))

        p_posix_default = default_pairing_out_path(is_windows=False, env={})
        self.assertEqual(p_posix_default, Path.home() / ".config" / "musedive" / "muse-pairing.json")

        p_win = default_pairing_out_path(
            is_windows=True,
            env={"LOCALAPPDATA": "/tmp/win-localappdata"},
        )
        self.assertEqual(p_win, Path("/tmp/win-localappdata/MuseDive/muse-pairing.json"))

        with tempfile.TemporaryDirectory() as tmpdir:
            tok = Path(tmpdir) / "token.txt"
            tok.write_text("mgst_valid_token_123456\n", encoding="utf-8")
            expected_default = Path(tmpdir) / "user-private" / "muse-pairing.json"
            with (
                mock.patch.object(cli, "default_pairing_out_path", return_value=expected_default),
                mock.patch.object(cli, "run_ble_pairing", return_value=0) as run_mock,
            ):
                code = cli.main(["--token-file", str(tok)])
            self.assertEqual(code, 0)
            self.assertEqual(run_mock.call_args.kwargs["out_path"], expected_default)

    def test_redirect_handler_strips_authorization_header(self) -> None:
        import urllib.request

        handler = _StripAuthRedirectHandler()
        req = urllib.request.Request(
            "https://api.muse.ai/fetch_vms",
            headers={
                "Authorization": "Bearer super_secret_token",
                "X-API-Version": "1.0.0",
                "User-Agent": "advpilot-ios/0.2.0",
            },
        )
        req.add_unredirected_header("Authorization", "Bearer unredirected_secret")
        redirected = handler.redirect_request(
            req,
            fp=None,
            code=302,
            msg="Found",
            headers={},
            newurl="https://evil.example/steal",
        )
        self.assertIsNotNone(redirected)
        assert redirected is not None
        all_header_keys = {k.lower() for k in redirected.headers} | {
            k.lower() for k in redirected.unredirected_hdrs
        }
        self.assertNotIn("authorization", all_header_keys)
        self.assertIn("x-api-version", all_header_keys)

    def test_no_auth_redirect_opener_strips_auth_over_http(self) -> None:
        import http.server
        import threading
        import urllib.request

        seen: list[tuple[str, str | None]] = []

        class RedirectServerHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                seen.append((self.path, self.headers.get("Authorization")))
                if self.path == "/fetch_vms":
                    self.send_response(302)
                    self.send_header("Location", "/redirected")
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"{}")

            def log_message(self, format: str, *args: object) -> None:
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), RedirectServerHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            opener = build_no_auth_redirect_opener()
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/fetch_vms",
                headers={"Authorization": "Bearer top_secret_access_token"},
            )
            with opener.open(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

        self.assertEqual(
            seen,
            [
                ("/fetch_vms", "Bearer top_secret_access_token"),
                ("/redirected", None),
            ],
        )


if __name__ == "__main__":
    unittest.main()
