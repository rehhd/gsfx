"""Paths and persistent settings."""

from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "gsfx"
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "gsfx"
SOUNDS_DIR = DATA_DIR / "sounds"
CONFIG_FILE = CONFIG_DIR / "config.json"
_RUNTIME = os.environ.get("XDG_RUNTIME_DIR")
SOCKET_PATH = Path(_RUNTIME) / "gsfx.sock" if _RUNTIME else Path(f"/tmp/gsfx-{os.getuid()}.sock")  # noqa: S108

DEFAULTS: dict = {
    "input": None,             # pulse source id of the real microphone (None = system default)
    "output": None,            # pulse sink id the mix goes to (None = virtual sink)
    "monitor": None,           # pulse sink id where you hear the sound effects (None = system default)
    "monitor_enabled": True,   # hear sound effects yourself
    "sidetone": False,         # hear your own mic in the monitor
    "mic_volume": 100,
    "sfx_volume": 100,
    "monitor_volume": 60,
    "mic_muted": False,
    "overlap": True,           # several sounds can play at once
    "duck": False,             # lower the mic while a sound plays
    "duck_level": 30,          # mic volume (%) while ducking
    "gate": None,              # noise gate threshold in dBFS, None = off
    "auto_setup": True,        # create the virtual mic on start
    "keep_virtual_on_exit": True,
    "sounds": {},              # name -> {"file", "volume", "key", "loop"}
}


class Config:
    def __init__(self, path: Path = CONFIG_FILE):
        self.path = path
        self._lock = threading.RLock()
        self.data = copy.deepcopy(DEFAULTS)
        if path.exists():
            try:
                loaded = json.loads(path.read_text())
                self.data.update(loaded)
            except (json.JSONDecodeError, OSError) as e:
                print(f"warning: could not read {path}: {e}; using defaults")

    def __getitem__(self, key):
        return self.data[key]

    def __setitem__(self, key, value):
        with self._lock:
            self.data[key] = value
            self.save()

    @property
    def sounds(self) -> dict:
        return self.data["sounds"]

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.data, indent=2))
            tmp.replace(self.path)
