"""Command-line interface for the Muse BLE pairing helper."""

from __future__ import annotations

import argparse
import sys
from typing import Sequence

from .ble_server import run_ble_pairing
from .protocol import MuseBLEConstants, default_pairing_out_path, load_sdk_token


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m pairing",
        description="One-time cross-platform BLE pairing helper for MuseDive for iPhone.",
    )
    parser.add_argument(
        "--token-file",
        required=True,
        help="Path to a text file containing your Muse SDK token (mgst_...).",
    )
    parser.add_argument(
        "--out",
        default=None,
        help=(
            "Output path for the generated pairing JSON "
            "(default: user-private directory outside the repository)."
        ),
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=600.0,
        help="Seconds to wait for BLE pairing before timing out (default: 600).",
    )
    parser.add_argument(
        "--name",
        default=MuseBLEConstants.LOCAL_NAME,
        help=f"BLE local name to advertise (default: {MuseBLEConstants.LOCAL_NAME}).",
    )
    parser.add_argument(
        "--mtu",
        type=int,
        default=185,
        help="Fallback/maximum ATT MTU for BLE chunk framing when negotiated MTU is unavailable (default: 185; use 23 if notifications truncate).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.timeout <= 0:
        print("Error: --timeout must be positive", file=sys.stderr)
        return 2
    if args.mtu < 23:
        print("Error: --mtu must be at least 23", file=sys.stderr)
        return 2
    try:
        sdk_token = load_sdk_token(args.token_file)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    out_path = args.out if args.out is not None else default_pairing_out_path()
    return run_ble_pairing(
        sdk_token=sdk_token,
        out_path=out_path,
        timeout_seconds=args.timeout,
        local_name=args.name,
        mtu=args.mtu,
    )
