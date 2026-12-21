"""Pad mode: single keypresses fire sounds, with live level meters."""

from __future__ import annotations

import os
import select
import shutil
import sys
import termios
import time
import tty

from gsfx.engine import level_db

B, DIM, G, Y, R, C, X = "\x1b[1m", "\x1b[2m", "\x1b[32m", "\x1b[33m", "\x1b[31m", "\x1b[36m", "\x1b[0m"


def meter(level: float, width: int = 16) -> str:
    db = level_db(level)
    frac = max(0.0, min(1.0, (db + 60) / 60))
    n = int(round(frac * width))
    color = R if db > -3 else Y if db > -12 else G
    return f"{color}{'█' * n}{DIM}{'·' * (width - n)}{X}"


def _grid(cmds) -> list[str]:
    lib = cmds.lib
    cols = max(1, shutil.get_terminal_size((80, 24)).columns // 26)
    cells = []
    for name in lib.names():
        key = lib.meta(name).get("key")
        if key:
            loop = "↻" if lib.meta(name).get("loop") else " "
            cells.append(f"{Y}{B}[{key}]{X} {name[:19]:<19}{C}{loop}{X}")
    rows = [" ".join(cells[i:i + cols]) for i in range(0, len(cells), cols)]
    return rows or [f"{DIM}no sounds have keys - use: bind <sound> <key>{X}"]


def run_pad(cmds) -> None:
    engine, cfg = cmds.engine, cmds.cfg
    if not sys.stdin.isatty():
        print("pad mode needs an interactive terminal")
        return
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    msg = ""

    def draw_all():
        sys.stdout.write("\x1b[2J\x1b[H")
        sys.stdout.write(f"{B}PAD MODE{X}  {DIM}keys fire sounds · space stop all · M mute mic · "
                         f"R random · +/- sfx volume · Esc/Q exit{X}\n\n")
        for row in _grid(cmds):
            sys.stdout.write(row + "\n")
        sys.stdout.write("\n\n")

    try:
        tty.setcbreak(fd)
        sys.stdout.write("\x1b[?25l")  # hide cursor
        draw_all()
        last_cols = shutil.get_terminal_size().columns
        while True:
            r, _, _ = select.select([fd], [], [], 0.05)
            if r:
                data = os.read(fd, 64).decode(errors="ignore")
                if data.startswith("\x1b"):
                    break  # Esc (or an arrow key) exits
                for ch in data:
                    if ch in ("Q", "\x04"):
                        return
                    if ch == " ":
                        n = engine.stop_sound()
                        msg = f"stopped {n} sound(s)"
                    elif ch == "M":
                        cfg["mic_muted"] = not cfg["mic_muted"]
                        msg = "mic muted" if cfg["mic_muted"] else "mic live"
                    elif ch == "R":
                        msg = cmds.run("random")
                    elif ch in "+=":
                        cfg["sfx_volume"] = min(200, cfg["sfx_volume"] + 10)
                        msg = f"sfx volume {cfg['sfx_volume']}%"
                    elif ch in "-_":
                        cfg["sfx_volume"] = max(0, cfg["sfx_volume"] - 10)
                        msg = f"sfx volume {cfg['sfx_volume']}%"
                    else:
                        name = cmds.lib.by_key(ch)
                        if name:
                            try:
                                msg = engine.play(name)
                            except Exception as e:  # decode errors etc.
                                msg = f"error: {e}"
            cols = shutil.get_terminal_size().columns
            if cols != last_cols:
                last_cols = cols
                draw_all()
            playing = engine.playing()
            now = ", ".join(f"{v.name} {v.remaining:.1f}s" if not v.loop else f"{v.name} ↻" for v in playing)
            mute = f" {R}{B}MUTED{X}" if cfg["mic_muted"] else ""
            line1 = f"mic {meter(engine.mic_level)}{mute}   sfx {meter(engine.sfx_level)}   out {meter(engine.out_level)}"
            line2 = f"{G}▶ {now}{X}" if now else f"{DIM}{msg}{X}"
            err = engine.error or ""
            sys.stdout.write(f"\x1b[2A\r\x1b[K{line1}\n\r\x1b[K{line2[:cols + 20]}"
                             f"{'  ' + Y + err + X if err else ''}\n")
            sys.stdout.flush()
            time.sleep(0.02)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        sys.stdout.write("\x1b[?25h\n")
        sys.stdout.flush()
