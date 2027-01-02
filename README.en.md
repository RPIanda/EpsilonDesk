# EpsilonDesk

English | [中文](README.md)

EpsilonDesk (short form **eDesk**; code, configuration and commands use `edesk`) is a self-contained, lightweight **web desktop**: a small Python service plus a zero-build native frontend that provides window management, a real terminal and system control in the browser, backed by a real machine.

It targets headless Linux servers, low-memory single-board computers and handhelds, and works well as a local Homelab console. It also runs natively on Windows for development and debugging. The frontend needs no npm, bundler or CDN; the backend uses only the Python standard library and one HTTP/WebSocket library.

## Screenshots

EpsilonDesk with the pixel starfield wallpaper:

<p align="center">
  <img src="docs/images/01-desktop.jpg" width="100%" alt="Desktop">
  <br><br>
  <b>Desktop</b>
</p>

<p align="center">
  <img src="docs/images/02-system-resources.jpg" width="100%" alt="System resources">
  <br><br>
  <b>System resources</b>
</p>

<p align="center">
  <img src="docs/images/03-network.jpg" width="100%" alt="Network">
  <br><br>
  <b>Network</b>
</p>

<p align="center">
  <img src="docs/images/04-audio.jpg" width="100%" alt="Audio">
  <br><br>
  <b>Audio</b>
</p>

<p align="center">
  <img src="docs/images/05-battery.jpg" width="100%" alt="Battery">
  <br><br>
  <b>Battery</b>
</p>

<p align="center">
  <img src="docs/images/06-terminal.jpg" width="100%" alt="Terminal">
  <br><br>
  <b>Terminal</b>
</p>

<p align="center">
  <img src="docs/images/07-fastfetch.jpg" width="100%" alt="fastfetch">
  <br><br>
  <b>fastfetch</b>
</p>

<p align="center">
  <img src="docs/images/08-btop.jpg" width="100%" alt="btop">
  <br><br>
  <b>btop</b>
</p>

<p align="center">
  <img src="docs/images/09-pnana.jpg" width="100%" alt="Pnana">
  <br><br>
  <b>Pnana</b>
</p>

<p align="center">
  <img src="docs/images/10-rig-radio.jpg" width="100%" alt="rig radio">
  <br><br>
  <b>rig radio</b>
</p>

## Capabilities

### Web desktop

- **Scrolling band window manager**: windows are not stacked or freely positioned; they sit on a horizontally scrollable band. The focused window stays centered while its neighbors peek in from both sides — click or scroll to switch. The band has direct-manipulation dragging, inertia and spring snapping, and collapses to a single full-width window on narrow screens.
- **Top status bar**: a capsule-shaped status bar showing clock, Wi-Fi, power and system resources, with expandable network and power actions.
- **Appearance**: photographic wallpapers and 12 built-in color themes (Catppuccin, Tokyo Night, Dracula, Nord, Gruvbox, Rosé Pine and others). A theme package can bind a wallpaper, font and terminal palette to one theme, and generates matching xterm and code-server color tables.

### Terminal

- **Real PTY**: native PTY on Linux/POSIX and ConPTY on Windows — not command replay or terminal emulation.
- **Multiple sessions**: up to six terminal sessions per window, with a session sidebar, tab renaming, close confirmation and fullscreen mode.
- **Interaction details**: terminal search, bracketed-paste protection, IME composition gating, character-width-aware layout, scrollback and live WebSocket streaming.
- **Command audit**: parses OSC 133 semantic markers and records command start, end and exit status in the audit log.
- **Standalone terminal page**: `/desk/term.html` provides a full-page terminal outside the desktop shell for review and troubleshooting.

### Application integration

The desktop can launch local TUI programs as windows, using the same terminal renderer and window shell:

| Application | Purpose |
| --- | --- |
| Terminal | Built-in full terminal |
| rig radio | Internet radio |
| PNANA | Text editor (optional newline patch, see below) |
| Lazygit | Git client |
| Yazi | File manager |
| fzf | Fuzzy finder |
| Glow | Markdown viewer |
| btop | Resource monitor |

These programs are not distributed with the repository; the desktop only invokes commands from the system `PATH` (`rig`, `lazygit`, `yazi` and so on). Add `--with-tui` to the one-command installer to install missing items through the distribution package manager, or run the bundled installer directly:

```bash
./install.sh --with-tui                  # install the service and missing TUI apps (Huawei Cloud by default)
./install.sh --with-tui --mirror official  # same, using the system's existing apt sources
python3 scripts/install.py               # interactive: Huawei Cloud by default, inspect and install missing items
python3 scripts/install.py --dry-run     # show the commands without running them
python3 scripts/install.py --mirror official  # install TUI packages from the system's existing apt sources
python3 scripts/install.py --without-tui # status and manual instructions only
```

It selects `apt` / `dnf` / `pacman` / `zypper` on Linux and `winget` on Windows, and prints official acquisition instructions for programs without a packaged build; every step can be skipped. Once a command is on `PATH`, the corresponding application opens. Missing applications stay on the desktop and show an install notice when clicked, without affecting anything else.

#### PNANA newline patch (optional)

PNANA 0.0.7 has a display defect: after pressing Enter the new line is not drawn until something else refreshes the view, so Enter looks like it did nothing. The visible line count cache (the value the editor uses to decide how many lines to render) is invalidated only when code folding changes, so it keeps serving a stale count after the line count changes.

The repository ships [patches/pnana-newline-0.0.7.patch](patches/pnana-newline-0.0.7.patch), which touches two files (`include/pnana/core/document.h`, `src/core/document.cpp`): the cache also records the line count and is dropped whenever that count changes. The patch is anchored to the 0.0.7 context, so re-check it against other versions.

```bash
sha256sum PNANA-0.0.7.tar.gz   # expected 57d6b1e381a06362d516bcc7bec9e98d9cdb5b068ec669b2d4aed8d5b7c24a55
tar xzf PNANA-0.0.7.tar.gz && cd PNANA-0.0.7
git apply --check -p1 ../patches/pnana-newline-0.0.7.patch && echo applies cleanly
patch -p1 < ../patches/pnana-newline-0.0.7.patch
git hash-object include/pnana/core/document.h src/core/document.cpp
```

After patching, those two hashes must be `286b4e0e1062276922551dd9b7bd278681fbb408` and `27167506ff79de36a933a33d0731e0d212cf3d1c` (before patching they are `2d29484ce18a0d285c02426a9cb561df4b3853ba` and `19002e65f5b8c7cb97a2f2f46b48c0d26141c4e8`). A mismatch means the sources or the patch differ from what was verified; stop before building.

Building requires FTXUI (the terminal UI library) 6.1.6 or 6.1.9: the `apt` build 5.0.0 lacks the `ForceHandleCtrlC` symbol and upstream `main` has removed it, so neither compiles. The verified artifact (arm64) hashes to `e2ceab498ee16b4d70641e9abe5d5c2b1e7aba5ff7e366bc28ab167e56c76ddb`; another toolchain is not expected to reproduce it byte for byte.

Ready-made device scripts: `scripts/x2_pnana_fix.sh` runs the whole pipeline remotely and idempotently (download, verify, patch, build, A/B check, back up and replace in place), and `scripts/x2_pnana_arm.sh` drives it from the local machine (wait for the device, push the script, follow the log, collect the artifact).

The check is not eyeball-based: the program is attached to a pty (a real terminal window, emulated), fed a fixed input, and keywords are counted after stripping ANSI escape sequences (the colour and cursor control codes terminals use). Unpatched: `CHARLIE` appears 0 times, `SIX-foxtrot` 2 times. Patched: 1 and 3. The desktop was reinstalled and re-verified on real hardware with these numbers.

### System and network

- **Real metrics**: CPU, memory, temperature, battery, disk, network interfaces and link state from `/proc`, `/sys` or Windows system APIs. Anything that cannot be measured is omitted rather than faked.
- **System control**: shutdown, reboot and suspend; systemd unit inspection and start/stop/restart; journal logs; timezone configuration.
- **Network**: Wi-Fi scanning, connect/disconnect, saved-profile management and hotspot activation through NetworkManager, with read-only degradation when it is unavailable. Additional APIs cover netplan try/rollback, firewall rules and Bluetooth status/toggle.
- **File API**: list, search, read, write, copy, move, rename and delete, plus read-only docx preview.
- **TLS**: a local root CA and short-lived leaf certificates. The leaf automatically includes the machine's LAN IP, so devices only need to trust the root once; renewing an IP or certificate re-signs only the leaf.

### Access and security

- Strict CSP on the frontend: `script-src 'self'`, `style-src 'self'`, no inline scripts or styles; text content is built with `textContent`, not HTML string concatenation.
- Every mutating request validates Origin and a CSRF token. The terminal is admin-only and isolates PTYs per session; security-relevant actions are written to the audit log.
- There is no login page: the first request creates a local administrator session. **The one-command installer defaults to local**: both HTTP 8080 and HTTPS 8443 bind `127.0.0.1`. Only `./install.sh --listen lan` binds HTTPS 8443 to `0.0.0.0` (HTTP 8080 stays loopback) for LAN devices. **Anyone who can reach port 8443 has administrator capabilities, including a real terminal. Expose it only on trusted networks and restrict sources with a firewall.**
- When starting from source without a configuration file, the service's own defaults are HTTP `127.0.0.1:8080` and HTTPS `0.0.0.0:8443`; for local-only HTTPS set `[server] tls_listen_address = "127.0.0.1"`, or use the installer's default local mode.

## One-command install

Run this from the repository root:

```bash
./install.sh
```

The installer detects the distribution (Ubuntu 24.04+/Debian 13+, Raspberry Pi OS Trixie+, Arch/Omarchy; WSL is best-effort), requires Python ≥ 3.12.1 (installs it through the package manager when the distribution provides a suitable package, otherwise prints upgrade guidance and exits), creates an isolated venv and installs `aiohttp`, copies the source to `~/.local/share/edesk`, registers and starts a per-user systemd service (falling back to a background launcher when user systemd is unavailable), verifies `/api/v1/healthz`, and prints the access URLs.

If an existing venv is missing pip (for example because `python3.13-venv` and therefore `ensurepip` were unavailable), the installer no longer treats it as reusable: it first tries `ensurepip`, installs the missing venv package through the package manager (such as `python3.13-venv`) when needed, and only recreates the venv if repair still fails.

### China mirror (Huawei Cloud)

The installer uses the Huawei Cloud mirror by default: `./install.sh` creates a temporary `APT_CONFIG` and source list for this installer run (and its child processes) only, pointing at the Huawei Cloud Debian mirror (`trixie`, `trixie-updates`, `trixie-security`, generated from the system's Debian codename); `pip install aiohttp` also uses the Huawei Cloud PyPI index. The system's `/etc/apt` configuration and Armbian sources (including configng) are left untouched and are not contacted during the mirrored install; temporary files are removed when the installer exits, whether it succeeds or fails.

```bash
./install.sh                            # default: temporary Huawei Cloud Debian/PyPI mirror
./install.sh --mirror official          # use the system's existing apt sources and official PyPI
# non-interactive LAN install:
./install.sh --yes --listen lan
```

`--mirror official` uses the system's existing apt sources and official PyPI; `--mirror auto` selects Huawei Cloud when the system timezone is a China timezone or the locale is `zh_CN`, otherwise official; `--mirror huawei` is the same as the default. On non-Debian/Armbian or non-apt systems the existing apt sources are kept (PyPI still uses Huawei Cloud). Mirror choice is per run and not saved; re-runs follow the command line or `EDESK_MIRROR`.

The access mode defaults to **local**: HTTP 8080 and HTTPS 8443 both bind `127.0.0.1`. Enable LAN access explicitly:

```bash
./install.sh --listen lan
```

LAN mode binds only HTTPS 8443 to `0.0.0.0`; HTTP 8080 stays loopback. The installer prints `https://<LAN-IP>:8443/desk/` and reminds you to allow the port through `ufw` / `firewalld`. There is no login page, so anyone who can reach 8443 has administrator capabilities, including a real terminal — use it only on trusted networks.

Common options:

| Option | Meaning |
| --- | --- |
| `--yes` | Non-interactive; local on first run, no TUI apps |
| `--listen local\|lan` | Access mode; local by default, including `--yes` first run |
| `--mirror official\|huawei\|auto` | Download source; huawei by default (uses the temporary Huawei Cloud Debian/PyPI mirror for this run only, without editing `/etc/apt` or Armbian sources); `official` uses the system's existing apt sources and official PyPI; `auto` picks Huawei on China timezone / Chinese locale |
| `--with-tui` / `--without-tui` | Install / skip optional TUI apps |
| `--dry-run` | Print actions without changing the system |
| `--prefix DIR` | Self-contained install root for testing; skips systemd registration |
| `--http-port N` / `--https-port N` | Ports, default 8080 / 8443 |
| `--uninstall` | Stop the service and remove program, venv and config (state kept) |

Re-running is idempotent: saved access mode and ports are reused; pass `--listen` or ports explicitly to override them. `--with-tui` delegates to `scripts/install.py` and the distribution package manager, and never adds third-party binaries to the repository; with the default Huawei Cloud mirror the TUI step inherits the same temporary Huawei Cloud apt configuration, and running `python3 scripts/install.py` standalone is supported too (pass `--mirror official` to use the system's existing apt sources).

### Manual run

Without the installer, Python ≥ 3.12.1 and `aiohttp` (the only third-party runtime library) are required. Run directly from the source tree:

```bash
PYTHONPATH=src python3 -m edesk serve
```

Open <http://127.0.0.1:8080/desk/>. This path uses the service's own default configuration; for local-only HTTPS set `[server] tls_listen_address` to `"127.0.0.1"`. On a development machine, `python3 scripts/dev_serve.py` keeps runtime state inside the repository's `.dev-state/`.

### Configuration

By default, the one-command installer writes `~/.local/share/edesk/config/edesk.toml` (`<prefix>/config/edesk.toml` with `--prefix`) and starts the service with an explicit `--config`. When running manually, `edesk.toml` is searched in this order; `--config` overrides it:

1. `/etc/edesk/edesk.toml`
2. `~/.config/edesk/edesk.toml`
3. `./edesk.toml`

Every field has a default, so the service starts without a configuration file. When running as a non-root user, set `EDESK_STATE_DIR` to choose where sessions, certificates and logs live.

### LAN HTTPS

Use `./install.sh --listen lan` for the one-command installer; it creates and maintains the local CA and leaf certificate, prints `https://<device-ip>:8443/desk/` (change the port with `--https-port`), and reminds you to allow the port through `ufw` / `firewalld`. When running manually:

```bash
PYTHONPATH=src python3 -m edesk tls          # inspect or create the local CA and leaf
PYTHONPATH=src python3 -m edesk tls --status # inspect only
```

The root certificate `ca-cert.pem` lives under `tls/` in the state directory: `~/.local/share/edesk/state/tls/ca-cert.pem` by default for the one-command installer, or `<prefix>/state/tls/ca-cert.pem` with `--prefix`. Restricting source addresses with a firewall is still recommended in LAN mode.

### Phone access and landscape

Phones and tablets must use the LAN HTTPS address `https://<device-ip>:8443/desk/` (HTTP 8080 listens on `127.0.0.1` only and is unreachable from the phone). After allowing port 8443 on a trusted network, open that address in the phone browser. The service uses a local self-signed CA; until the root certificate is trusted, the browser will usually warn that the certificate is untrusted or the connection is not private. Install and trust the `ca-cert.pem` above in the phone/tablet system settings first; for temporary testing on a trusted network only, you may verify the device IP and continue through the browser warning.

Landscape support is progressive: the page never forces orientation arbitrarily. Only after a user gesture successfully enters fullscreen on a phone/tablet (for example, the first tap or key press that triggers fullscreen) does it try `screen.orientation.lock('landscape')`; a missing API, thrown error or rejected Promise is ignored quietly. Desktop browsers, the local kiosk, and the browser kiosk with `?kiosk=1` are unaffected. If the phone has system rotation lock enabled, turn it off before rotating.

### Local kiosk

Requires WebKitGTK 6 and PyGObject:

```bash
PYTHONPATH=src python3 -m edesk.backends.renderer_webkitgtk \
  --url http://127.0.0.1:8080
```

### Browser kiosk

Use Chrome or Edge kiosk mode from an existing desktop session:

```bash
google-chrome --kiosk --user-data-dir="$HOME/.config/edesk-chrome-kiosk" \
  "http://127.0.0.1:8080/desk/?kiosk=1"
# or
microsoft-edge --kiosk --user-data-dir="$HOME/.config/edesk-edge-kiosk" \
  "http://127.0.0.1:8080/desk/?kiosk=1"
```

`?kiosk=1` skips automatic fullscreen and the Super+Esc fullscreen toggle so the browser's native fullscreen exit prompt is not triggered. Esc does not exit kiosk mode; use Alt+F4 or terminate the browser process. If you changed the port or use LAN HTTPS, replace the URL with the actual address.

### systemd

The one-command installer writes and enables `~/.config/systemd/user/edesk.service` (falling back to a background launcher without user systemd; with `--prefix` it does not register the unit, which stays under the prefix for inspection). `systemd/` also contains system-level service, kiosk, slice and sysusers/tmpfiles templates. Adjust paths and users for the target system, then enable:

```bash
sudo systemctl enable --now edesk.service
```

## Repository layout

```text
install.sh              one-command installer (Linux / WSL)
src/edesk/              Python service
  api/                  HTTP routes, WebSocket, static hosting, middleware
  backends/             metrics, network, terminal, files, themes, TLS, kiosk
  auth.py               auth backends and login guard
  session.py            sessions and CSRF
  audit.py              audit log
  config.py             TOML configuration
  __main__.py           serve / tls / theme / sat entry points

web/desk/               zero-build frontend
  index.html            desktop entry
  term.html             standalone terminal page
  css/                  design tokens, layout, components, desktop and terminal styles
  js/                   desktop shell, window manager, terminal, themes
  assets/               wallpapers, icons, fonts, theme packages

scripts/                installer, dev server, TLS and asset generators, WSL launchers, static checks
patches/                optional patches for upstream apps (PNANA newline fix)
systemd/                systemd units and system account/directory configuration
tests/                  Python unit tests and frontend .mjs tests
docs/                   current design, specification and terminal evidence documents
DESIGN.md               visual specification
MOTION.md               motion specification
```

## License

Licensed under the [PolyForm Noncommercial 1.0.0](https://polyformproject.org/licenses/noncommercial/1.0.0): noncommercial use and free distribution are permitted; commercial use requires separate authorization from the author. See [LICENSE](LICENSE).
