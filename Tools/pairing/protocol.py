"""Muse Community Pairing v5 protocol, BLE chunk framing, and credential handling.

Ported from Sources/Core/MusePairing.swift and Scripts/muse-pair.swift
(originally derived from Meta's Muse Gadget SDK, Apache-2.0).
Zero external dependencies — testable with Python's standard library alone.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Mapping

from .crypto import (
    CryptoError,
    aes_gcm_decrypt,
    aes_gcm_encrypt,
    hkdf_expand,
    hkdf_sha256,
    p256_ecdh,
    p256_generate_private_key,
    p256_public_key_bytes,
)


class MuseBLEConstants:
    SERVICE_UUID = "7fdd3d1c-38ea-46cf-8b46-314ecf5f240c"
    RX_UUID = "4d593029-28a2-4a6e-a1f0-3c2d5e8f9b01"
    TX_UUID = "d75dc4ca-7b2b-4e9c-8f0a-1d2e3f4a5b6c"
    LOCAL_NAME = "MG-mac"
    DEFAULT_API_BASE = "https://api.muse.ai"
    DEFAULT_NOISE_HOST = "hatch.metaaivm.com"
    ALLOWED_API_URLS = frozenset({"https://api.muse.ai", "https://hatch-api.meta.ai"})
    ALLOWED_NOISE_HOSTS = frozenset({"hatch.metaaivm.com"})


class MuseServerHosts:
    @staticmethod
    def api_allowed(url: str | None) -> bool:
        if not url:
            return True
        return url in MuseBLEConstants.ALLOWED_API_URLS

    @staticmethod
    def noise_allowed(host: str | None) -> bool:
        if not host:
            return True
        return host in MuseBLEConstants.ALLOWED_NOISE_HOSTS

    @staticmethod
    def api_root(api_url_v2: str | None) -> str:
        chosen = api_url_v2 if MuseServerHosts.api_allowed(api_url_v2) else ""
        base = chosen or MuseBLEConstants.DEFAULT_API_BASE
        return base[:-1] if base.endswith("/") else base

    @staticmethod
    def noise_host(saved: str | None) -> str:
        if not saved or not MuseServerHosts.noise_allowed(saved):
            return MuseBLEConstants.DEFAULT_NOISE_HOST
        return saved


class MusePairingError(Exception):
    def __init__(self, status: str) -> None:
        super().__init__(status)
        self.status = status


@dataclass(eq=True)
class MusePairingRecord:
    node_id: str
    access_token: str
    refresh_token: str
    username: str = ""
    api_url: str = ""
    api_url_v2: str = MuseBLEConstants.DEFAULT_API_BASE
    noise_host: str = MuseBLEConstants.DEFAULT_NOISE_HOST
    preferred_vm_id: str = ""
    sdk_token: str | None = None

    def __repr__(self) -> str:
        # Never expose tokens in logs or tracebacks.
        return (
            f"MusePairingRecord(node_id={self.node_id!r}, username={self.username!r}, "
            f"api_url_v2={self.api_url_v2!r}, noise_host={self.noise_host!r}, "
            f"preferred_vm_id={self.preferred_vm_id!r}, access_token='<redacted>', "
            f"refresh_token='<redacted>', sdk_token={'<redacted>' if self.sdk_token else None!r})"
        )

    def to_dict(self) -> dict[str, Any]:
        obj: dict[str, Any] = {
            "node_id": self.node_id,
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "username": self.username,
            "api_url": self.api_url,
            "api_url_v2": self.api_url_v2,
            "noise_host": self.noise_host,
            "preferred_vm_id": self.preferred_vm_id,
        }
        if self.sdk_token is not None:
            obj["sdk_token"] = self.sdk_token
        return obj

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> MusePairingRecord:
        node_id = data.get("node_id")
        access_token = data.get("access_token")
        refresh_token = data.get("refresh_token")
        if not (isinstance(node_id, str) and isinstance(access_token, str) and isinstance(refresh_token, str)):
            raise ValueError("Missing required string fields in pairing record")
        sdk_token = data.get("sdk_token")
        if sdk_token is not None and not isinstance(sdk_token, str):
            sdk_token = None
        return cls(
            node_id=node_id,
            access_token=access_token,
            refresh_token=refresh_token,
            username=data.get("username") if isinstance(data.get("username"), str) else "",
            api_url=data.get("api_url") if isinstance(data.get("api_url"), str) else "",
            api_url_v2=(
                data.get("api_url_v2")
                if isinstance(data.get("api_url_v2"), str)
                else MuseBLEConstants.DEFAULT_API_BASE
            ),
            noise_host=(
                data.get("noise_host")
                if isinstance(data.get("noise_host"), str)
                else MuseBLEConstants.DEFAULT_NOISE_HOST
            ),
            preferred_vm_id=data.get("preferred_vm_id") if isinstance(data.get("preferred_vm_id"), str) else "",
            sdk_token=sdk_token,
        )


@dataclass(frozen=True)
class MuseVM:
    vm_id: str
    vm_name: str
    vm_url: str
    vm_auth_token: str
    is_default: bool

    def __repr__(self) -> str:
        return (
            f"MuseVM(vm_id={self.vm_id!r}, vm_name={self.vm_name!r}, "
            f"vm_url={self.vm_url!r}, vm_auth_token='<redacted>', is_default={self.is_default!r})"
        )


class MuseVMSelector:
    @staticmethod
    def session_id(vm: MuseVM) -> str:
        if vm.vm_id:
            return vm.vm_id
        sep = "://"
        idx = vm.vm_url.find(sep)
        if idx < 0:
            return ""
        host = vm.vm_url[idx + len(sep) :]
        dot = host.find(".")
        if dot <= 0:
            return ""
        label = host[:dot]
        if all(c.isascii() and (c.isalnum() or c == "-") for c in label):
            return label
        return ""

    @staticmethod
    def select(vms: list[MuseVM], preferred: str) -> tuple[MuseVM, str] | None:
        valid = []
        for vm in vms:
            sid = MuseVMSelector.session_id(vm)
            if sid:
                valid.append((vm, sid))
        if not valid:
            return None
        if preferred:
            for item in valid:
                if item[1] == preferred:
                    return item
        for item in valid:
            if item[0].is_default:
                return item
        return valid[0]

    @staticmethod
    def sanitize_preferred_vm(value: Any) -> str:
        if not isinstance(value, str) or not value or len(value) > 64:
            return ""
        if all(0x21 <= ord(ch) <= 0x7E for ch in value):
            return value
        return ""


class MuseBLEFraming:
    CHUNK_MAGIC = 0xFE
    HEADER_BYTES = 3
    MAX_PACKET_BYTES = 160
    MAX_CHUNKS = 255
    MAX_MESSAGE_BYTES = 8192

    @classmethod
    def encode_chunks(cls, data: bytes, mtu: int = 23) -> list[bytes]:
        notify_max = min(mtu - 3 if mtu > 3 else 20, cls.MAX_PACKET_BYTES)
        usable = max(1, notify_max - cls.HEADER_BYTES)
        if not data:
            return [bytes([cls.CHUNK_MAGIC, 0, 1])]
        total = (len(data) + usable - 1) // usable
        if total > cls.MAX_CHUNKS:
            raise MusePairingError("error_payload_too_large")
        packets: list[bytes] = []
        for i in range(total):
            start = i * usable
            end = min(start + usable, len(data))
            packets.append(bytes([cls.CHUNK_MAGIC, i, total]) + data[start:end])
        return packets


class MuseBLEChunkAssembler:
    def __init__(self, max_bytes: int = MuseBLEFraming.MAX_MESSAGE_BYTES) -> None:
        self._max_bytes = max_bytes
        self._buf = bytearray()
        self._total = 0
        self._next = 0

    def reset(self) -> None:
        self._buf.clear()
        self._total = 0
        self._next = 0

    def feed(self, packet: bytes) -> bytes | None:
        if len(packet) < MuseBLEFraming.HEADER_BYTES or packet[0] != MuseBLEFraming.CHUNK_MAGIC:
            return packet
        index = packet[1]
        tot = packet[2]
        fragment = packet[MuseBLEFraming.HEADER_BYTES :]
        if tot == 0:
            self.reset()
            return None
        if index == 0 or tot != self._total:
            self.reset()
            self._total = tot
        if index != self._next or index >= self._total:
            self.reset()
            return None
        if len(self._buf) + len(fragment) > self._max_bytes:
            self.reset()
            return None
        self._buf.extend(fragment)
        self._next = index + 1
        if self._next < self._total:
            return None
        message = bytes(self._buf)
        self.reset()
        return message


class MuseBase64URL:
    _ALLOWED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")

    @staticmethod
    def encode(data: bytes) -> str:
        return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")

    @classmethod
    def decode(cls, text: Any, max_chars: int = 4096) -> bytes:
        if (
            not isinstance(text, str)
            or not text
            or len(text) > max_chars
            or len(text) % 4 == 1
            or any(ch not in cls._ALLOWED for ch in text)
        ):
            raise MusePairingError("error_pairing_invalid_hello")
        rem = len(text) % 4
        padded = text + ("=" * (4 - rem) if rem else "")
        try:
            return base64.urlsafe_b64decode(padded.encode("ascii"))
        except Exception as exc:
            raise MusePairingError("error_pairing_invalid_hello") from exc


class MusePairingSession:
    class State(str, Enum):
        IDLE = "idle"
        WAIT_CLIENT_FINISHED = "waitClientFinished"
        READY = "ready"
        PROVISIONING = "provisioning"

    VERSION = 5
    MODEL = "hatch_link"
    CIPHER_SUITE = "p256-hkdf-sha256-aes-gcm-v1"
    POLICY_APP = "confirm_app"
    POLICY_BUTTON = "confirm_press"
    AUTH_COMMUNITY = "none"
    AUTH_OFFICIAL = "fleet_ecdsa_p256_v1"
    RECORD_LABEL = "hatch-link ble setup v1"
    SESSION_ID_LABEL = b"hatch-link session id v1"

    def __init__(
        self,
        node_id: str,
        device_id: str,
        mac: str,
        firmware_version: str,
        sdk_token: str | None,
    ) -> None:
        self.node_id = node_id
        self.device_id = device_id
        self.mac = mac
        self.firmware_version = firmware_version or "unknown"
        self.sdk_token = sdk_token

        self._state = self.State.IDLE
        self._rx_key: bytes | None = None
        self._tx_key: bytes | None = None
        self._session_id_b64 = ""
        self._rx_counter = 0
        self._tx_counter = 0
        self._generation = 0

    @property
    def current_state(self) -> State:
        return self._state

    @property
    def is_confirmed(self) -> bool:
        return self._state in (self.State.READY, self.State.PROVISIONING)

    @property
    def generation(self) -> int:
        return self._generation

    def reset(self) -> None:
        self._generation += 1
        self._state = self.State.IDLE
        self._rx_key = None
        self._tx_key = None
        self._session_id_b64 = ""
        self._rx_counter = 0
        self._tx_counter = 0

    def device_info(self, network_ready: bool = True) -> dict[str, Any]:
        return {
            "type": "device_info",
            "node_id": self.node_id,
            "version": self.firmware_version,
            "device_id": self.device_id,
            "mac": self.mac,
            "model": self.MODEL,
            "pairing_protocol": self.VERSION,
            "pairing_auth": self.AUTH_COMMUNITY,
            "pairing_auth_epoch": 0,
            "pairing_policy": self.POLICY_APP,
            "build_sha": "",
            "network_ready": network_ready,
        }

    @classmethod
    def build_transcript(
        cls,
        *,
        community: bool,
        auth_epoch: int,
        policy: str,
        device_id: str,
        node_id: str,
        mac: str,
        firmware_version: str,
        mobile_pub: str,
        device_pub: str,
        mobile_nonce: str,
        device_nonce: str,
    ) -> str:
        timeout = 60 if policy == cls.POLICY_BUTTON else 0
        auth = cls.AUTH_COMMUNITY if community else cls.AUTH_OFFICIAL
        return "\n".join(
            [
                f"hatch-link-pairing-v{cls.VERSION}",
                f"version={cls.VERSION}",
                "initiator_role=mobile",
                "responder_role=link",
                f"device_id={device_id}",
                f"node_id={node_id}",
                f"mac={mac}",
                f"model={cls.MODEL}",
                f"firmware_version={firmware_version}",
                f"selected_cipher_suite={cls.CIPHER_SUITE}",
                f"pairing_auth={auth}",
                f"pairing_auth_epoch={auth_epoch}",
                f"pairing_policy={policy}",
                f"confirm_timeout_seconds={timeout}",
                f"mobile_pub={mobile_pub}",
                f"device_pub={device_pub}",
                f"mobile_nonce={mobile_nonce}",
                f"device_nonce={device_nonce}",
            ]
        )

    @classmethod
    def derive_session_keys(
        cls,
        *,
        ecdh_secret: bytes,
        mobile_nonce: bytes,
        device_nonce: bytes,
        transcript_hash: bytes,
    ) -> tuple[bytes, bytes, bytes]:
        salt = hashlib.sha256(mobile_nonce + device_nonce + transcript_hash).digest()
        session_secret = hkdf_sha256(ecdh_secret, salt, cls.RECORD_LABEL.encode("utf-8"), 32)
        mobile_tx = hkdf_expand(session_secret, b"mobile->device", 32)
        mobile_rx = hkdf_expand(session_secret, b"device->mobile", 32)
        session_id = hashlib.sha256(cls.SESSION_ID_LABEL + transcript_hash + ecdh_secret).digest()[:16]
        return (mobile_tx, mobile_rx, session_id)

    @staticmethod
    def record_nonce(direction: int, counter: int) -> bytes:
        return bytes([direction & 0xFF, 0, 0, 0]) + counter.to_bytes(8, "big")

    @classmethod
    def record_aad(cls, session_id_b64: str, direction: int, counter: int) -> bytes:
        arrow = "m2d" if direction == 0 else "d2m"
        return f"{cls.RECORD_LABEL}|{session_id_b64}|{arrow}|{counter}".encode("utf-8")

    def handle_hello(
        self,
        message: dict[str, Any],
        *,
        device_private_key: bytes | None = None,
        device_nonce: bytes | None = None,
    ) -> dict[str, Any]:
        ver = message.get("version")
        valid_ver = type(ver) is int and ver == self.VERSION
        if (
            not valid_ver
            or message.get("pairing_auth") != self.AUTH_COMMUNITY
            or message.get("pairing_policy") != self.POLICY_APP
        ):
            raise MusePairingError("error_pairing_invalid_hello")
        self.reset()
        try:
            mobile_pub_data = MuseBase64URL.decode(message.get("mobile_pub"))
            mobile_nonce_data = MuseBase64URL.decode(message.get("mobile_nonce"))
            if len(mobile_pub_data) != 65 or mobile_pub_data[0] != 0x04 or len(mobile_nonce_data) != 16:
                raise MusePairingError("error_pairing_invalid_hello")
            priv = device_private_key if device_private_key is not None else p256_generate_private_key()
            ecdh_secret = p256_ecdh(priv, mobile_pub_data)
            dev_pub_data = p256_public_key_bytes(priv)
        except (MusePairingError, CryptoError) as exc:
            self.reset()
            raise MusePairingError("error_pairing_invalid_hello") from exc

        dev_nonce_data = device_nonce if device_nonce is not None else secrets.token_bytes(16)
        transcript = self.build_transcript(
            community=True,
            auth_epoch=0,
            policy=self.POLICY_APP,
            device_id=self.device_id,
            node_id=self.node_id,
            mac=self.mac,
            firmware_version=self.firmware_version,
            mobile_pub=MuseBase64URL.encode(mobile_pub_data),
            device_pub=MuseBase64URL.encode(dev_pub_data),
            mobile_nonce=MuseBase64URL.encode(mobile_nonce_data),
            device_nonce=MuseBase64URL.encode(dev_nonce_data),
        )
        transcript_hash = hashlib.sha256(transcript.encode("utf-8")).digest()
        mobile_tx, mobile_rx, session_id = self.derive_session_keys(
            ecdh_secret=ecdh_secret,
            mobile_nonce=mobile_nonce_data,
            device_nonce=dev_nonce_data,
            transcript_hash=transcript_hash,
        )
        self._rx_key = mobile_tx
        self._tx_key = mobile_rx
        self._session_id_b64 = MuseBase64URL.encode(session_id)
        self._rx_counter = 0
        self._tx_counter = 0
        self._state = self.State.WAIT_CLIENT_FINISHED
        return {
            "type": "pairing_ready",
            "version": self.VERSION,
            "device_id": self.device_id,
            "node_id": self.node_id,
            "mac": self.mac,
            "model": self.MODEL,
            "firmware_version": self.firmware_version,
            "pairing_auth": self.AUTH_COMMUNITY,
            "pairing_auth_epoch": 0,
            "pairing_policy": self.POLICY_APP,
            "device_pub": MuseBase64URL.encode(dev_pub_data),
            "device_nonce": MuseBase64URL.encode(dev_nonce_data),
            "transcript_hash": MuseBase64URL.encode(transcript_hash),
            "session_id": self._session_id_b64,
        }

    def decrypt(self, envelope: dict[str, Any]) -> str:
        if self._state == self.State.IDLE or self._rx_key is None:
            self.reset()
            raise MusePairingError("error_pairing_decrypt")
        try:
            counter_str = envelope.get("counter")
            if (
                envelope.get("session_id") != self._session_id_b64
                or not isinstance(counter_str, str)
                or not counter_str
                or not counter_str.isascii()
                or not counter_str.isdigit()
            ):
                raise MusePairingError("error_pairing_decrypt")
            counter = int(counter_str)
            if counter != self._rx_counter or counter >= (1 << 64):
                raise MusePairingError("error_pairing_decrypt")
            ct = MuseBase64URL.decode(envelope.get("ciphertext"), max_chars=16384)
            tag = MuseBase64URL.decode(envelope.get("tag"))
            if len(tag) != 16:
                raise MusePairingError("error_pairing_decrypt")
            nonce = self.record_nonce(direction=0, counter=counter)
            aad = self.record_aad(self._session_id_b64, direction=0, counter=counter)
            plain = aes_gcm_decrypt(self._rx_key, nonce, ct, tag, aad)
            text = plain.decode("utf-8")
            self._rx_counter += 1
            return text
        except Exception as exc:
            self.reset()
            raise MusePairingError("error_pairing_decrypt") from exc

    def handle_client_finished(self, command: dict[str, Any]) -> bool:
        if (
            len(command) != 1
            or command.get("action") != "pairing_client_finished"
            or self._state != self.State.WAIT_CLIENT_FINISHED
            or self._rx_counter != 1
        ):
            self.reset()
            return False
        self._generation += 1
        self._state = self.State.READY
        return True

    def mark_provisioning(self) -> bool:
        if self._state == self.State.READY:
            self._generation += 1
            self._state = self.State.PROVISIONING
        return self._state == self.State.PROVISIONING

    def encrypt_json(self, plaintext: str) -> dict[str, Any] | None:
        if self._state == self.State.IDLE or self._tx_key is None:
            return None
        counter = self._tx_counter
        nonce = self.record_nonce(direction=1, counter=counter)
        aad = self.record_aad(self._session_id_b64, direction=1, counter=counter)
        ct, tag = aes_gcm_encrypt(self._tx_key, nonce, plaintext.encode("utf-8"), aad)
        self._tx_counter += 1
        return {
            "type": "pairing_encrypted",
            "session_id": self._session_id_b64,
            "counter": str(counter),
            "ciphertext": MuseBase64URL.encode(ct),
            "tag": MuseBase64URL.encode(tag),
        }

    def encrypt_status(self, status: str) -> dict[str, Any] | None:
        msg: dict[str, Any] = {"type": "status", "status": status}
        if self.sdk_token and status == "pairing_confirmed":
            msg["sdk_token"] = self.sdk_token
        text = json.dumps(msg, sort_keys=True, separators=(",", ":"))
        return self.encrypt_json(text)


# ---------------------------------------------------------------------------
# Identity, token loading, file saving, and BLE message handler
# ---------------------------------------------------------------------------

def generate_device_identity() -> tuple[str, str, str]:
    """Generate a locally-administered MAC, node_id, and device_id matching muse-pair.swift."""
    hex6 = f"{secrets.randbits(24):06x}"
    mac = f"02:ad:70:{hex6[0:2]}:{hex6[2:4]}:{hex6[4:6]}"
    node_id = f"gadget-{hex6}"
    device_id = f"hatch-link:{mac}"
    return (node_id, device_id, mac)


def load_sdk_token(token_file: str | Path) -> str:
    """Read and validate a Muse SDK token from a file without exposing its value."""
    path = Path(token_file)
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"Could not read token file: {path}") from exc
    token = raw.strip()
    if not token.startswith("mgst_") or len(token) < 12:
        raise ValueError("SDK token must start with mgst_ and be at least 12 characters")
    return token


def default_pairing_out_path(
    *,
    is_windows: bool | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Return a user-private default output path outside the git repository.

    On Windows, POSIX chmod 0600 does not enforce ACLs, so storing under
    %LOCALAPPDATA%\\MuseDive keeps the file inside the current user's profile.
    """
    win = (os.name == "nt") if is_windows is None else is_windows
    environ = os.environ if env is None else env
    if win:
        local_app_data = environ.get("LOCALAPPDATA")
        base = Path(local_app_data) if local_app_data else (Path.home() / "AppData" / "Local")
        return base / "MuseDive" / "muse-pairing.json"
    xdg_config = environ.get("XDG_CONFIG_HOME")
    base = Path(xdg_config) if xdg_config else (Path.home() / ".config")
    return base / "musedive" / "muse-pairing.json"


def save_pairing_record(record: MusePairingRecord, out_path: str | Path) -> Path:
    """Write muse-pairing.json with 0600 permissions on POSIX (0700 for newly created parent dirs)."""
    path = Path(out_path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    payload = record.to_json().encode("utf-8")
    if os.name == "posix":
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        fd = os.open(str(path), flags, 0o600)
        try:
            os.fchmod(fd, 0o600)
            os.write(fd, payload)
        finally:
            os.close(fd)
    else:
        path.write_bytes(payload)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return path


class _StripAuthRedirectHandler(urllib.request.HTTPRedirectHandler):
    """HTTP redirect handler that never forwards Authorization headers."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            for key in list(new_req.headers.keys()):
                if key.lower() == "authorization":
                    del new_req.headers[key]
            for key in list(new_req.unredirected_hdrs.keys()):
                if key.lower() == "authorization":
                    del new_req.unredirected_hdrs[key]
        return new_req


def build_no_auth_redirect_opener() -> urllib.request.OpenerDirector:
    """Build a urllib opener that strips Authorization headers on any HTTP redirect."""
    return urllib.request.build_opener(_StripAuthRedirectHandler())


def verify_token_http(record: MusePairingRecord, timeout: float = 15.0) -> tuple[bool, str]:
    """Verify the access token against GET /fetch_vms. Never returns or logs secrets."""
    root = MuseServerHosts.api_root(record.api_url_v2)
    url = f"{root}/fetch_vms"
    req = urllib.request.Request(
        url,
        method="GET",
        headers={
            "Authorization": f"Bearer {record.access_token}",
            "X-API-Version": "1.0.0",
            "User-Agent": "advpilot-ios/0.2.0",
        },
    )
    opener = build_no_auth_redirect_opener()
    try:
        with opener.open(req, timeout=timeout) as resp:
            code = getattr(resp, "status", 200)
            if code == 200:
                return (True, "HTTP 200")
            return (False, f"HTTP {code}")
    except urllib.error.HTTPError as exc:
        return (False, f"HTTP {exc.code}")
    except Exception as exc:
        return (False, f"network error: {type(exc).__name__}")


class PairingProtocolHandler:
    """Transport-agnostic BLE pairing protocol state machine (mirrors Scripts/muse-pair.swift)."""

    SENSITIVE_ACTIONS = frozenset(
        {"provision", "provision_v2", "wifi_scan", "ota", "device.ota", "unpair", "set_wifi", "set_auth"}
    )

    def __init__(
        self,
        session: MusePairingSession,
        out_path: str | Path,
        *,
        mtu: int = 185,
        verify_token: Callable[[MusePairingRecord], tuple[bool, str]] = verify_token_http,
        log: Callable[[str], None] | None = None,
    ) -> None:
        self.session = session
        self.out_path = Path(out_path)
        self.mtu = mtu
        self._verify_token = verify_token
        self._log = log or (lambda msg: print(msg, flush=True))
        self.assembler = MuseBLEChunkAssembler()
        self.plaintext_blocked = False
        self.completed = False
        self.saved_record: MusePairingRecord | None = None

    def reset_connection(self) -> None:
        if not self.completed:
            self.assembler.reset()
            self.plaintext_blocked = False
            self.session.reset()

    def verify_token(self, record: MusePairingRecord) -> tuple[bool, str]:
        """Run the configured token verifier (intended to be called off the event loop)."""
        return self._verify_token(record)

    def handle_ble_write(self, packet: bytes) -> list[bytes]:
        """Feed an incoming BLE RX write packet; synchronously completes any verification."""
        immediate, pending = self.handle_ble_write_staged(packet)
        if pending is None:
            return immediate
        record, generation = pending
        ok, detail = self.verify_token(record)
        return immediate + self.finish_provision(record, ok, detail, expected_generation=generation)

    def handle_ble_write_staged(
        self, packet: bytes
    ) -> tuple[list[bytes], tuple[MusePairingRecord, int] | None]:
        """Feed an incoming BLE RX write packet without blocking on HTTP token verification.

        Returns `(immediate_packets, pending_provision)`. When `pending_provision` is not None,
        callers should transmit `immediate_packets` first (`wifi_connecting`, `wifi_connected`),
        run `verify_token(record)` in an executor, and then call `finish_provision(...)`.
        """
        message = self.assembler.feed(packet)
        if message is None:
            return ([], None)
        return self.handle_message_staged(message, decrypted=False)

    def handle_message(self, raw: bytes, *, decrypted: bool) -> list[bytes]:
        immediate, pending = self.handle_message_staged(raw, decrypted=decrypted)
        if pending is None:
            return immediate
        record, generation = pending
        ok, detail = self.verify_token(record)
        return immediate + self.finish_provision(record, ok, detail, expected_generation=generation)

    def handle_message_staged(
        self, raw: bytes, *, decrypted: bool
    ) -> tuple[list[bytes], tuple[MusePairingRecord, int] | None]:
        try:
            obj = json.loads(raw.decode("utf-8"))
        except Exception:
            return (self._encode_status("error_invalid_command"), None)
        if not isinstance(obj, dict):
            return (self._encode_status("error_invalid_command"), None)

        action = obj.get("action") if isinstance(obj.get("action"), str) else ""
        self._log(f"RX action={action} decrypted={decrypted}")

        if not decrypted and action == "pairing_client_hello":
            try:
                ready = self.session.handle_hello(obj)
                self.plaintext_blocked = True
                return (self._encode_json(ready), None)
            except MusePairingError as exc:
                return (self._encode_status(exc.status), None)
            except Exception:
                return (self._encode_status("error_pairing_invalid_hello"), None)

        if not decrypted and action == "pairing_encrypted":
            try:
                plain = self.session.decrypt(obj)
            except MusePairingError as exc:
                return (self._encode_status(exc.status), None)
            except Exception:
                return (self._encode_status("error_pairing_decrypt"), None)
            return self.handle_message_staged(plain.encode("utf-8"), decrypted=True)

        if action == "get_device_info":
            return (self._encode_json(self.session.device_info(network_ready=True)), None)

        if not decrypted and self.plaintext_blocked:
            # Ignore plaintext commands once pairing handshake has started.
            return ([], None)

        if not decrypted and action in self.SENSITIVE_ACTIONS:
            return (self._encode_status("error_encryption_required"), None)

        if decrypted and action == "pairing_client_finished":
            if self.session.handle_client_finished(obj):
                self._log("Pairing confirmed by Muse app!")
                return (self._encode_status("pairing_confirmed"), None)
            return (self._encode_status("error_pairing_decrypt"), None)

        if decrypted and action in self.SENSITIVE_ACTIONS and not self.session.is_confirmed:
            return (self._encode_status("error_pairing_confirm_required"), None)

        if decrypted and action == "wifi_scan":
            return (
                self._encode_encrypted_json(
                    {
                        "type": "wifi_scan_result",
                        "networks": [{"ssid": "Use current connection", "rssi": -40, "secure": False}],
                    }
                ),
                None,
            )

        if decrypted and action == "provision_v2":
            return self._start_provision(obj)

        return (self._encode_status("error_unknown_action"), None)

    def _start_provision(
        self, cmd: dict[str, Any]
    ) -> tuple[list[bytes], tuple[MusePairingRecord, int] | None]:
        def _str(key: str) -> str:
            v = cmd.get(key)
            return v if isinstance(v, str) else ""

        if (
            not isinstance(cmd.get("ssid"), str)
            or not isinstance(cmd.get("password"), str)
            or not _str("access_token")
            or not _str("refresh_token")
            or _str("token_type") != "device"
        ):
            return (self._encode_status("error_missing_credentials"), None)

        api_url = _str("api_url")
        api_url_v2 = _str("api_url_v2")
        noise_host = _str("noise_host")
        if (
            not MuseServerHosts.api_allowed(api_url)
            or not MuseServerHosts.api_allowed(api_url_v2)
            or not MuseServerHosts.noise_allowed(noise_host)
        ):
            return (self._encode_status("error_invalid_host"), None)

        if not self.session.mark_provisioning():
            return (self._encode_status("error_pairing_confirm_required"), None)

        record = MusePairingRecord(
            node_id=self.session.node_id,
            access_token=_str("access_token"),
            refresh_token=_str("refresh_token"),
            username=_str("username"),
            api_url=api_url,
            api_url_v2=api_url_v2 or MuseBLEConstants.DEFAULT_API_BASE,
            noise_host=noise_host or MuseBLEConstants.DEFAULT_NOISE_HOST,
            preferred_vm_id=MuseVMSelector.sanitize_preferred_vm(cmd.get("preferred_vm_id")),
            sdk_token=self.session.sdk_token,
        )

        out: list[bytes] = []
        out.extend(self._encode_status("wifi_connecting"))
        out.extend(self._encode_status("wifi_connected"))
        return (out, (record, self.session.generation))

    def finish_provision(
        self,
        record: MusePairingRecord,
        ok: bool,
        detail: str,
        *,
        expected_generation: int | None = None,
    ) -> list[bytes]:
        if expected_generation is not None and self.session.generation != expected_generation:
            return []
        if not ok:
            print(f"VM verify failed: {detail}", file=sys.stderr, flush=True)
            return self._encode_status("error_auth_failed")

        try:
            saved = save_pairing_record(record, self.out_path)
        except OSError as exc:
            print(f"Failed to save pairing: {exc}", file=sys.stderr, flush=True)
            return self._encode_status("error_storage")

        self.completed = True
        self.saved_record = record
        self._log(f"PAIRED_OK saved={saved} node_id={record.node_id}")
        return self._encode_status("auth_ok")

    def _encode_json(self, obj: dict[str, Any]) -> list[bytes]:
        data = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return MuseBLEFraming.encode_chunks(data, mtu=self.mtu)

    def _encode_encrypted_json(self, obj: dict[str, Any]) -> list[bytes]:
        text = json.dumps(obj, sort_keys=True, separators=(",", ":"))
        env = self.session.encrypt_json(text)
        if env is None:
            return []
        return self._encode_json(env)

    def _encode_status(self, status: str) -> list[bytes]:
        env = self.session.encrypt_status(status)
        if env is not None:
            return self._encode_json(env)
        return [status.encode("utf-8")]
