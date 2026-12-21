"""Entry point: interactive GSFX, daemon mode, or remote control."""

from __future__ import annotations

import argparse
import glob
import os
import shlex
import signal
import sys
import threading

from gsfx import __version__, ipc, virtual
from gsfx.config import DATA_DIR, Config

# kept local (not imported from commands) so "gsfx play x" starts fast without numpy
B, DIM, G, Y, R, C, X = "\x1b[1m", "\x1b[2m", "\x1b[32m", "\x1b[33m", "\x1b[31m", "\x1b[36m", "\x1b[0m"


BANNER = f"""{B}{C}♪ GSFX {__version__}{X}  {DIM}mic → [sound effects] → Discord{X}
{DIM}type {X}help{DIM} for commands, {X}pad{DIM} for keyboard pad mode, a sound's number to play it, {X}quit{DIM} to exit{X}"""


def _print(text: str) -> None:
    if text:
        print(text if sys.stdout.isatty() else ipc.ANSI.sub("", text))


def _setup_readline(lib):
    from gsfx.commands import REGISTRY

    try:
        import readline
    except ImportError:
        return None
    hist = DATA_DIR / "history"
    try:
        readline.read_history_file(hist)
    except OSError:
        pass
    readline.set_history_length(1000)

    sub_words = {
        "mute": ["on", "off"], "loop": ["on", "off"], "overlap": ["on", "off"], "duck": ["on", "off"],
        "sidetone": ["on", "off"], "gate": ["off", "-50", "-45", "-40", "-35"],
        "monitor": ["on", "off", "default"], "output": ["virtual"], "input": ["default"],
        "stop": ["all"], "normalize": ["all"],
    }

    def complete(text, state):
        buf = readline.get_line_buffer()
        words = buf.split()
        first = len(words) == 0 or (len(words) == 1 and not buf.endswith(" "))
        if first:
            options = sorted(set(REGISTRY) | set(lib.names()))
        else:
            cmd = REGISTRY.get(words[0].lower())
            cname = cmd.name if cmd else ""
            if cname == "add":
                options = [p + ("/" if os.path.isdir(p) else "") for p in glob.glob(os.path.expanduser(text) + "*")]
                if text.startswith("~"):
                    home = os.path.expanduser("~")
                    options = ["~" + o[len(home):] for o in options]
                return options[state] if state < len(options) else None
            if cname == "vol":
                options = ["mic", "sfx", "monitor", *lib.names()]
            elif cname == "help":
                options = sorted(REGISTRY)
            else:
                options = sub_words.get(cname, []) + lib.names()
        matches = [o for o in options if o.startswith(text)]
        return matches[state] + " " if state < len(matches) else None

    readline.set_completer(complete)
    readline.set_completer_delims(" \t")
    readline.parse_and_bind("tab: complete")
    return lambda: (hist.parent.mkdir(parents=True, exist_ok=True), readline.write_history_file(hist))


def _prompt(cfg: Config) -> str:
    # \x01/\x02 tell readline the escape codes take no space
    if cfg["mic_muted"]:
        return f"\x01{R}{B}\x02[muted]\x01{X}\x02 \x01{C}\x02gsfx>\x01{X}\x02 "
    return f"\x01{C}\x02gsfx>\x01{X}\x02 "


def run_app(daemon: bool, no_setup: bool) -> None:
    from gsfx.commands import Commands, Quit
    from gsfx.engine import Engine  # imports soundcard (talks to pulse)
    from gsfx.library import Library
    from gsfx.pad import run_pad

    if ipc.is_running():
        print("GSFX is already running. Control it with e.g.: gsfx play 1")
        sys.exit(1)

    cfg = Config()
    lib = Library(cfg)

    if cfg["auto_setup"] and not no_setup:
        try:
            for m in virtual.setup():
                if "already" not in m:
                    print(f"{G}✓{X} {m}")
        except virtual.VirtualError as e:
            print(f"{Y}could not create virtual mic:{X} {e}")

    errors = lib.preload()
    for e in errors:
        print(f"{Y}warning:{X} {e}")

    engine = Engine(cfg, lib)
    engine.start()
    cmds = Commands(cfg, lib, engine)
    stop = threading.Event()
    main_thread_pid = os.getpid()

    def remote(line: str) -> str:
        try:
            return cmds.run(line)
        except Quit:
            stop.set()
            if not daemon:
                os.kill(main_thread_pid, signal.SIGINT)
            return "bye"

    server = ipc.Server(remote)
    try:
        server.start()
    except OSError as e:
        print(f"{Y}remote control unavailable:{X} {e}")

    try:
        if daemon:
            print(f"GSFX running in the background (pid {os.getpid()}). "
                  f"Control it with: gsfx <command>", flush=True)
            signal.signal(signal.SIGTERM, lambda *_: stop.set())
            try:
                stop.wait()
            except KeyboardInterrupt:
                pass
        else:
            cmds.pad_runner = lambda: run_pad(cmds)
            save_history = _setup_readline(lib)
            print(BANNER)
            if virtual.is_ready():
                print(f"{DIM}In Discord pick input device:{X} {B}{virtual.SOURCE_DESC}{X}")
            if not lib.names():
                print(f"{DIM}No sounds yet — try:{X} add ~/Downloads/some-sound.mp3")
            try:
                while not stop.is_set():
                    try:
                        line = input(_prompt(cfg))
                    except KeyboardInterrupt:
                        if stop.is_set():
                            break
                        print()
                        continue
                    except EOFError:
                        print()
                        break
                    try:
                        _print(cmds.run(line))
                    except Quit:
                        break
            finally:
                if save_history:
                    try:
                        save_history()
                    except OSError:
                        pass
    finally:
        print("shutting down...")
        server.stop()
        engine.stop()
        if not cfg["keep_virtual_on_exit"]:
            try:
                virtual.teardown()
            except virtual.VirtualError:
                pass


def run_remote(words: list[str]) -> None:
    line = shlex.join(words)
    if ipc.is_running():
        reply = ipc.send(line)
    else:
        # not running: device listing / library management still work offline
        from gsfx.commands import Commands, Quit
        from gsfx.library import Library

        cfg = Config()
        lib = Library(cfg)
        cmds = Commands(cfg, lib, engine=None)
        try:
            reply = cmds.run(line)
        except Quit:
            reply = "GSFX is not running"
    _print(reply)


def main() -> None:
    p = argparse.ArgumentParser(
        prog="gsfx",
        description="GSFX: a terminal soundboard that sits between your mic and Discord.",
        epilog="With a command (e.g. 'gsfx play airhorn') it controls the running GSFX - "
               "handy for global hotkeys in your window manager.",
    )
    p.add_argument("-d", "--daemon", action="store_true", help="run without the interactive prompt")
    p.add_argument("--no-setup", action="store_true", help="don't create the virtual mic on start")
    p.add_argument("-V", "--version", action="version", version=f"gsfx {__version__}")
    p.add_argument("command", nargs=argparse.REMAINDER, help="command to send, e.g. play airhorn")
    a = p.parse_args()
    if a.command:
        run_remote(a.command)
    else:
        run_app(a.daemon, a.no_setup)


if __name__ == "__main__":
    main()
