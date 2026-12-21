# GSFX

A terminal soundboard that sits between your microphone and Discord (or any app).

```
 your mic ──► GSFX ──► "GSFX Virtual Mic" ──► Discord
               ▲   └──► your headphones (so you hear the sounds too)
         sound effects
```

## Install

GSFX runs on Linux with PipeWire or PulseAudio, and needs Python 3.10 or newer.

**1. Install the system tools** (`ffmpeg` decodes your sound files, `pactl` creates the virtual mic):

| Distro | Command |
|---|---|
| Arch / Manjaro | `sudo pacman -S ffmpeg libpulse` |
| Ubuntu / Debian / Mint / Pop!_OS | `sudo apt install ffmpeg pulseaudio-utils` |
| Fedora | `sudo dnf install ffmpeg pulseaudio-utils` |

**2. Install GSFX** with [uv](https://docs.astral.sh/uv/) (recommended):

```sh
uv tool install git+https://github.com/rehhd/gsfx
```

or with [pipx](https://pipx.pypa.io/):

```sh
pipx install git+https://github.com/rehhd/gsfx
```

**3. Run it:**

```sh
gsfx
```

If your shell says `command not found`, run `uv tool update-shell` (or `pipx ensurepath`) and open a new terminal.

To update later: `uv tool upgrade gsfx` (or `pipx upgrade gsfx`).
To uninstall: `uv tool uninstall gsfx` (or `pipx uninstall gsfx`).

### From source

```sh
git clone https://github.com/rehhd/gsfx
cd gsfx
uv run gsfx
```

## Hooking it up to Discord

1. Start `gsfx`. On first start it creates the virtual devices.
2. In Discord go to **User Settings → Voice & Video → Input Device** and pick **GSFX Virtual Mic**.
3. In GSFX, run `inputs` and then `input <n>` to choose your real mic.
4. In Discord's voice settings, **turn off Noise Suppression (Krisp) and Echo Cancellation**,
   or Discord will filter out your sound effects as "noise".

## Quick tour

```
add ~/Downloads/airhorn.mp3     import a sound (it's copied into the library)
add ~/Downloads/memes/          import a whole folder
sounds                          list them (with numbers and pad keys)
1   /  airhorn  /  air          play by number, name, or prefix
stop                            stop everything
pad                             keyboard pad mode: one key = one sound
```

### All commands

| Command | What it does |
|---|---|
| `devices`, `inputs`, `outputs` | list audio devices |
| `input <n\|name\|default>` | choose your real microphone |
| `output <n\|name\|virtual>` | where the mix goes (default: the virtual mic) |
| `monitor <n\|name\|on\|off>` | where **you** hear the sounds (headphones) |
| `setup` / `teardown` | create / remove the virtual mic |
| `add <file\|folder> [name]` | import sounds |
| `remove`, `rename`, `move` | manage the library |
| `bind <sound> <key>` / `unbind` | set pad-mode keys (sounds get 1-9, 0, q, w... automatically) |
| `trim <sound> <start> [end]` | cut a sound (seconds) |
| `normalize <sound\|all>` | match loudness between sounds |
| `record <name> <secs>` | record a clip from your mic as a new sound |
| `play <sound...>`, `random`, `stop [sound]` | playback |
| `loop <sound> [on\|off]` | loop a sound; pressing it again stops it |
| `vol <sound\|mic\|sfx\|monitor> <0-200\|+n\|-n>` | volumes |
| `mute [on\|off]` | mute your mic (sounds still go through) |
| `gate <off\|dB>` | noise gate, e.g. `gate -45` |
| `duck [on\|off] [level%]` | lower your mic while a sound plays |
| `sidetone [on\|off]` | hear your own mic in your headphones |
| `overlap [on\|off]` | layer sounds, or let a new sound cut off the old one |
| `status` | devices, levels, what's playing |

Tab completes commands, sound names and file paths. Settings are saved automatically.

### Pad mode
Each bound key fires its sound. Other keys: `space` stops all sounds, `M` mutes the mic,
`R` plays a random sound, `+`/`-` change the sound volume, `Esc` or `Q` goes back to the prompt.

## Global hotkeys / remote control

While GSFX is running, any terminal (or your window manager) can control it:

```sh
gsfx play airhorn
gsfx stop
gsfx mute
```

For example, in Hyprland: `bind = SUPER, F1, exec, gsfx play airhorn`;
in sway or i3: `bindsym $mod+F1 exec gsfx play airhorn`.

Run it headless with `gsfx --daemon`. To start it on login:

```ini
# ~/.config/systemd/user/gsfx.service
[Unit]
Description=GSFX
After=pipewire-pulse.service

[Service]
ExecStart=%h/.local/bin/gsfx --daemon
Restart=on-failure

[Install]
WantedBy=default.target
```
then `systemctl --user enable --now gsfx`.

## Files
- settings: `~/.config/gsfx/config.json`
- sounds: `~/.local/share/gsfx/sounds/`

## License

MIT, see [LICENSE](LICENSE).
