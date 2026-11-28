# pi/: the installer and the system services

Everything here is installed onto the Pi by `install.sh`. The unit files are
templates: the installer fills in `@APP_DIR@` (`/opt/songdock/app`), `@VENV@`
(`/opt/songdock/venv`), `@HOME@` and `@USER@` (the dock's login user), copies them
to `/etc/systemd/system/`, and enables them.

## install.sh

```sh
sudo ./pi/install.sh           # install or update
sudo ./pi/install.sh --check   # only report what would change
```

Safe to run again: every step checks first and only acts when needed. It:

- copies itself and the code into `/opt/songdock/app`, **owned by root** (the
  services run as root, so code the login user could edit would make that account
  root), and re-runs from there;
- installs the missing apt packages (ffmpeg, mp3gain, rsync, eject, dosfstools,
  Pillow, gpiozero, lgpio, spidev, python3-venv, DejaVu fonts) and creates the venv
  from `requirements.txt`;
- turns on SPI for the display, keeps the journal across restarts
  (`/etc/systemd/journald.conf.d/50-musicdock-persistent.conf`, 50 MB), turns Wi-Fi
  power saving off, adds the Wi-Fi driver fix for WPA2/WPA3 on 6.18 kernels;
- creates `~/.config/musicdock/config.toml` from `config.example.toml` (mode 600) if
  there's none, and `/var/lib/musicdock` for the record and screen state;
- installs the services, the udev rule, the NetworkManager hook, `/etc/tmpfiles.d/
  musicdock.conf` (makes `/run/musicdock` at boot), and the `musicdock-status` and
  `musicdock-players` commands in `/usr/local/bin`;
- applies the check interval once (`jobs/dock_timer.py`) and says if a reboot is
  needed.

`scripts/deploy.sh` runs it over SSH from a development Mac; `jobs/dock_update.py`
runs it for automatic updates.

## Triggers

| File | What it does |
|---|---|
| `99-musicdock.rules` | udev: a USB device with a filesystem appears → start `musicdock-sync@<device>`; a USB disk is removed → `musicdock-rest@unplug`. Only *triggers* (udev kills long work) |
| `90-musicdock-wifi` | NetworkManager dispatcher hook: Wi-Fi up/down → `musicdock-wifi-refresh` |
| `musicdock-resync.path` | a re-sync request file appears → `musicdock-resync.service` |
| `musicdock-settings.path` | `config.toml` changes → `musicdock-settings.service` |

## Services and timers

| Unit | Runs | When |
|---|---|---|
| `musicdock-boot.service` | `jobs/dock_boot.py` (boot screens) | once per power-on, as early as possible |
| `musicdock-prepare.service` / `.timer` | `jobs/dock_prepare.py` as the login user, nice 19 | 1 min after boot, then `check_interval_minutes` after each run ends |
| `musicdock-sync@.service` | `jobs/dock_sync.py --device /dev/%I` as root | from the udev rule; ordered after the boot service |
| `musicdock-rest@.service` | `dock_status.py --rest` (back to DOCK READY) | on unplug, and 10 min after a sync |
| `musicdock-resync.service` | `jobs/dock_resync.py` | from its path unit |
| `musicdock-settings.service` | `jobs/dock_timer.py` (check interval → prepare timer) | from its path unit, and the installer |
| `musicdock-update.service` / `.timer` | `jobs/dock_update.py` | every 15 min, from 15 min after boot |
| `musicdock-usbport.service` / `.timer` | `jobs/dock_usbport.py` (USB, Wi-Fi chip, SD card watch) | every 30 s |
| `musicdock-wifiprefer.service` / `.timer` | `jobs/dock_wifiprefer.py` | every 5 min, from 10 min after boot |
| `musicdock-wifi-refresh.service` | `dock_status.py --refresh` | from the NetworkManager hook, after 5 s |

The frequent root timers set `LogLevelMax=warning`, so their start/finish lines
don't fill the journal (`core/dock_log.py` keeps their own warnings).

## Other files

- `requirements.txt`: the venv's packages, pinned (pygpod, mutagen). Changing the pin
  moves every dock at its next install or update; see "Updating pygpod" in CLAUDE.md.
- `release_signers`: the public key(s) automatic updates trust (OpenSSH
  `allowed_signers` format). Shipped with the code, so the dock's installed code
  decides what it accepts.
