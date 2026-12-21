"""The collection of sound effects: importing, decoding, renaming, trimming..."""

from __future__ import annotations

import re
import shutil
import subprocess
import threading
import wave
from pathlib import Path

import numpy as np

from gsfx.config import SOUNDS_DIR, Config

RATE = 48000
CHANNELS = 2
AUDIO_EXTS = {
    ".wav", ".mp3", ".ogg", ".oga", ".flac", ".m4a", ".aac", ".opus", ".webm",
    ".wma", ".aif", ".aiff", ".mp4", ".mkv", ".mov",
}
# keys usable in pad mode (uppercase + space are reserved for controls)
PAD_KEYS = "1234567890qwertyuiopasdfghjklzxcvbnm"
RESERVED_NAMES = {"mic", "sfx", "monitor", "all"}
MAX_SECONDS = 600  # longer files are cut off, so a stray movie doesn't eat gigabytes of RAM


class LibraryError(Exception):
    pass


def decode(path: Path) -> np.ndarray:
    """Decode any audio file ffmpeg understands to float32 (frames, 2) at 48 kHz."""
    if not shutil.which("ffmpeg"):
        raise LibraryError("ffmpeg is required to decode audio files")
    r = subprocess.run(
        ["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-t", str(MAX_SECONDS),
         "-f", "f32le", "-ac", str(CHANNELS), "-ar", str(RATE), "-"],
        capture_output=True,
    )
    if r.returncode != 0:
        raise LibraryError(f"could not decode {path.name}: {r.stderr.decode(errors='replace').strip()}")
    data = np.frombuffer(r.stdout, dtype=np.float32)
    if data.size == 0:
        raise LibraryError(f"{path.name} contains no audio")
    return data.reshape(-1, CHANNELS).copy()


def write_wav(path: Path, data: np.ndarray) -> None:
    pcm = (np.clip(data, -1.0, 1.0) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(CHANNELS)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(pcm.tobytes())


def clean_name(raw: str) -> str:
    name = re.sub(r"[^\w\-]+", "-", raw.strip().lower()).strip("-")
    return name or "sound"


class Library:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._cache: dict[str, np.ndarray] = {}
        self._lock = threading.RLock()
        SOUNDS_DIR.mkdir(parents=True, exist_ok=True)

    # ---- lookup -------------------------------------------------------
    def names(self) -> list[str]:
        return list(self.cfg.sounds.keys())

    def meta(self, name: str) -> dict:
        return self.cfg.sounds[name]

    def path(self, name: str) -> Path:
        p = Path(self.meta(name)["file"])
        return p if p.is_absolute() else SOUNDS_DIR / p

    def resolve(self, token: str) -> str:
        """Find a sound by number (1-based), name, or unique prefix."""
        names = self.names()
        if not names:
            raise LibraryError("no sounds yet - add one with: add <file>")
        if token.isdigit():
            i = int(token)
            if 1 <= i <= len(names):
                return names[i - 1]
            raise LibraryError(f"no sound #{i} (have {len(names)})")
        t = token.lower()
        if t in self.cfg.sounds:
            return t
        cleaned = clean_name(token)
        if cleaned in self.cfg.sounds:
            return cleaned
        matches = [n for n in names if n.startswith(t)] or [n for n in names if t in n]
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise LibraryError(f"'{token}' is ambiguous: {', '.join(matches[:8])}")
        raise LibraryError(f"no sound called '{token}'")

    def by_key(self, key: str) -> str | None:
        for n, m in self.cfg.sounds.items():
            if m.get("key") == key:
                return n
        return None

    # ---- audio --------------------------------------------------------
    def audio(self, name: str) -> np.ndarray:
        with self._lock:
            if name not in self._cache:
                self._cache[name] = decode(self.path(name))
            return self._cache[name]

    def duration(self, name: str) -> float | None:
        with self._lock:
            a = self._cache.get(name)
        if a is not None:
            return len(a) / RATE
        return self.cfg.sounds.get(name, {}).get("duration")

    def preload(self) -> list[str]:
        errors = []
        for n in self.names():
            try:
                self.audio(n)
            except (LibraryError, OSError) as e:
                errors.append(f"{n}: {e}")
        return errors

    # ---- editing ------------------------------------------------------
    def _unique_name(self, base: str) -> str:
        base = clean_name(base)
        if base in RESERVED_NAMES or base.isdigit():
            base = f"{base}-sound"
        name, i = base, 2
        while name in self.cfg.sounds:
            name, i = f"{base}-{i}", i + 1
        return name

    def _free_key(self) -> str | None:
        used = {m.get("key") for m in self.cfg.sounds.values()}
        return next((k for k in PAD_KEYS if k not in used), None)

    def _register(self, name: str, filename: str, data: np.ndarray) -> str:
        with self._lock:
            self._cache[name] = data
        self.cfg.sounds[name] = {"file": filename, "volume": 100, "key": self._free_key(), "loop": False,
                                 "duration": round(len(data) / RATE, 3)}
        self.cfg.save()
        return name

    def add(self, src: Path, name: str | None = None) -> str:
        src = src.expanduser()
        if not src.is_file():
            raise LibraryError(f"file not found: {src}")
        data = decode(src)  # validate before copying
        name = self._unique_name(name or src.stem)
        dest = SOUNDS_DIR / f"{name}{src.suffix.lower()}"
        n = 2
        while dest.exists():
            dest = SOUNDS_DIR / f"{name}-{n}{src.suffix.lower()}"
            n += 1
        shutil.copy2(src, dest)
        return self._register(name, dest.name, data)

    def add_dir(self, folder: Path) -> tuple[list[str], list[str]]:
        added, errors = [], []
        for f in sorted(folder.expanduser().iterdir()):
            if f.is_file() and f.suffix.lower() in AUDIO_EXTS:
                try:
                    added.append(self.add(f))
                except LibraryError as e:
                    errors.append(str(e))
        return added, errors

    def add_recording(self, name: str, data: np.ndarray) -> str:
        name = self._unique_name(name)
        dest = SOUNDS_DIR / f"{name}.wav"
        write_wav(dest, data)
        return self._register(name, dest.name, data)

    def remove(self, name: str, delete_file: bool = True) -> None:
        p = self.path(name)
        del self.cfg.sounds[name]
        self.cfg.save()
        with self._lock:
            self._cache.pop(name, None)
        if delete_file and p.parent == SOUNDS_DIR and p.exists():
            p.unlink()

    def rename(self, old: str, new: str) -> str:
        new_clean = clean_name(new)
        if new_clean in self.cfg.sounds:
            raise LibraryError(f"'{new_clean}' already exists")
        if new_clean in RESERVED_NAMES or new_clean.isdigit():
            raise LibraryError(f"'{new_clean}' is a reserved name")
        # rebuild dict to keep ordering
        self.cfg.data["sounds"] = {
            (new_clean if k == old else k): v for k, v in self.cfg.sounds.items()
        }
        self.cfg.save()
        with self._lock:
            if old in self._cache:
                self._cache[new_clean] = self._cache.pop(old)
        return new_clean

    def move(self, name: str, position: int) -> None:
        items = list(self.cfg.sounds.items())
        idx = next(i for i, (k, _) in enumerate(items) if k == name)
        item = items.pop(idx)
        position = max(1, min(position, len(items) + 1))
        items.insert(position - 1, item)
        self.cfg.data["sounds"] = dict(items)
        self.cfg.save()

    def trim(self, name: str, start: float, end: float | None) -> float:
        data = self.audio(name)
        a = int(max(0.0, start) * RATE)
        b = len(data) if end is None else int(end * RATE)
        if b <= a or a >= len(data):
            raise LibraryError("trim range is empty")
        cut = data[a:b]
        old = self.path(name)
        dest = SOUNDS_DIR / f"{name}.wav"
        if dest == old:
            dest = SOUNDS_DIR / f"{name}-trimmed.wav"
        write_wav(dest, cut)
        self.cfg.sounds[name]["file"] = dest.name
        self.cfg.sounds[name]["duration"] = round(len(cut) / RATE, 3)
        self.cfg.save()
        with self._lock:
            self._cache[name] = cut
        if old.parent == SOUNDS_DIR and old.exists() and old != dest:
            old.unlink()
        return len(cut) / RATE

    def normalize(self, name: str, target_db: float = -16.0) -> int:
        """Set the sound's volume so its loudness matches target (RMS dBFS), without clipping."""
        data = self.audio(name)
        rms = float(np.sqrt(np.mean(np.square(data, dtype=np.float64))))
        peak = float(np.max(np.abs(data)))
        if rms <= 1e-6:
            raise LibraryError(f"{name} is silent")
        gain = 10 ** (target_db / 20) / rms
        gain = min(gain, 0.98 / peak if peak > 0 else gain)
        vol = int(round(max(1, min(gain * 100, 400))))
        self.cfg.sounds[name]["volume"] = vol
        self.cfg.save()
        return vol
