"""All GSFX commands. Used by the interactive prompt and by remote control."""

from __future__ import annotations

import random
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from gsfx import virtual
from gsfx.config import SOUNDS_DIR, Config
from gsfx.library import PAD_KEYS, Library, LibraryError

# small ANSI helpers
B, DIM, G, Y, R, C, X = "\x1b[1m", "\x1b[2m", "\x1b[32m", "\x1b[33m", "\x1b[31m", "\x1b[36m", "\x1b[0m"


class CommandError(Exception):
    pass


class Quit(Exception):
    pass


@dataclass
class Cmd:
    name: str
    func: Callable
    usage: str
    help: str
    aliases: tuple[str, ...]
    needs_engine: bool
    group: str


REGISTRY: dict[str, Cmd] = {}
ORDER: list[Cmd] = []


def command(name, usage="", help="", aliases=(), engine=False, group="General"):
    def deco(fn):
        c = Cmd(name, fn, usage, help, tuple(aliases), engine, group)
        ORDER.append(c)
        for n in (name, *aliases):
            REGISTRY[n] = c
        return fn
    return deco


def on_off(arg: str | None, current: bool) -> bool:
    if arg is None or arg == "toggle":
        return not current
    a = arg.lower()
    if a in ("on", "yes", "true", "1", "enable"):
        return True
    if a in ("off", "no", "false", "0", "disable"):
        return False
    raise CommandError(f"expected on/off, got '{arg}'")


def pct(arg: str, current: int, hi: int = 200) -> int:
    try:
        if arg[0] in "+-":
            v = current + int(arg)
        else:
            v = int(arg.rstrip("%"))
    except (ValueError, IndexError):
        raise CommandError(f"expected a volume like 80, +10 or -10, got '{arg}'") from None
    return max(0, min(hi, v))


def flag(v: bool) -> str:
    return f"{G}on{X}" if v else f"{DIM}off{X}"


class Commands:
    def __init__(self, cfg: Config, lib: Library, engine=None):
        self.cfg = cfg
        self.lib = lib
        self.engine = engine
        self.pad_runner: Callable | None = None  # set by the interactive CLI

    # ---- dispatch -----------------------------------------------------
    def run(self, line: str) -> str:
        line = line.strip()
        if not line or line.startswith("#"):
            return ""
        try:
            args = shlex.split(line)
        except ValueError as e:
            return f"{R}error:{X} {e}"
        name, args = args[0].lower(), args[1:]
        cmd = REGISTRY.get(name)
        try:
            if cmd is None:
                # bare sound name/number plays it: "3" or "airhorn"
                try:
                    snd = self.lib.resolve(line)
                except LibraryError:
                    return f"{R}unknown command or sound:{X} {name}  (try 'help')"
                return self._play(snd)
            if cmd.needs_engine and self.engine is None:
                return f"{R}GSFX is not running{X} - start it with: gsfx"
            return cmd.func(self, *args) or ""
        except TypeError as e:
            if "positional argument" in str(e):
                return f"usage: {cmd.name} {cmd.usage}"
            raise
        except (CommandError, LibraryError, virtual.VirtualError, RuntimeError) as e:
            return f"{R}error:{X} {e}"
        except (Quit, KeyboardInterrupt):
            raise
        except Exception as e:  # disk full, permissions, a device vanishing, ...
            return f"{R}error:{X} {type(e).__name__}: {e}"

    def _play(self, name: str) -> str:
        if self.engine is None:
            return f"{R}GSFX is not running{X} - start it with: gsfx"
        return self.engine.play(name)

    def _restart(self):
        if self.engine:
            self.engine.restart()

    # ===================================================================
    @command("help", "[command]", "show commands, or details for one", aliases=("h", "?"))
    def cmd_help(self, topic=None):
        if topic:
            c = REGISTRY.get(topic.lower())
            if not c:
                raise CommandError(f"no command '{topic}'")
            al = f"  {DIM}(aliases: {', '.join(c.aliases)}){X}" if c.aliases else ""
            return f"{B}{c.name} {c.usage}{X}{al}\n  {c.help}"
        out, group = [], None
        for c in ORDER:
            if c.group != group:
                group = c.group
                out.append(f"\n{B}{C}{group}{X}")
            out.append(f"  {B}{c.name:<10}{X} {c.usage:<26} {DIM}{c.help}{X}")
        out.append(f"\n{DIM}Tip: type a sound's number or name on its own to play it.{X}")
        return "\n".join(out).lstrip("\n")

    @command("quit", "", "exit GSFX", aliases=("exit", "q"))
    def cmd_quit(self):
        raise Quit

    @command("status", "", "show devices, volumes and what's playing", aliases=("st",))
    def cmd_status(self):
        cfg, e = self.cfg, self.engine
        vs, vm = virtual.status() if _pactl_ok() else (False, False)
        lines = [f"{B}GSFX status{X}"]
        lines.append(f"  virtual mic   {G + 'ready' + X if vs and vm else R + 'missing (run setup)' + X}"
                     f"   {DIM}← pick '{virtual.SOURCE_DESC}' as your input in Discord{X}")
        if e:
            lines.append(f"  input         {_dev_label(e.active_input, 'in') if e.active_input else R + 'none' + X}")
            lines.append(f"  output        {_dev_label(e.active_output, 'out') if e.active_output else R + 'none' + X}")
            mon = _dev_label(e.active_monitor, 'out') if e.active_monitor else DIM + 'off' + X
            lines.append(f"  monitor       {mon if cfg['monitor_enabled'] else DIM + 'off' + X}")
        lines.append(f"  mic           {R + B + 'MUTED' + X if cfg['mic_muted'] else G + 'live' + X}"
                     f"  vol {cfg['mic_volume']}%")
        lines.append(f"  sfx volume    {cfg['sfx_volume']}%      monitor volume {cfg['monitor_volume']}%")
        gate = f"{cfg['gate']} dB" if cfg["gate"] is not None else f"{DIM}off{X}"
        duck = f" ({cfg['duck_level']}%)" if cfg["duck"] else ""
        lines.append(f"  overlap {flag(cfg['overlap'])}  duck {flag(cfg['duck'])}{duck}"
                     f"  gate {gate}  sidetone {flag(cfg['sidetone'])}")
        if e:
            from gsfx.pad import meter
            lines.append(f"  levels        mic {meter(e.mic_level)}  out {meter(e.out_level)}")
            playing = e.playing()
            if playing:
                lines.append("  playing       " + ", ".join(f"{v.name}{' ↻' if v.loop else ''}" for v in playing))
            for err in (e.error, e.mon_error):
                if err:
                    lines.append(f"  {Y}! {err}{X}")
        lines.append(f"  sounds        {len(self.lib.names())} in {SOUNDS_DIR}")
        return "\n".join(lines)

    # ---- devices ------------------------------------------------------
    @command("devices", "", "list input and output devices", aliases=("devs",), group="Devices")
    def cmd_devices(self):
        return self.cmd_inputs() + "\n\n" + self.cmd_outputs()

    @command("inputs", "", "list input devices (microphones)", aliases=("mics",), group="Devices")
    def cmd_inputs(self):
        from gsfx.engine import list_inputs
        cur = self.engine.active_input if self.engine else self.cfg["input"]
        lines = [f"{B}Input devices{X}  {DIM}(select with: input <number>){X}"]
        sel_default = self.cfg["input"] is None
        lines.append(f"  {G + '●' if sel_default else ' '}{X}  0  {DIM}system default{X}")
        for i, d in enumerate(list_inputs(), 1):
            mark = f"{G}●{X}" if d.id == cur and not sel_default else " "
            note = f"  {G}← in use{X}" if d.id == cur and sel_default and self.engine else ""
            lines.append(f"  {mark} {i:>2}  {d.name}  {DIM}({d.channels}ch){X}{note}")
        return "\n".join(lines)

    @command("outputs", "", "list output devices", aliases=("speakers",), group="Devices")
    def cmd_outputs(self):
        from gsfx.engine import list_outputs
        out_cur = self.engine.active_output if self.engine else self.cfg["output"]
        mon_cur = self.engine.active_monitor if self.engine else self.cfg["monitor"]
        lines = [f"{B}Output devices{X}  {DIM}(output <n> = where the mix goes, "
                 f"monitor <n> = where you hear sounds){X}"]
        for i, d in enumerate(list_outputs(), 1):
            tags = []
            if d.id == out_cur:
                tags.append(f"{G}output{X}")
            if d.id == mon_cur:
                tags.append(f"{C}monitor{X}")
            if d.id == virtual.SINK:
                tags.append(f"{DIM}virtual → Discord{X}")
            mark = f"{G}●{X}" if tags else " "
            lines.append(f"  {mark} {i:>2}  {d.name}  {' '.join(tags)}")
        return "\n".join(lines)

    def _pick(self, devices, arg: str):
        if arg.isdigit():
            i = int(arg)
            if 1 <= i <= len(devices):
                return devices[i - 1]
            raise CommandError(f"no device #{i}")
        a = arg.lower()
        matches = [d for d in devices if a in d.name.lower() or a == d.id.lower()]
        if len(matches) == 1:
            return matches[0]
        if matches:
            raise CommandError("ambiguous: " + "; ".join(d.name for d in matches))
        raise CommandError(f"no device matching '{arg}'")

    @command("input", "<number|name|default>", "choose the microphone to pass through", aliases=("in",), group="Devices")
    def cmd_input(self, *arg):
        from gsfx.engine import list_inputs
        if not arg:
            return self.cmd_inputs()
        a = " ".join(arg)
        if a in ("0", "default"):
            self.cfg["input"] = None
            self._restart()
            return "input → system default"
        d = self._pick(list_inputs(), a)
        self.cfg["input"] = d.id
        self._restart()
        return f"input → {d.name}"

    @command("output", "<number|name|virtual>", "where the mixed audio goes (default: virtual mic)", aliases=("out",), group="Devices")
    def cmd_output(self, *arg):
        from gsfx.engine import list_outputs
        if not arg:
            return self.cmd_outputs()
        a = " ".join(arg)
        if a in ("virtual", "default"):
            self.cfg["output"] = None
            self._restart()
            return f"output → {virtual.SINK_DESC} (Discord: pick '{virtual.SOURCE_DESC}')"
        d = self._pick(list_outputs(), a)
        self.cfg["output"] = d.id
        self._restart()
        note = "" if d.id == virtual.SINK else f"\n{Y}note:{X} Discord only hears you through '{virtual.SOURCE_DESC}'; use 'output virtual' for that."
        return f"output → {d.name}{note}"

    @command("monitor", "[number|name|on|off|default]", "where YOU hear the sounds (headphones)", aliases=("mon",), group="Devices")
    def cmd_monitor(self, *arg):
        from gsfx.engine import list_outputs
        if not arg:
            return f"monitor is {flag(self.cfg['monitor_enabled'])}\n" + self.cmd_outputs()
        a = " ".join(arg)
        if a.lower() in ("on", "off", "toggle"):
            self.cfg["monitor_enabled"] = on_off(a, self.cfg["monitor_enabled"])
            self._restart()
            return f"monitor {flag(self.cfg['monitor_enabled'])}"
        if a == "default":
            self.cfg["monitor"] = None
            self._restart()
            return "monitor → system default output"
        d = self._pick(list_outputs(), a)
        self.cfg["monitor"] = d.id
        self.cfg["monitor_enabled"] = True
        self._restart()
        return f"monitor → {d.name}"

    @command("setup", "", "create the virtual mic for Discord", group="Devices")
    def cmd_setup(self):
        msgs = virtual.setup()
        self._restart()
        return "\n".join(msgs) + f"\nIn Discord: Settings → Voice & Video → Input Device → '{virtual.SOURCE_DESC}'"

    @command("teardown", "", "remove the virtual mic", group="Devices")
    def cmd_teardown(self):
        msgs = virtual.teardown()
        self._restart()
        return "\n".join(msgs)

    # ---- sounds -------------------------------------------------------
    @command("sounds", "[filter]", "list your sound effects", aliases=("ls", "list"), group="Sounds")
    def cmd_sounds(self, filt=None):
        names = self.lib.names()
        if not names:
            return f"no sounds yet. add one with: {B}add ~/Downloads/airhorn.mp3{X}  (or add a whole folder)"
        playing = {v.name for v in self.engine.playing()} if self.engine else set()
        lines = [f"{B}  #  key  name{' ' * 22}len    vol  {X}"]
        for i, n in enumerate(names, 1):
            if filt and filt.lower() not in n:
                continue
            m = self.lib.meta(n)
            d = self.lib.duration(n)
            dur = f"{d:5.1f}s" if d is not None else "    ? "
            tags = (f" {C}↻ loop{X}" if m.get("loop") else "") + (f" {G}▶{X}" if n in playing else "")
            key = m.get("key") or "-"
            lines.append(f"  {i:>2}  {Y}{key:^3}{X}  {n:<26}{dur}  {m.get('volume', 100):>3}%{tags}")
        return "\n".join(lines)

    @command("add", "<file|folder> [name]", "import a sound (mp3/wav/ogg/flac/...) or a folder of them", group="Sounds")
    def cmd_add(self, path, name=None):
        p = Path(path).expanduser()
        if p.is_dir():
            added, errors = self.lib.add_dir(p)
            out = [f"added {len(added)} sound(s): {', '.join(added)}" if added else "no audio files found"]
            out += [f"{Y}skipped:{X} {e}" for e in errors]
            return "\n".join(out)
        n = self.lib.add(p, name)
        m = self.lib.meta(n)
        key = f", pad key [{m['key']}]" if m.get("key") else ""
        return f"added {B}{n}{X} ({self.lib.duration(n):.1f}s{key})"

    @command("remove", "<sound>", "delete a sound", aliases=("rm", "del"), group="Sounds")
    def cmd_remove(self, *tokens):
        if not tokens:
            raise CommandError("usage: remove <sound>")
        name = self.lib.resolve(" ".join(tokens))
        if self.engine:
            self.engine.stop_sound(name)
        self.lib.remove(name)
        return f"removed {name}"

    @command("rename", "<sound> <new-name>", "rename a sound", aliases=("mv",), group="Sounds")
    def cmd_rename(self, old, new):
        name = self.lib.resolve(old)
        new_name = self.lib.rename(name, new)
        if self.engine:
            self.engine.rename_voice(name, new_name)
        return f"{name} → {new_name}"

    @command("move", "<sound> <position>", "reorder a sound in the list", group="Sounds")
    def cmd_move(self, snd, pos):
        name = self.lib.resolve(snd)
        if not pos.isdigit():
            raise CommandError("position must be a number")
        self.lib.move(name, int(pos))
        return f"moved {name} to #{self.lib.names().index(name) + 1}"

    @command("bind", "<sound> <key>", "set a sound's pad-mode key (a-z, 0-9)", aliases=("key",), group="Sounds")
    def cmd_bind(self, snd, key):
        name = self.lib.resolve(snd)
        if len(key) != 1 or key not in PAD_KEYS:
            raise CommandError("key must be a single lowercase letter or digit")
        other = self.lib.by_key(key)
        if other and other != name:
            self.cfg.sounds[other]["key"] = None
        self.cfg.sounds[name]["key"] = key
        self.cfg.save()
        return f"[{key}] → {name}" + (f"  {DIM}(unbound from {other}){X}" if other and other != name else "")

    @command("unbind", "<sound>", "remove a sound's pad key", group="Sounds")
    def cmd_unbind(self, snd):
        name = self.lib.resolve(snd)
        self.cfg.sounds[name]["key"] = None
        self.cfg.save()
        return f"unbound {name}"

    @command("trim", "<sound> <start-sec> [end-sec]", "cut a sound, e.g. trim airhorn 0.2 1.5", group="Sounds")
    def cmd_trim(self, snd, start, end=None):
        name = self.lib.resolve(snd)
        try:
            s, e = float(start), (float(end) if end is not None else None)
        except ValueError:
            raise CommandError("start/end must be numbers of seconds") from None
        length = self.lib.trim(name, s, e)
        return f"trimmed {name} → {length:.2f}s"

    @command("normalize", "<sound|all>", "auto-set volume so sounds are equally loud", aliases=("norm",), group="Sounds")
    def cmd_normalize(self, snd):
        names = self.lib.names() if snd == "all" else [self.lib.resolve(snd)]
        out = []
        for n in names:
            try:
                out.append(f"{n}: volume {self.lib.normalize(n)}%")
                if self.engine:
                    self.engine.update_voice(n)
            except LibraryError as e:
                out.append(f"{Y}{n}: {e}{X}")
        return "\n".join(out)

    @command("record", "<name> <seconds>", "record a clip from your mic as a new sound", aliases=("rec",), engine=True, group="Sounds")
    def cmd_record(self, name, seconds):
        try:
            secs = float(seconds)
        except ValueError:
            raise CommandError("seconds must be a number") from None
        if not 0 < secs <= 60:
            raise CommandError("record between 0 and 60 seconds")
        print(f"{R}● recording {secs:g}s...{X}", flush=True)
        data = self.engine.record(secs)
        n = self.lib.add_recording(name, data)
        return f"saved {B}{n}{X} ({secs:g}s)"

    # ---- playback -----------------------------------------------------
    @command("play", "<sound> [sound...]", "play sound(s) by number, name or prefix", aliases=("p",), engine=True, group="Playback")
    def cmd_play(self, *tokens):
        if not tokens:
            raise CommandError("usage: play <sound>")
        return "\n".join(self.engine.play(self.lib.resolve(t)) for t in tokens)

    @command("random", "", "play a random sound", aliases=("rand",), engine=True, group="Playback")
    def cmd_random(self):
        names = self.lib.names()
        if not names:
            raise CommandError("no sounds")
        return self.engine.play(random.choice(names))  # noqa: S311

    @command("stop", "[sound|all]", "stop one sound or everything", aliases=("s",), engine=True, group="Playback")
    def cmd_stop(self, snd=None):
        if snd is None or snd == "all":
            return f"stopped {self.engine.stop_sound()} sound(s)"
        name = self.lib.resolve(snd)
        return f"stopped {name}" if self.engine.stop_sound(name) else f"{name} wasn't playing"

    @command("loop", "<sound> [on|off]", "make a sound repeat until stopped", group="Playback")
    def cmd_loop(self, snd, state=None):
        name = self.lib.resolve(snd)
        m = self.cfg.sounds[name]
        m["loop"] = on_off(state, bool(m.get("loop")))
        self.cfg.save()
        if self.engine:
            self.engine.update_voice(name)
        return f"loop {name}: {flag(m['loop'])}"

    @command("vol", "<sound|mic|sfx|monitor> <0-200|+n|-n>", "set a volume, e.g. vol mic 80, vol airhorn -20", aliases=("volume", "v"), group="Playback")
    def cmd_vol(self, target=None, value=None):
        keys = {"mic": "mic_volume", "sfx": "sfx_volume", "monitor": "monitor_volume", "mon": "monitor_volume"}
        if target is None:
            return " ".join(f"{k} {self.cfg[v]}%" for k, v in keys.items() if k != "mon")
        if target in keys:
            key = keys[target]
            if value is None:
                return f"{target} volume {self.cfg[key]}%"
            self.cfg[key] = pct(value, self.cfg[key])
            return f"{target} volume → {self.cfg[key]}%"
        name = self.lib.resolve(target)
        m = self.cfg.sounds[name]
        if value is None:
            return f"{name} volume {m.get('volume', 100)}%"
        m["volume"] = pct(value, m.get("volume", 100), hi=400)
        self.cfg.save()
        if self.engine:
            self.engine.update_voice(name)
        return f"{name} volume → {m['volume']}%"

    @command("mute", "[on|off]", "mute/unmute your mic (sounds still play)", aliases=("m",), group="Mic")
    def cmd_mute(self, state=None):
        self.cfg["mic_muted"] = on_off(state, self.cfg["mic_muted"])
        return f"mic {R + B + 'MUTED' + X if self.cfg['mic_muted'] else G + 'live' + X}"

    @command("unmute", "", "unmute your mic", group="Mic")
    def cmd_unmute(self):
        return self.cmd_mute("off")

    @command("gate", "<off|dB>", "noise gate: silence mic below a level, e.g. gate -45", group="Mic")
    def cmd_gate(self, value=None):
        if value is None:
            g = self.cfg["gate"]
            return f"gate {'off' if g is None else f'{g} dB'}  {DIM}(typical: -50 quiet room, -35 noisy){X}"
        if value.lower() == "off":
            self.cfg["gate"] = None
            return "gate off"
        try:
            db = float(value)
        except ValueError:
            raise CommandError("gate takes 'off' or a dB value like -45") from None
        if db > 0:
            db = -db
        self.cfg["gate"] = max(-90.0, db)
        return f"gate on at {self.cfg['gate']} dB"

    @command("duck", "[on|off] [level%]", "lower your mic while a sound plays", group="Mic")
    def cmd_duck(self, state=None, level=None):
        self.cfg["duck"] = on_off(state, self.cfg["duck"])
        if level is not None:
            self.cfg["duck_level"] = pct(level, self.cfg["duck_level"], hi=100)
        return f"ducking {flag(self.cfg['duck'])} (mic at {self.cfg['duck_level']}% while sounds play)"

    @command("sidetone", "[on|off]", "hear your own mic in your headphones", group="Mic")
    def cmd_sidetone(self, state=None):
        self.cfg["sidetone"] = on_off(state, self.cfg["sidetone"])
        return f"sidetone {flag(self.cfg['sidetone'])}"

    @command("overlap", "[on|off]", "allow several sounds at once (off = new sound cuts the old)", group="Playback")
    def cmd_overlap(self, state=None):
        self.cfg["overlap"] = on_off(state, self.cfg["overlap"])
        return f"overlap {flag(self.cfg['overlap'])}"

    @command("pad", "", "keyboard pad mode: press a key to fire a sound", engine=True, group="Playback")
    def cmd_pad(self):
        if self.pad_runner is None:
            raise CommandError("pad mode is only available in the interactive terminal")
        self.pad_runner()
        return ""


def _pactl_ok() -> bool:
    try:
        virtual.status()
        return True
    except virtual.VirtualError:
        return False


def _dev_label(ident: str | None, kind: str) -> str:
    from gsfx.engine import list_inputs, list_outputs
    devs = list_inputs() if kind == "in" else list_outputs()
    for d in devs:
        if d.id == ident:
            return d.name
    if ident == virtual.SINK:
        return virtual.SINK_DESC
    return ident or "?"


def complete_words(lib: Library) -> list[str]:
    return sorted(set(REGISTRY) | set(lib.names()))
