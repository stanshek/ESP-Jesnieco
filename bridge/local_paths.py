"""Local-only maintenance data. Keep secrets, logs and device state off iCloud."""
from pathlib import Path

PRIVATE = Path.home() / 'Library/Application Support/Jesnieco Voice/checks'
WORKSPACE = Path.home() / 'Library/Caches/ESP-Jesnieco-Build/esp-mosaico-vibe'
