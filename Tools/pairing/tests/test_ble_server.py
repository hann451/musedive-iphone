"""Async & concurrency unit tests for Tools/pairing/ble_server.py (zero external deps)."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from typing import Any

_TOOLS_DIR = str(Path(__file__).resolve().parents[2])
if _TOOLS_DIR not in sys.path:
    sys.path.insert(0, _TOOLS_DIR)

from pairing import ble_server  # noqa: E402
from pairing.crypto import (  # noqa: E402
    aes_gcm_decrypt,
    aes_gcm_encrypt,
    p256_ecdh,
    p256_generate_private_key,
    p256_public_key_bytes,
)
from pairing.protocol import (  # noqa: E402
    MuseBLEChunkAssembler,
    MuseBLEConstants,
    MuseBLEFraming,
    MuseBase64URL,
    MusePairingRecord,
    MusePairingSession,
    PairingProtocolHandler,
)


class _FakeGATTProps:
    read = 1
    write = 2
    write_without_response = 4
    notify = 8


class _FakeGATTPerms:
    readable = 1
    writeable = 2


class _FakeCharacteristic:
    def __init__(self, uuid: str, value: bytearray | None = None, *, obj: Any = None) -> None:
        self.uuid = uuid
        self.value = value if value is not None else bytearray()
        self._obj = obj


class _FakeBlessServer:
    """In-memory stand-in for bless.BlessServer."""

    def __init__(self, name: str, loop: asyncio.AbstractEventLoop, *, tx_obj: Any = None) -> None:
        self.name = name
        self.loop = loop
        self.read_request_func: Any = None
        self.write_request_func: Any = None
        self.on_unsubscribe: Any = None
        self.chars: dict[str, _FakeCharacteristic] = {}
        self.tx_obj = tx_obj
        self.connected = True
        self.started = False
        self.stopped = False
        self.tx_packets: list[bytes] = []
        self.tx_assembler = MuseBLEChunkAssembler()
        self.tx_messages: list[bytes] = []
        self.tx_event = asyncio.Event()

    async def add_new_service(self, uuid: str) -> None:
        pass

    async def add_new_characteristic(
        self, service_uuid: str, char_uuid: str, props: int, value: Any, perms: int
    ) -> None:
        obj = self.tx_obj if char_uuid == MuseBLEConstants.TX_UUID else None
        self.chars[char_uuid] = _FakeCharacteristic(char_uuid, bytearray(value or b""), obj=obj)

    def get_characteristic(self, char_uuid: str) -> _FakeCharacteristic | None:
        return self.chars.get(char_uuid)

    def update_value(self, service_uuid: str, char_uuid: str) -> bool:
        char = self.chars[char_uuid]
        pkt = bytes(char.value)
        self.tx_packets.append(pkt)
        msg = self.tx_assembler.feed(pkt)
        if msg is not None:
            self.tx_messages.append(msg)
            self.tx_event.set()
        return True

    async def is_connected(self) -> bool:
        return self.connected

    async def start(self) -> None:
        self.started = True

    async def stop(self) -> None:
        self.stopped = True

    async def wait_for_messages(self, count: int, timeout: float = 3.0) -> list[bytes]:
        deadline = self.loop.time() + timeout
        while len(self.tx_messages) < count:
            self.tx_event.clear()
            rem = deadline - self.loop.time()
            if rem <= 0:
                raise AssertionError(
                    f"Timed out waiting for {count} TX messages (got {len(self.tx_messages)})"
                )
            await asyncio.wait_for(self.tx_event.wait(), timeout=rem)
        return self.tx_messages[:count]


def _encrypt_m2d(key: bytes, sid_b64: str, counter: int, obj: dict[str, Any]) -> bytes:
    plain = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    nonce = MusePairingSession.record_nonce(direction=0, counter=counter)
    aad = MusePairingSession.record_aad(sid_b64, direction=0, counter=counter)
    ct, tag = aes_gcm_encrypt(key, nonce, plain, aad)
    return json.dumps(
        {
            "action": "pairing_encrypted",
            "session_id": sid_b64,
            "counter": str(counter),
            "ciphertext": MuseBase64URL.encode(ct),
            "tag": MuseBase64URL.encode(tag),
        }
    ).encode("utf-8")


def _decrypt_d2m(key: bytes, sid_b64: str, counter: int, raw: bytes) -> dict[str, Any]:
    env = json.loads(raw.decode("utf-8"))
    ct = MuseBase64URL.decode(env["ciphertext"])
    tag = MuseBase64URL.decode(env["tag"])
    nonce = MusePairingSession.record_nonce(direction=1, counter=counter)
    aad = MusePairingSession.record_aad(sid_b64, direction=1, counter=counter)
    plain = aes_gcm_decrypt(key, nonce, ct, tag, aad)
    return json.loads(plain.decode("utf-8"))


class TestBLEServerConcurrencyAndMTU(unittest.IsolatedAsyncioTestCase):
    async def test_provision_sends_wifi_status_before_executor_http_and_threadsafe_callbacks(
        self,
    ) -> None:
        """M5 & L5: wifi_connecting/wifi_connected arrive before slow verify_token (off-loop),
        and cross-thread write_request/read_request callbacks work safely."""
        verify_started = threading.Event()
        release_verify = threading.Event()
        verify_thread_id: list[int] = []
        loop_thread_id = threading.get_ident()
        logs: list[str] = []

        def slow_verify(record: MusePairingRecord) -> tuple[bool, str]:
            verify_thread_id.append(threading.get_ident())
            verify_started.set()
            release_verify.wait(timeout=5.0)
            return (True, "HTTP 200")

        holder: dict[str, _FakeBlessServer] = {}

        def factory(name: str, loop: asyncio.AbstractEventLoop) -> _FakeBlessServer:
            srv = _FakeBlessServer(name, loop)
            holder["srv"] = srv
            return srv

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "muse-pairing.json"
            server_task = asyncio.create_task(
                ble_server._run_server(
                    sdk_token="mgst_async_test_token_123",
                    out_path=out_path,
                    timeout_seconds=10.0,
                    local_name="MG-mac",
                    mtu=185,
                    verify_token=slow_verify,
                    server_factory=factory,
                    gatt_props=_FakeGATTProps,
                    gatt_perms=_FakeGATTPerms,
                    tx_pacing_seconds=0.0,
                    post_complete_delay=0.0,
                    poll_interval=0.05,
                    log=logs.append,
                )
            )
            while "srv" not in holder or not holder["srv"].started:
                await asyncio.sleep(0.01)
            srv = holder["srv"]
            rx_char = srv.get_characteristic(MuseBLEConstants.RX_UUID)

            def send_from_worker_thread(payload: bytes, mtu: int = 23) -> None:
                # Simulates WinRT invoking write_request/read_request on a non-loop thread.
                def _worker() -> None:
                    for pkt in MuseBLEFraming.encode_chunks(payload, mtu=mtu):
                        srv.write_request_func(rx_char, pkt)
                    _ = srv.read_request_func(srv.get_characteristic(MuseBLEConstants.TX_UUID))

                t = threading.Thread(target=_worker)
                t.start()
                t.join(timeout=2.0)

            # 1. Hello
            mobile_priv = p256_generate_private_key()
            mobile_pub = p256_public_key_bytes(mobile_priv)
            mobile_nonce = bytes(range(16))
            hello = json.dumps(
                {
                    "action": "pairing_client_hello",
                    "version": 5,
                    "pairing_auth": "none",
                    "pairing_policy": "confirm_app",
                    "mobile_pub": MuseBase64URL.encode(mobile_pub),
                    "mobile_nonce": MuseBase64URL.encode(mobile_nonce),
                }
            ).encode("utf-8")
            send_from_worker_thread(hello)
            msgs = await srv.wait_for_messages(1)
            ready = json.loads(msgs[0].decode("utf-8"))
            self.assertEqual(ready["type"], "pairing_ready")

            ecdh = p256_ecdh(mobile_priv, MuseBase64URL.decode(ready["device_pub"]))
            m_tx, m_rx, sid = MusePairingSession.derive_session_keys(
                ecdh_secret=ecdh,
                mobile_nonce=mobile_nonce,
                device_nonce=MuseBase64URL.decode(ready["device_nonce"]),
                transcript_hash=MuseBase64URL.decode(ready["transcript_hash"]),
            )
            sid_b64 = MuseBase64URL.encode(sid)

            # 2. Client finished
            send_from_worker_thread(
                _encrypt_m2d(m_tx, sid_b64, 0, {"action": "pairing_client_finished"})
            )
            msgs = await srv.wait_for_messages(2)
            self.assertEqual(_decrypt_d2m(m_rx, sid_b64, 0, msgs[1])["status"], "pairing_confirmed")

            # 3. Provision v2 (slow HTTP verify blocked on release_verify)
            prov = _encrypt_m2d(
                m_tx,
                sid_b64,
                1,
                {
                    "action": "provision_v2",
                    "ssid": "Use current connection",
                    "password": "",
                    "token_type": "device",
                    "access_token": "tok_async_123",
                    "refresh_token": "ref_async_456",
                    "api_url_v2": "https://api.muse.ai",
                    "noise_host": "hatch.metaaivm.com",
                },
            )
            send_from_worker_thread(prov)

            # Both wifi_connecting and wifi_connected MUST arrive while verify_token is still blocked!
            msgs = await srv.wait_for_messages(4)
            self.assertEqual(_decrypt_d2m(m_rx, sid_b64, 1, msgs[2])["status"], "wifi_connecting")
            self.assertEqual(_decrypt_d2m(m_rx, sid_b64, 2, msgs[3])["status"], "wifi_connected")
            self.assertFalse(out_path.exists())

            # Wait until verify_token actually enters the worker thread, confirm it's off the event loop.
            self.assertTrue(await asyncio.to_thread(verify_started.wait, 2.0))
            self.assertEqual(len(verify_thread_id), 1)
            self.assertNotEqual(verify_thread_id[0], loop_thread_id)

            # Now release verify_token -> auth_ok sent and file saved.
            release_verify.set()
            msgs = await srv.wait_for_messages(5)
            self.assertEqual(_decrypt_d2m(m_rx, sid_b64, 3, msgs[4])["status"], "auth_ok")

            rc = await server_task
            self.assertEqual(rc, 0)
            self.assertTrue(srv.stopped)
            self.assertTrue(out_path.exists())
            # Also confirm fallback MTU was logged when backend had no negotiated MTU metadata.
            self.assertTrue(any("fallback MTU=185" in line for line in logs))

    async def test_disconnect_resets_session_and_discards_stale_provision(self) -> None:
        """L5: disconnect resets pairing state so a new client can pair cleanly,
        and stale in-flight verification from the previous connection is ignored."""
        logs: list[str] = []
        holder: dict[str, _FakeBlessServer] = {}

        def factory(name: str, loop: asyncio.AbstractEventLoop) -> _FakeBlessServer:
            srv = _FakeBlessServer(name, loop)
            holder["srv"] = srv
            return srv

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "muse-pairing.json"
            server_task = asyncio.create_task(
                ble_server._run_server(
                    sdk_token="mgst_disconnect_test_123",
                    out_path=out_path,
                    timeout_seconds=10.0,
                    local_name="MG-mac",
                    mtu=185,
                    verify_token=lambda rec: (True, "HTTP 200"),
                    server_factory=factory,
                    gatt_props=_FakeGATTProps,
                    gatt_perms=_FakeGATTPerms,
                    tx_pacing_seconds=0.0,
                    post_complete_delay=0.0,
                    poll_interval=0.02,
                    log=logs.append,
                )
            )
            while "srv" not in holder or not holder["srv"].started:
                await asyncio.sleep(0.01)
            srv = holder["srv"]
            rx_char = srv.get_characteristic(MuseBLEConstants.RX_UUID)

            # Start handshake so plaintext_blocked becomes True.
            priv1 = p256_generate_private_key()
            hello1 = json.dumps(
                {
                    "action": "pairing_client_hello",
                    "version": 5,
                    "pairing_auth": "none",
                    "pairing_policy": "confirm_app",
                    "mobile_pub": MuseBase64URL.encode(p256_public_key_bytes(priv1)),
                    "mobile_nonce": MuseBase64URL.encode(bytes(range(16))),
                }
            ).encode("utf-8")
            for pkt in MuseBLEFraming.encode_chunks(hello1, mtu=185):
                srv.write_request_func(rx_char, pkt)
            await srv.wait_for_messages(1)

            # Simulate central disconnect via is_connected() transition True -> False.
            srv.connected = False
            for _ in range(50):
                if any("pairing session reset" in line for line in logs):
                    break
                await asyncio.sleep(0.02)
            self.assertTrue(any("pairing session reset" in line for line in logs))

            # Reconnect: plaintext sensitive command should now return error_encryption_required
            # (proving plaintext_blocked was reset!).
            srv.connected = True
            srv.write_request_func(rx_char, json.dumps({"action": "wifi_scan"}).encode("utf-8"))
            msgs = await srv.wait_for_messages(2)
            self.assertEqual(msgs[1], b"error_encryption_required")

            server_task.cancel()
            try:
                await server_task
            except asyncio.CancelledError:
                pass

    async def test_write_before_is_connected_true_does_not_reset_session(self) -> None:
        """N1: RX writes arriving before is_connected() becomes True (e.g. before Notify subscription)
        must not trigger a false disconnect reset; reset only happens after True -> False transition."""
        logs: list[str] = []
        holder: dict[str, _FakeBlessServer] = {}

        def factory(name: str, loop: asyncio.AbstractEventLoop) -> _FakeBlessServer:
            srv = _FakeBlessServer(name, loop)
            srv.connected = False
            holder["srv"] = srv
            return srv

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "muse-pairing.json"
            server_task = asyncio.create_task(
                ble_server._run_server(
                    sdk_token="mgst_n1_test_token_123",
                    out_path=out_path,
                    timeout_seconds=10.0,
                    local_name="MG-mac",
                    mtu=185,
                    verify_token=lambda rec: (True, "HTTP 200"),
                    server_factory=factory,
                    gatt_props=_FakeGATTProps,
                    gatt_perms=_FakeGATTPerms,
                    tx_pacing_seconds=0.0,
                    post_complete_delay=0.0,
                    poll_interval=0.01,
                    log=logs.append,
                )
            )
            while "srv" not in holder or not holder["srv"].started:
                await asyncio.sleep(0.01)
            srv = holder["srv"]
            rx_char = srv.get_characteristic(MuseBLEConstants.RX_UUID)

            # Client writes hello while server.is_connected() is still False (Notify not yet subscribed).
            mobile_priv = p256_generate_private_key()
            mobile_nonce = bytes(range(16))
            hello = json.dumps(
                {
                    "action": "pairing_client_hello",
                    "version": 5,
                    "pairing_auth": "none",
                    "pairing_policy": "confirm_app",
                    "mobile_pub": MuseBase64URL.encode(p256_public_key_bytes(mobile_priv)),
                    "mobile_nonce": MuseBase64URL.encode(mobile_nonce),
                }
            ).encode("utf-8")
            for pkt in MuseBLEFraming.encode_chunks(hello, mtu=185):
                srv.write_request_func(rx_char, pkt)
            msgs = await srv.wait_for_messages(1)
            ready = json.loads(msgs[0].decode("utf-8"))
            self.assertEqual(ready["type"], "pairing_ready")

            # Let _connection_watcher poll several times while connected remains False.
            await asyncio.sleep(0.08)
            self.assertFalse(any("pairing session reset" in line for line in logs))

            # Handshake session must still be intact (client_finished decrypts & confirms).
            ecdh = p256_ecdh(mobile_priv, MuseBase64URL.decode(ready["device_pub"]))
            m_tx, m_rx, sid = MusePairingSession.derive_session_keys(
                ecdh_secret=ecdh,
                mobile_nonce=mobile_nonce,
                device_nonce=MuseBase64URL.decode(ready["device_nonce"]),
                transcript_hash=MuseBase64URL.decode(ready["transcript_hash"]),
            )
            sid_b64 = MuseBase64URL.encode(sid)
            finished = _encrypt_m2d(m_tx, sid_b64, 0, {"action": "pairing_client_finished"})
            for pkt in MuseBLEFraming.encode_chunks(finished, mtu=185):
                srv.write_request_func(rx_char, pkt)
            msgs = await srv.wait_for_messages(2)
            self.assertEqual(_decrypt_d2m(m_rx, sid_b64, 0, msgs[1])["status"], "pairing_confirmed")

            # Once watcher observes connected==True and then False, disconnect reset MUST fire.
            srv.connected = True
            await asyncio.sleep(0.04)
            self.assertFalse(any("pairing session reset" in line for line in logs))

            srv.connected = False
            for _ in range(50):
                if any("pairing session reset" in line for line in logs):
                    break
                await asyncio.sleep(0.01)
            self.assertTrue(any("pairing session reset" in line for line in logs))

            server_task.cancel()
            try:
                await server_task
            except asyncio.CancelledError:
                pass

    def test_finish_provision_ignores_stale_generation_after_reset(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "muse-pairing.json"
            session = MusePairingSession(
                "gadget-222222",
                "hatch-link:02:ad:70:22:22:22",
                "02:ad:70:22:22:22",
                "0.2.0",
                "mgst_12345678",
            )
            handler = PairingProtocolHandler(
                session=session,
                out_path=out_path,
                verify_token=lambda rec: (True, "HTTP 200"),
                log=lambda _: None,
            )
            priv = p256_generate_private_key()
            mobile_nonce = bytes(range(16))
            ready_pkts, _ = handler.handle_message_staged(
                json.dumps(
                    {
                        "action": "pairing_client_hello",
                        "version": 5,
                        "pairing_auth": "none",
                        "pairing_policy": "confirm_app",
                        "mobile_pub": MuseBase64URL.encode(p256_public_key_bytes(priv)),
                        "mobile_nonce": MuseBase64URL.encode(mobile_nonce),
                    }
                ).encode("utf-8"),
                decrypted=False,
            )
            asm = MuseBLEChunkAssembler()
            ready_raw = b""
            for p in ready_pkts:
                m = asm.feed(p)
                if m is not None:
                    ready_raw = m
            ready = json.loads(ready_raw.decode("utf-8"))
            ecdh = p256_ecdh(priv, MuseBase64URL.decode(ready["device_pub"]))
            m_tx, _, sid = MusePairingSession.derive_session_keys(
                ecdh_secret=ecdh,
                mobile_nonce=mobile_nonce,
                device_nonce=MuseBase64URL.decode(ready["device_nonce"]),
                transcript_hash=MuseBase64URL.decode(ready["transcript_hash"]),
            )
            sid_b64 = MuseBase64URL.encode(sid)
            handler.handle_message_staged(
                _encrypt_m2d(m_tx, sid_b64, 0, {"action": "pairing_client_finished"}),
                decrypted=False,
            )
            _, pending = handler.handle_message_staged(
                _encrypt_m2d(
                    m_tx,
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
                ),
                decrypted=False,
            )
            assert pending is not None
            record, gen = pending
            # Simulate disconnect while HTTP verification was in flight.
            handler.reset_connection()
            final_pkts = handler.finish_provision(record, True, "HTTP 200", expected_generation=gen)
            self.assertEqual(final_pkts, [])
            self.assertFalse(out_path.exists())
            self.assertFalse(handler.completed)

    def test_extract_negotiated_mtu_backends(self) -> None:
        # BlueZ D-Bus WriteValue options dict
        self.assertEqual(
            ble_server.extract_negotiated_mtu(object(), kwargs={"options": {"mtu": 64}}),
            64,
        )
        # CoreBluetooth CBCentral maximumUpdateValueLength (+3 for ATT header)
        cb_central = types.SimpleNamespace(maximumUpdateValueLength=100)
        self.assertEqual(
            ble_server.extract_negotiated_mtu(object(), kwargs={"central": cb_central}),
            103,
        )
        # WinRT GattLocalCharacteristic subscribed_clients -> min(session.max_pdu_size)
        winrt_tx = _FakeCharacteristic(
            MuseBLEConstants.TX_UUID,
            obj=types.SimpleNamespace(
                subscribed_clients=[
                    types.SimpleNamespace(session=types.SimpleNamespace(max_pdu_size=128)),
                    types.SimpleNamespace(session=types.SimpleNamespace(max_pdu_size=40)),
                ]
            ),
        )
        self.assertEqual(ble_server.extract_negotiated_mtu(object(), tx_char=winrt_tx), 40)
        # Unavailable returns None
        self.assertIsNone(ble_server.extract_negotiated_mtu(object()))

    async def test_negotiated_mtu_used_for_tx_chunking(self) -> None:
        """L5: when backend reports negotiated MTU (e.g. WinRT max_pdu_size=40), TX packets obey it."""
        logs: list[str] = []
        holder: dict[str, _FakeBlessServer] = {}
        winrt_obj = types.SimpleNamespace(
            subscribed_clients=[
                types.SimpleNamespace(session=types.SimpleNamespace(max_pdu_size=40))
            ]
        )

        def factory(name: str, loop: asyncio.AbstractEventLoop) -> _FakeBlessServer:
            srv = _FakeBlessServer(name, loop, tx_obj=winrt_obj)
            holder["srv"] = srv
            return srv

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "muse-pairing.json"
            server_task = asyncio.create_task(
                ble_server._run_server(
                    sdk_token="mgst_mtu_test_token_123",
                    out_path=out_path,
                    timeout_seconds=10.0,
                    local_name="MG-mac",
                    mtu=185,
                    verify_token=lambda rec: (True, "HTTP 200"),
                    server_factory=factory,
                    gatt_props=_FakeGATTProps,
                    gatt_perms=_FakeGATTPerms,
                    tx_pacing_seconds=0.0,
                    post_complete_delay=0.0,
                    poll_interval=0.05,
                    log=logs.append,
                )
            )
            while "srv" not in holder or not holder["srv"].started:
                await asyncio.sleep(0.01)
            srv = holder["srv"]
            rx_char = srv.get_characteristic(MuseBLEConstants.RX_UUID)
            srv.write_request_func(rx_char, json.dumps({"action": "get_device_info"}).encode("utf-8"))
            msgs = await srv.wait_for_messages(1)
            info = json.loads(msgs[0].decode("utf-8"))
            self.assertEqual(info["type"], "device_info")
            # Negotiated MTU=40 -> ATT notify max payload = 40 - 3 = 37 bytes per packet.
            self.assertGreater(len(srv.tx_packets), 1)
            self.assertTrue(all(len(p) <= 37 for p in srv.tx_packets))
            self.assertTrue(any("BLE negotiated MTU=40 (using MTU=40)" in line for line in logs))

            server_task.cancel()
            try:
                await server_task
            except asyncio.CancelledError:
                pass


if __name__ == "__main__":
    unittest.main()
