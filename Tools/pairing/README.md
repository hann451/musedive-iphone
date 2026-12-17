# Tools/pairing

Cross-platform Python BLE pairing helper for MuseDive for iPhone (Windows / Linux / macOS).
Implements Muse Community Pairing v5 (`Sources/Core/MusePairing.swift`) using only the Python standard library for cryptography (pure-Python AES-GCM, P-256 ECDH, and stdlib HKDF-SHA256) and `bless` for the BLE GATT peripheral.

## Usage

```bash
# Install the optional BLE peripheral library on the host machine you pair from:
pip install bless

# Run from Tools/ (or set PYTHONPATH=Tools from the repository root).
# By default, muse-pairing.json is written outside the repository into a user-private directory:
#   Windows: %LOCALAPPDATA%\MuseDive\muse-pairing.json
#   Linux/macOS: ${XDG_CONFIG_HOME:-~/.config}/musedive/muse-pairing.json
cd Tools
python -m pairing --token-file /path/to/sdk-token.txt
```

## Tests (no external dependencies required)

```bash
python3 -m unittest discover -s Tools/pairing/tests -v
```
