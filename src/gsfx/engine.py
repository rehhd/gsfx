"""Real-time audio: read the mic, mix in sound effects, write to the virtual sink."""

from __future__ import annotations

import queue
import threading
import time
import warnings
from contextlib import ExitStack
from dataclasses import dataclass, field

import numpy as np
import soundcard as sc

from gsfx import virtual
from gsfx.config import Config
from gsfx.library import CHANNELS, RATE, Library

BLOCK = 480  # 10 ms at 48 kHz
GATE_HOLD_BLOCKS = 25  # keep the gate open 250 ms after speech stops

# soundcard warns on every tiny discontinuity; that's noise for a soundboard
warnings.filterwarnings("ignore", module="soundcard")


@dataclass
class Voice:
    name: str
    data: np.ndarray
    gain: float
    loop: bool
    pos: int = 0
    done: bool = False

    def read(self, n: int) -> np.ndarray:
        out = np.zeros((n, CHANNELS), dtype=np.float32)
        total = len(self.data)
        filled = 0
        while filled < n and total:
            take = min(n - filled, total - self.pos)
            out[filled:filled + take] = self.data[self.pos:self.pos + take]
            self.pos += take
            filled += take
            if self.pos >= total:
                if self.loop:
                    self.pos = 0
                else:
                    self.done = True
                    break
        if not total:
            self.done = True
        return out * self.gain

    @property
    def remaining(self) -> float:
        return (len(self.data) - self.pos) / RATE


@dataclass
class Recording:
    frames_left: int
    chunks: list = field(default_factory=list)
    done: threading.Event = field(default_factory=threading.Event)


def list_inputs() -> list:
    return [m for m in sc.all_microphones(include_loopback=False) if m.id != virtual.SOURCE]


def list_outputs() -> list:
    return list(sc.all_speakers())


def find_device(devices: list, ident: str | None):
    if ident is None:
        return None
    for d in devices:
        if d.id == ident:
            return d
    return None


def _named(stream, name: str):
    """Give a pulse stream a readable name (shows up in pavucontrol)."""
    stream._name = name
    return stream


def level_db(x: float) -> float:
    return 20 * np.log10(max(x, 1e-6))


class Engine:
    def __init__(self, cfg: Config, lib: Library):
        self.cfg = cfg
        self.lib = lib
        self.lock = threading.RLock()
        self.voices: list[Voice] = []
        self.running = False
        self._restart = threading.Event()
        self._mon_restart = threading.Event()
        self._mon_queue: queue.Queue = queue.Queue(maxsize=8)
        self.recording: Recording | None = None
        self.mic_level = 0.0
        self.out_level = 0.0
        self.sfx_level = 0.0
        self.error: str | None = None
        self.mon_error: str | None = None
        self.active_input: str | None = None
        self.active_output: str | None = None
        self.active_monitor: str | None = None
        self._mic_gain = 1.0
        self._gate_hold = 0
        self._threads: list[threading.Thread] = []

    # ---- lifecycle ----------------------------------------------------
    def start(self) -> None:
        if self.running:
            return
        self.running = True
        for target in (self._run, self._run_monitor):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self) -> None:
        self.running = False
        self._restart.set()
        self._mon_restart.set()
        for t in self._threads:
            t.join(timeout=2)
        self._threads.clear()

    def restart(self) -> None:
        """Reopen devices (after the user changes input/output)."""
        self._restart.set()
        self._mon_restart.set()

    # ---- control ------------------------------------------------------
    def play(self, name: str) -> str:
        meta = self.lib.meta(name)
        data = self.lib.audio(name)
        with self.lock:
            existing = [v for v in self.voices if v.name == name]
            if existing and meta.get("loop"):
                self.voices = [v for v in self.voices if v.name != name]
                return f"stopped {name} (loop)"
            if not self.cfg["overlap"]:
                self.voices.clear()
            else:
                self.voices = [v for v in self.voices if v.name != name]  # retrigger
            self.voices.append(Voice(name, data, meta.get("volume", 100) / 100, bool(meta.get("loop"))))
        return f"▶ {name}" + (" (looping)" if meta.get("loop") else "")

    def stop_sound(self, name: str | None = None) -> int:
        with self.lock:
            before = len(self.voices)
            self.voices = [] if name is None else [v for v in self.voices if v.name != name]
            return before - len(self.voices)

    def playing(self) -> list[Voice]:
        with self.lock:
            return list(self.voices)

    def update_voice(self, name: str) -> None:
        """Apply volume/loop changes to a sound that is currently playing."""
        meta = self.lib.meta(name)
        with self.lock:
            for v in self.voices:
                if v.name == name:
                    v.gain = meta.get("volume", 100) / 100
                    v.loop = bool(meta.get("loop"))

    def rename_voice(self, old: str, new: str) -> None:
        with self.lock:
            for v in self.voices:
                if v.name == old:
                    v.name = new

    def record(self, seconds: float) -> np.ndarray:
        if not self.active_input:
            raise RuntimeError("no input device is open")
        rec = Recording(frames_left=int(seconds * RATE))
        self.recording = rec
        if not rec.done.wait(timeout=seconds + 5):
            self.recording = None
            raise RuntimeError("recording timed out (is the mic working?)")
        return np.concatenate(rec.chunks)[: int(seconds * RATE)]

    # ---- audio thread -------------------------------------------------
    def _pick_output(self):
        outs = list_outputs()
        dev = find_device(outs, self.cfg["output"])
        if dev is None:
            dev = find_device(outs, virtual.SINK)
        if dev is None:
            dev = sc.default_speaker()
            self.error = "virtual sink missing - run 'setup'; playing to default speakers"
        return dev

    def _pick_input(self):
        if self.cfg["input"] is None:
            try:
                d = sc.default_microphone()
                return None if d.id == virtual.SOURCE else d
            except Exception:
                return None
        d = find_device(list_inputs(), self.cfg["input"])
        if d is None:
            self.error = "selected input device not found - running without mic"
        return d

    def _run(self) -> None:
        while self.running:
            self._restart.clear()
            self.error = None
            try:
                self._session()
            except Exception as e:  # device vanished, pulse restarted, ...
                self.error = f"audio error: {e}"
                self.active_input = self.active_output = None
                time.sleep(1.0)

    def _session(self) -> None:
        spk = self._pick_output()
        mic = self._pick_input()
        with ExitStack() as stack:
            rec = None
            if mic is not None:
                rec = stack.enter_context(_named(
                    mic.recorder(samplerate=RATE, channels=CHANNELS, blocksize=BLOCK), "mic capture"))
            ply = stack.enter_context(_named(
                spk.player(samplerate=RATE, channels=CHANNELS, blocksize=BLOCK), "mic + sounds (to Discord)"))
            self.active_input = mic.id if mic else None
            self.active_output = spk.id
            silence = np.zeros((BLOCK, CHANNELS), dtype=np.float32)
            while self.running and not self._restart.is_set():
                raw = rec.record(numframes=BLOCK).astype(np.float32, copy=False) if rec else silence
                if raw.shape[1] != CHANNELS:  # defensive: mono mic
                    raw = np.repeat(raw[:, :1], CHANNELS, axis=1)
                ply.play(self._process(raw))
        self.active_input = self.active_output = None

    def _process(self, raw: np.ndarray) -> np.ndarray:
        cfg = self.cfg.data
        n = len(raw)

        # optional clip recording from the raw mic
        rec = self.recording
        if rec is not None:
            rec.chunks.append(raw.copy())
            rec.frames_left -= n
            if rec.frames_left <= 0:
                self.recording = None
                rec.done.set()

        # sound effects
        sfx = np.zeros((n, CHANNELS), dtype=np.float32)
        with self.lock:
            for v in self.voices:
                sfx += v.read(n)
            self.voices = [v for v in self.voices if not v.done]
            any_playing = bool(self.voices)
        sfx *= cfg["sfx_volume"] / 100

        # mic gain: volume, mute, noise gate, ducking (ramped to avoid clicks)
        target = 0.0 if cfg["mic_muted"] else cfg["mic_volume"] / 100
        if cfg["gate"] is not None and target > 0:
            if level_db(float(np.sqrt(np.mean(raw * raw)))) >= cfg["gate"]:
                self._gate_hold = GATE_HOLD_BLOCKS
            elif self._gate_hold > 0:
                self._gate_hold -= 1
            if self._gate_hold <= 0:
                target = 0.0
        if cfg["duck"] and any_playing:
            target *= cfg["duck_level"] / 100
        ramp = np.linspace(self._mic_gain, target, n, dtype=np.float32)[:, None]
        self._mic_gain = target
        mic = raw * ramp

        out = np.clip(mic + sfx, -1.0, 1.0)

        # meters with a little decay so they're readable
        self.mic_level = max(float(np.max(np.abs(mic))), self.mic_level * 0.85)
        self.sfx_level = max(float(np.max(np.abs(sfx))), self.sfx_level * 0.85)
        self.out_level = max(float(np.max(np.abs(out))), self.out_level * 0.85)

        # what *you* hear
        if cfg["monitor_enabled"]:
            mon = sfx + mic if cfg["sidetone"] else sfx
            if cfg["sidetone"] or any_playing:
                self._push_monitor(np.clip(mon * (cfg["monitor_volume"] / 100), -1.0, 1.0))
        return out

    def _push_monitor(self, block: np.ndarray) -> None:
        try:
            self._mon_queue.put_nowait(block)
        except queue.Full:
            try:
                self._mon_queue.get_nowait()
                self._mon_queue.put_nowait(block)
            except (queue.Empty, queue.Full):
                pass

    # ---- monitor thread (you hearing the sounds) ----------------------
    def _run_monitor(self) -> None:
        while self.running:
            self._mon_restart.clear()
            self.mon_error = None
            try:
                if not self.cfg["monitor_enabled"]:
                    self._mon_restart.wait(1.0)
                    continue
                ident = self.cfg["monitor"]
                dev = find_device(list_outputs(), ident) if ident else sc.default_speaker()
                if dev is None:
                    self.mon_error = "monitor device not found"
                    self._mon_restart.wait(2.0)
                    continue
                if dev.id == self.active_output or dev.id == virtual.SINK:
                    self.mon_error = "monitor device is the same as the output; monitor disabled"
                    self._mon_restart.wait(2.0)
                    continue
                with _named(dev.player(samplerate=RATE, channels=CHANNELS, blocksize=BLOCK),
                            "sound monitor (you)") as ply:
                    self.active_monitor = dev.id
                    while (self.running and not self._mon_restart.is_set()
                           and self.cfg["monitor_enabled"]):
                        try:
                            block = self._mon_queue.get(timeout=0.2)
                        except queue.Empty:
                            continue
                        ply.play(block)
            except Exception as e:
                self.mon_error = f"monitor error: {e}"
                time.sleep(1.0)
            finally:
                self.active_monitor = None
