"""Create/remove the virtual devices Discord connects to (PipeWire / PulseAudio).

  real mic ──► GSFX engine ──► [gsfx_sink] ──monitor──► [gsfx_mic] ──► Discord
                     ▲
              sound effects
"""

from __future__ import annotations

import shutil
import subprocess

SINK = "gsfx_sink"
SOURCE = "gsfx_mic"
SINK_DESC = "GSFX Sink"
SOURCE_DESC = "GSFX Virtual Mic"


class VirtualError(RuntimeError):
    pass


def _pactl(*args: str) -> str:
    if not shutil.which("pactl"):
        raise VirtualError("pactl not found (install libpulse / pipewire-pulse)")
    r = subprocess.run(["pactl", *args], capture_output=True, text=True)
    if r.returncode != 0:
        raise VirtualError(f"pactl {' '.join(args)}: {r.stderr.strip() or r.stdout.strip()}")
    return r.stdout


def _names(kind: str) -> set[str]:
    out = _pactl("list", "short", kind)
    return {line.split("\t")[1] for line in out.splitlines() if "\t" in line}


def status() -> tuple[bool, bool]:
    """(sink exists, virtual mic exists)"""
    return SINK in _names("sinks"), SOURCE in _names("sources")


def is_ready() -> bool:
    try:
        return all(status())
    except VirtualError:
        return False


def _defaults() -> tuple[str, str]:
    return _pactl("get-default-sink").strip(), _pactl("get-default-source").strip()


def setup() -> list[str]:
    """Create the virtual sink + mic if missing. Returns a list of messages."""
    msgs = []
    sink_ok, src_ok = status()
    if sink_ok and src_ok:
        return ["virtual devices already exist"]
    try:
        old_sink, old_src = _defaults()
    except VirtualError:
        old_sink = old_src = ""
    if not sink_ok:
        _pactl(
            "load-module", "module-null-sink",
            f"sink_name={SINK}",
            f"sink_properties='device.description=\"{SINK_DESC}\"'",
            "rate=48000", "channels=2",
        )
        msgs.append(f"created sink '{SINK_DESC}'")
    if not src_ok:
        _pactl(
            "load-module", "module-remap-source",
            f"master={SINK}.monitor",
            f"source_name={SOURCE}",
            f"source_properties='device.description=\"{SOURCE_DESC}\"'",
        )
        msgs.append(f"created virtual mic '{SOURCE_DESC}'")
    # never let our devices hijack the system defaults
    try:
        new_sink, new_src = _defaults()
        if old_sink and new_sink != old_sink:
            _pactl("set-default-sink", old_sink)
        if old_src and new_src != old_src:
            _pactl("set-default-source", old_src)
    except VirtualError:
        pass
    return msgs


def teardown() -> list[str]:
    out = _pactl("list", "short", "modules")
    mods = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) >= 3 and (f"source_name={SOURCE}" in parts[2] or f"sink_name={SINK}" in parts[2]):
            mods.append((parts[1], parts[0]))
    # unload the remap source before the sink it depends on
    mods.sort(key=lambda m: m[0] != "module-remap-source")
    for _name, idx in mods:
        _pactl("unload-module", idx)
    return [f"removed {len(mods)} virtual device module(s)"] if mods else ["no virtual devices to remove"]
