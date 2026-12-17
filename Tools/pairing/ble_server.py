"""Cross-platform BLE GATT peripheral server using `bless` (Windows/Linux/macOS).

`bless` is imported lazily so crypto and protocol unit tests run without any third-party packages.
"""

from __future__ import annotations

import asyncio
import inspect
import os
import sys
import threading
from pathlib import Path
from typing import Any, Callable

from .protocol import (
    MuseBLEConstants,
    MusePairingRecord,
    MusePairingSession,
    PairingProtocolHandler,
    generate_device_identity,
    verify_token_http,
)

BLESS_INSTALL_HELP = """\
The optional BLE peripheral dependency `bless` is not installed.

Install it in your Python environment, then re-run this command:
  pip install bless

Platform notes:
- Windows: requires Windows 10/11 with Bluetooth LE peripheral support enabled.
- Linux: requires BlueZ (>= 5.55) with D-Bus permissions (you may need to be in the `bluetooth` group
  or run with sufficient BlueZ D-Bus privileges).
- macOS: on macOS you can also use the built-in `bash Scripts/muse-pair.sh` helper.
"""


def import_bless() -> Any | None:
    """Return the `bless` module if installed, else None."""
    try:
        import bless  # type: ignore[import-not-found]
        return bless
    except ImportError:
        return None


def _valid_mtu(value: Any) -> int | None:
    if type(value) is int and value >= 23:
        return value
    return None


def _mtu_from_object(obj: Any) -> int | None:
    if obj is None:
        return None
    for attr in ("mtu", "max_pdu_size"):
        val = _valid_mtu(getattr(obj, attr, None))
        if val is not None:
            return val
    # CoreBluetooth CBCentral reports ATT notification payload length (MTU - 3).
    max_update = getattr(obj, "maximumUpdateValueLength", None)
    if type(max_update) is int and max_update >= 20:
        return max_update + 3
    session = getattr(obj, "session", None)
    if session is not None and session is not obj:
        val = _mtu_from_object(session)
        if val is not None:
            return val
    clients = getattr(obj, "subscribed_clients", None)
    if clients:
        client_mtus: list[int] = []
        try:
            for client in clients:
                val = _mtu_from_object(client)
                if val is not None:
                    client_mtus.append(val)
        except Exception:
            pass
        if client_mtus:
            return min(client_mtus)
    inner = getattr(obj, "_obj", None)
    if inner is not None and inner is not obj:
        return _mtu_from_object(inner)
    return None


def extract_negotiated_mtu(
    server: Any,
    *,
    tx_char: Any = None,
    rx_char: Any = None,
    kwargs: dict[str, Any] | None = None,
) -> int | None:
    """Inspect bless server/characteristic/callback metadata for a negotiated ATT MTU."""
    if kwargs:
        for key in ("mtu", "max_pdu_size"):
            val = _valid_mtu(kwargs.get(key))
            if val is not None:
                return val
        options = kwargs.get("options")
        if isinstance(options, dict):
            val = _valid_mtu(options.get("mtu"))
            if val is not None:
                return val
        for key in ("session", "central", "device", "client"):
            val = _mtu_from_object(kwargs.get(key))
            if val is not None:
                return val

    for obj in (tx_char, rx_char, server):
        try:
            val = _mtu_from_object(obj)
            if val is not None:
                return val
        except Exception:
            continue
    return None


async def _is_server_connected(server: Any) -> bool | None:
    """Query `server.is_connected()` if available (handles both async and sync backends)."""
    fn = getattr(server, "is_connected", None)
    if not callable(fn):
        return None
    try:
        res = fn()
        if inspect.isawaitable(res):
            res = await res
        return bool(res)
    except Exception:
        return None


async def _run_server(
    *,
    sdk_token: str,
    out_path: Path,
    timeout_seconds: float,
    local_name: str,
    mtu: int,
    verify_token: Callable[[MusePairingRecord], tuple[bool, str]] = verify_token_http,
    server_factory: Callable[[str, asyncio.AbstractEventLoop], Any] | None = None,
    gatt_props: Any = None,
    gatt_perms: Any = None,
    tx_pacing_seconds: float = 0.02,
    post_complete_delay: float = 1.5,
    poll_interval: float = 0.25,
    log: Callable[[str], None] | None = None,
) -> int:
    emit = log or (lambda msg: print(msg, flush=True))

    if server_factory is None:
        bless_mod = import_bless()
        if bless_mod is None:
            print(BLESS_INSTALL_HELP, file=sys.stderr, flush=True)
            return 3
        from bless import (  # type: ignore[import-not-found]
            BlessServer,
            GATTAttributePermissions,
            GATTCharacteristicProperties,
        )

        server_factory = lambda name, event_loop: BlessServer(name=name, loop=event_loop)
        gatt_props = GATTCharacteristicProperties
        gatt_perms = GATTAttributePermissions

    node_id, device_id, mac = generate_device_identity()
    session = MusePairingSession(
        node_id=node_id,
        device_id=device_id,
        mac=mac,
        firmware_version="0.2.0",
        sdk_token=sdk_token,
    )
    handler = PairingProtocolHandler(
        session=session,
        out_path=out_path,
        mtu=mtu,
        verify_token=verify_token,
        log=emit,
    )

    loop = asyncio.get_running_loop()
    done_event = asyncio.Event()
    last_tx = bytearray()
    last_tx_lock = threading.Lock()
    tx_lock = asyncio.Lock()
    rx_queue: asyncio.Queue[tuple[bytes, int | None]] = asyncio.Queue()
    background_tasks: set[asyncio.Task[Any]] = set()
    mtu_logged = False
    last_negotiated_mtu: int | None = None
    saw_connected = False

    server = server_factory(local_name, loop)

    def _on_task_done(task: asyncio.Task[Any]) -> None:
        background_tasks.discard(task)
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                print(
                    f"BLE background task error: {type(exc).__name__}: {exc}",
                    file=sys.stderr,
                    flush=True,
                )

    def _spawn_task(coro: Any) -> asyncio.Task[Any]:
        task = loop.create_task(coro)
        background_tasks.add(task)
        task.add_done_callback(_on_task_done)
        return task

    def _apply_negotiated_mtu(hinted_mtu: int | None) -> None:
        nonlocal mtu_logged, last_negotiated_mtu
        tx_char = server.get_characteristic(MuseBLEConstants.TX_UUID)
        rx_char = server.get_characteristic(MuseBLEConstants.RX_UUID)
        neg = hinted_mtu if hinted_mtu is not None else extract_negotiated_mtu(
            server, tx_char=tx_char, rx_char=rx_char
        )
        if neg is not None:
            effective = max(23, min(neg, mtu))
            handler.mtu = effective
            if last_negotiated_mtu != neg:
                last_negotiated_mtu = neg
                mtu_logged = True
                emit(f"BLE negotiated MTU={neg} (using MTU={effective})")
        elif not mtu_logged:
            mtu_logged = True
            handler.mtu = mtu
            emit(f"BLE negotiated MTU unavailable from backend; using fallback MTU={mtu}")

    def _handle_disconnect() -> None:
        nonlocal mtu_logged, last_negotiated_mtu, saw_connected
        saw_connected = False
        if not handler.completed:
            while not rx_queue.empty():
                try:
                    rx_queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
            handler.reset_connection()
            mtu_logged = False
            last_negotiated_mtu = None
            emit("BLE central disconnected before completion; pairing session reset.")

    async def _send_packets(packets: list[bytes], *, complete_after: bool = False) -> None:
        async with tx_lock:
            tx_char = server.get_characteristic(MuseBLEConstants.TX_UUID)
            for pkt in packets:
                with last_tx_lock:
                    last_tx[:] = pkt
                if tx_char is not None:
                    tx_char.value = bytearray(pkt)
                server.update_value(MuseBLEConstants.SERVICE_UUID, MuseBLEConstants.TX_UUID)
                # Brief pacing helps avoid dropped notifications across Windows/Linux BLE stacks.
                if tx_pacing_seconds > 0:
                    await asyncio.sleep(tx_pacing_seconds)
        if complete_after and handler.completed:
            if post_complete_delay > 0:
                await asyncio.sleep(post_complete_delay)
            done_event.set()

    async def _verify_and_finish(record: MusePairingRecord, generation: int) -> None:
        ok, detail = await loop.run_in_executor(None, handler.verify_token, record)
        final_packets = handler.finish_provision(
            record, ok, detail, expected_generation=generation
        )
        if final_packets:
            await _send_packets(final_packets, complete_after=handler.completed)

    async def _rx_worker() -> None:
        while True:
            raw, hinted_mtu = await rx_queue.get()
            _apply_negotiated_mtu(hinted_mtu)
            immediate_packets, pending = handler.handle_ble_write_staged(raw)
            if immediate_packets:
                await _send_packets(immediate_packets)
            if pending is not None:
                record, generation = pending
                _spawn_task(_verify_and_finish(record, generation))

    async def _connection_watcher() -> None:
        nonlocal saw_connected
        while True:
            connected = await _is_server_connected(server)
            if connected is None:
                return
            if connected:
                saw_connected = True
            elif saw_connected:
                _handle_disconnect()
            await asyncio.sleep(poll_interval)

    def read_request(characteristic: Any, **kwargs: Any) -> bytearray:
        # May run on a platform worker thread (e.g. WinRT on Windows).
        with last_tx_lock:
            return bytearray(last_tx)

    def write_request(characteristic: Any, value: Any, **kwargs: Any) -> None:
        # May run on a platform worker thread (e.g. WinRT on Windows).
        # Never touch handler state or perform blocking I/O here.
        raw = bytes(value)
        try:
            hinted_mtu = extract_negotiated_mtu(server, rx_char=characteristic, kwargs=kwargs)
        except Exception:
            hinted_mtu = None
        if not loop.is_closed():
            try:
                loop.call_soon_threadsafe(rx_queue.put_nowait, (raw, hinted_mtu))
            except RuntimeError:
                pass

    def disconnect_callback(*_args: Any, **_kwargs: Any) -> None:
        if not loop.is_closed():
            try:
                loop.call_soon_threadsafe(_handle_disconnect)
            except RuntimeError:
                pass

    server.read_request_func = read_request
    server.write_request_func = write_request
    for hook_name in ("on_unsubscribe", "unsubscribe_func", "disconnect_func"):
        if hasattr(server, hook_name):
            try:
                setattr(server, hook_name, disconnect_callback)
            except Exception:
                pass

    await server.add_new_service(MuseBLEConstants.SERVICE_UUID)
    await server.add_new_characteristic(
        MuseBLEConstants.SERVICE_UUID,
        MuseBLEConstants.RX_UUID,
        gatt_props.write | gatt_props.write_without_response,
        None,
        gatt_perms.writeable,
    )
    await server.add_new_characteristic(
        MuseBLEConstants.SERVICE_UUID,
        MuseBLEConstants.TX_UUID,
        gatt_props.read | gatt_props.notify,
        bytearray(),
        gatt_perms.readable,
    )

    await server.start()
    _spawn_task(_rx_worker())
    _spawn_task(_connection_watcher())

    emit(f"READY name={local_name} node_id={node_id}")
    emit(
        f"In the Muse app: Settings > Devices > Developer mode > Allow community devices -> Add Device -> select {local_name}"
    )
    if os.name == "nt":
        emit(
            "Note (Windows): POSIX 0600 permissions do not apply; keep the file inside your user profile and delete it after importing into MuseDive on iPhone."
        )

    try:
        await asyncio.wait_for(done_event.wait(), timeout=timeout_seconds)
        return 0
    except asyncio.TimeoutError:
        print(f"Pairing timed out after {int(timeout_seconds)}s", file=sys.stderr, flush=True)
        return 1
    finally:
        for task in list(background_tasks):
            task.cancel()
        if background_tasks:
            await asyncio.gather(*list(background_tasks), return_exceptions=True)
        try:
            await server.stop()
        except Exception:
            pass


def run_ble_pairing(
    *,
    sdk_token: str,
    out_path: str | Path,
    timeout_seconds: float = 600.0,
    local_name: str = MuseBLEConstants.LOCAL_NAME,
    mtu: int = 185,
) -> int:
    """Run the BLE pairing peripheral until pairing completes, times out, or fails."""
    if import_bless() is None:
        print(BLESS_INSTALL_HELP, file=sys.stderr, flush=True)
        return 3
    try:
        return asyncio.run(
            _run_server(
                sdk_token=sdk_token,
                out_path=Path(out_path),
                timeout_seconds=timeout_seconds,
                local_name=local_name,
                mtu=mtu,
            )
        )
    except KeyboardInterrupt:
        print("Pairing cancelled.", file=sys.stderr, flush=True)
        return 130
