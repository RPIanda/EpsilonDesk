'''L3 local screen: a WebKitGTK 6.0 kiosk host (backend webview-webkitgtk).

Why WebKitGTK, and why there is no webview-cog
---------------------------------------------
The original design named the local-screen backend webview-cog after cog, the
small WPE launcher that used to be the obvious choice for a frameless
single-URL browser. That path is dead on the deployment baseline. Measured on
Ubuntu 26.04 LTS (resolute), the whole WPE chain -- cog, libwpewebkit,
wpebackend-fdo / wpebackend-rdk, gir1.2-wpe-1.0, gir1.2-wpewebkit-1.0 -- has
been removed from the archive with no installation candidate at all. So for v1:

* webview-webkitgtk is the real backend, built on libwebkitgtk-6.0-4
  (2.52.6-0ubuntu0.26.04.1) plus gir1.2-webkit-6.0 and gir1.2-gtk-4.0, driven
  through PyGObject (python3-gi). amd64 and arm64 are in sync at that version,
  so a Raspberry Pi 400 and the server/WSL host share one capability line and
  the front end needs no dual track.
* webview-cog survives only as an ALIAS accepted by
  canonicalise_renderer_backend(), so an existing edesk.toml keeps
  resolving and gets a log line explaining the rename. There is no cog code and
  there will not be any in v1: resolute removed the WPE chain, the name is a
  placeholder abstraction and nothing more.
* native-lvgl stays the escape-hatch name for a non-browser L3 and is not
  implemented here.
* The legacy ABI libwebkit2gtk-4.1-0 is deliberately not used: it is tied to
  GTK 3 and is in maintenance mode, while the 6.0 (GTK 4) line is what Ubuntu
  keeps in sync across architectures.

Shape of this module
--------------------
1. Two processes, one module. The ABC in edesk.backends.base requires the
   renderer to be an independent process reached over a URL -- Python must
   never talk to the page through a language binding. This file is therefore
   both halves of that split: the parent half (WebKitGtkRendererBackend)
   manages a child process, and the child half (run_kiosk_window(), main()) is
   what that child executes through
   python3 -m edesk.backends.renderer_webkitgtk. Keeping both halves in one
   module keeps their argument contract in one place.
2. gi is imported lazily, inside functions, never at module scope. PyGObject is
   an optional system package; on a board without it even importing this module
   must keep working, because L1 imports the backend registry unconditionally.
3. Probe, degrade, never raise. probe_webkitgtk() answers whether this machine
   could draw a WebView at all, and it catches ImportError (no PyGObject),
   ValueError (gi.require_version raising Namespace WebKit not available, which
   is exactly what an installed python3-gi without the typelibs does) and
   anything else the binding may throw. When the answer is no, capabilities()
   drops the renderer capability, launch() logs and returns, and health()
   reports alive=False with the reason -- L1 then keeps running on the mock
   backend path instead of dying at start-up.
4. Kiosk lockdown happens in two layers. A decide-policy handler refuses
   everything that would navigate away from the own origin of the panel (new
   windows, history navigation, cross-origin links, downloads), and a
   capture-phase Gtk.EventControllerKey swallows browser-ish key combos.
   WebKitGTK ships no browser chrome, so those combos have no built-in binding
   to begin with; the controller exists so that a stray shortcut inside the
   page, or a keyboard carrying browser keys, cannot take the kiosk somewhere
   else. Combos the panel may legitimately need (Ctrl+C/V/A, Ctrl+F for in-page
   search, Ctrl+S) are NOT blocked.
5. The sandbox switch is an operator decision, not a default. WebKitGTK 2.52
   runs its web processes inside bubblewrap. Whether that works depends on
   kernel.apparmor_restrict_unprivileged_userns, whose value has not been
   measured on the target boards yet (a WSL kernel is not evidence), so the
   escape hatch WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS=1 is supported, logged
   loudly when used, and documented as a deploy-time decision. See
   resolve_sandbox_disabled().

Standard library only at module scope; every GTK/WebKit symbol is reached
through PyGObject inside the child process.
'''

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import logging
import os
import signal
import subprocess
import sys
import time
import types
import urllib.parse
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, ClassVar

from ..model import RendererHealth
from .base import RENDERER_NAMES, RendererBackend

__all__ = [
    'ALLOWED_URL_SCHEMES',
    'BACKEND_NAME',
    'BLOCKED_SHORTCUTS',
    'CHILD_MODULE',
    'EXIT_NO_DISPLAY',
    'EXIT_OK',
    'EXIT_RUNTIME',
    'EXIT_UNAVAILABLE',
    'EXIT_USAGE',
    'FULLSCREEN_LOCK_SHORTCUTS',
    'GTK_TYPELIB_VERSION',
    'LEGACY_BACKEND_ALIASES',
    'RENDERER_BACKEND_NAMES',
    'SANDBOX_ENV_VAR',
    'WEBKIT_TYPELIB_VERSION',
    'WebKitGtkAvailability',
    'WebKitGtkRendererBackend',
    'build_child_argv',
    'canonicalise_renderer_backend',
    'clear_probe_cache',
    'is_loopback_url',
    'main',
    'origin_of',
    'probe_webkitgtk',
    'resolve_blocked_combos',
    'resolve_sandbox_disabled',
    'run_kiosk_window',
    'shortcut_matches',
]

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Names, versions and the child-process contract
# ---------------------------------------------------------------------------

#: Canonical name of this backend, as reported in RendererHealth.backend.
BACKEND_NAME = 'webview-webkitgtk'

#: GTK namespace version. WebKitGTK 6.0 is the GTK 4 ABI; the legacy
#: libwebkit2gtk-4.1 (GTK 3) line is not used.
GTK_TYPELIB_VERSION = '4.0'

#: WebKit namespace version -- the gir1.2-webkit-6.0 typelib.
WEBKIT_TYPELIB_VERSION = '6.0'

#: Module path the child process is started with (python3 -m module).
CHILD_MODULE = __name__

#: Alias spellings accepted from configuration.
#:
#: webview-cog (and the short cog / wpe / wpewebkit forms) date from the design
#: that still assumed a WPE launcher. resolute removed the entire WPE chain, v1
#: does not implement cog, and the names are kept purely so existing
#: configuration and existing write-ups keep resolving -- a placeholder
#: abstraction, not a second code path.
LEGACY_BACKEND_ALIASES: Mapping[str, str] = types.MappingProxyType(
    {
        'webview-webkitgtk': BACKEND_NAME,
        'webkitgtk': BACKEND_NAME,
        'webview-cog': BACKEND_NAME,
        'cog': BACKEND_NAME,
        'wpe': BACKEND_NAME,
        'wpewebkit': BACKEND_NAME,
    }
)

#: Every backend name canonicalise_renderer_backend() accepts. auto means pick
#: whatever this machine has, none switches the layer off.
RENDERER_BACKEND_NAMES: frozenset[str] = frozenset(
    {BACKEND_NAME, 'native-lvgl', 'auto', 'none'}
)

#: Deploy-time escape hatch understood by WebKitGTK itself and read here, so the
#: decision is visible in the log and in the child environment.
#:
#: Risk: disabling the sandbox means a compromised web process can reach the
#: files and sockets of the service user. It is only justified when bubblewrap
#: cannot start at all, i.e. when the real board reports
#: kernel.apparmor_restrict_unprivileged_userns = 1 and AppArmor denies the
#: unprivileged user namespace. The first deployment on every board must
#: measure that sysctl and then decide; until somebody has evidence to the
#: contrary the default stays sandbox-on.
SANDBOX_ENV_VAR = 'WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS'

#: Environment spellings that mean yes.
_TRUTHY: frozenset[str] = frozenset({'1', 'true', 'yes', 'on', 'enable', 'enabled'})

#: Environment spellings that mean no (an empty value counts as no).
_FALSY: frozenset[str] = frozenset(
    {'0', 'false', 'no', 'off', 'disable', 'disabled', ''}
)

#: Child exit codes. Distinct numbers so the parent can say why the screen is
#: black without parsing prose.
EXIT_OK = 0
EXIT_USAGE = 2
EXIT_UNAVAILABLE = 3
EXIT_NO_DISPLAY = 4
EXIT_RUNTIME = 5
EXIT_WEB_CRASH = 6

#: How often the render subprocess may die before the kiosk stops trying to
#: reload it in-process and exits for a supervised restart. A watchdog SIGABRT
#: under software GL (llvmpipe) is the concrete failure this counts; the front
#: end now only animates while playing, so a storm this deep is a real fault,
#: not the spectrum, and systemd Restart=on-failure should take over.
WEB_CRASH_STRIKE_LIMIT = 8

#: Seconds an *active* window tolerates silence from the injected probe
#: (probe_tick sends the combined keepalive/focus probe every 2s; a live page
#: answers every tick).
#: Silence that long while the window is focused means the web process is
#: hung, not merely throttled — reload it in-process instead of showing a
#: frozen frame until somebody closes the window by hand (10-11 实测：点播放
#: 后页挂起，UI 进程活着、探针线静默、launcher 只见 rc=0).
PROBE_HANG_SECONDS = 15.0

_EXIT_REASONS: Mapping[int, str] = types.MappingProxyType(
    {
        EXIT_UNAVAILABLE: 'PyGObject or the Gtk/WebKit typelibs are missing in the child',
        EXIT_NO_DISPLAY: 'no usable display (neither WAYLAND_DISPLAY nor DISPLAY)',
        EXIT_RUNTIME: 'the GTK/WebKit runtime failed',
        EXIT_WEB_CRASH: 'the web process crashed repeatedly and in-process reload gave up',
    }
)

#: apt packages a working webview-webkitgtk needs (diagnostics only).
_REQUIRED_PACKAGES = 'python3-gi gir1.2-gtk-4.0 gir1.2-webkit-6.0 libwebkitgtk-6.0-4'

#: URL schemes the kiosk will load. A local panel is plain HTTP on loopback;
#: HTTPS is allowed so an operator can point L3 at the TLS listener instead.
ALLOWED_URL_SCHEMES: frozenset[str] = frozenset({'http', 'https'})

#: Hostnames treated as local, for a warning only.
_LOOPBACK_HOSTS: frozenset[str] = frozenset({'localhost', '127.0.0.1', '::1'})


# ---------------------------------------------------------------------------
# Capability probe
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class WebKitGtkAvailability:
    '''Import-level answer to one question: can this machine draw a kiosk?

    The probe never raises. A missing binding is a deployment fact, and the
    whole point is that edesk still boots without it: L1 keeps serving L4
    remote browsers, the local screen simply stays dark, and the mock backends
    keep the diagnostics endpoint honest.
    '''

    #: True only when gi, Gtk 4.0 and WebKit 6.0 all resolve.
    available: bool
    #: Human readable reason, fit for a log line or RendererHealth.last_error.
    reason: str = ''
    gi_version: str = ''
    gtk_version: str = ''
    webkit_version: str = ''
    #: Namespaces that failed to resolve, e.g. (Gtk-4.0, WebKit-6.0).
    missing: tuple[str, ...] = ()
    #: WAYLAND_DISPLAY=... or DISPLAY=... when a display is reachable.
    display: str = ''

    @property
    def runnable(self) -> bool:
        '''Bindings present *and* a display to draw on.'''
        return self.available and bool(self.display)

    def describe(self) -> str:
        '''One-line summary for logs and the diagnostics endpoint.'''
        if not self.available:
            return self.reason or (BACKEND_NAME + ' unavailable')
        gi_version = self.gi_version or 'unknown'
        gtk = self.gtk_version or 'unknown'
        webkit = self.webkit_version or 'unknown'
        return (
            f'{BACKEND_NAME} available '
            f'(gi {gi_version}, Gtk {gtk}, WebKit {webkit})'
        )


_PROBE_CACHE: WebKitGtkAvailability | None = None


def clear_probe_cache() -> None:
    '''Drop the memoised probe result.

    Used by tests, and by an operator who installed the typelibs without
    restarting the service.
    '''
    global _PROBE_CACHE
    _PROBE_CACHE = None


def _display_from(environ: Mapping[str, str]) -> str:
    '''WAYLAND_DISPLAY wins over DISPLAY; an empty string means headless.'''
    for key in ('WAYLAND_DISPLAY', 'DISPLAY'):
        value = environ.get(key)
        if value:
            return f'{key}={value}'
    return ''


def _version_triplet(module: Any) -> str:
    '''A 2.52.6-style version, or an empty string when the getters are absent.'''
    parts: list[str] = []
    for getter in ('get_major_version', 'get_minor_version', 'get_micro_version'):
        fn = getattr(module, getter, None)
        if not callable(fn):
            return ''
        try:
            parts.append(str(fn()))
        except Exception:
            return ''
    return '.'.join(parts)


def _probe_imports() -> WebKitGtkAvailability:
    '''Import gi and the two typelibs. Every gi import in this module lives here.

    Catches everything the introspection binding can throw: ImportError when
    PyGObject is absent, ValueError from gi.require_version when the namespace
    is not installed (the exact failure measured on the WSL baseline:
    Namespace WebKit not available), and OSError / AttributeError from a broken
    or version-mismatched typelib.
    '''
    try:
        import gi  # deliberately lazy: PyGObject is an optional system package
    except Exception as exc:
        return WebKitGtkAvailability(
            available=False,
            missing=('gi',),
            reason=(
                f'PyGObject is not importable ({type(exc).__name__}: {exc}); '
                f'apt install {_REQUIRED_PACKAGES} to enable the local screen'
            ),
        )

    gi_version = str(getattr(gi, '__version__', '') or '')
    missing: list[str] = []
    failures: list[str] = []
    loaded: dict[str, Any] = {}

    for namespace, version in (
        ('Gtk', GTK_TYPELIB_VERSION),
        ('WebKit', WEBKIT_TYPELIB_VERSION),
    ):
        try:
            require = getattr(gi, 'require_version', None)
            if callable(require):
                require(namespace, version)
            loaded[namespace] = importlib.import_module(f'gi.repository.{namespace}')
        except Exception as exc:
            missing.append(f'{namespace}-{version}')
            failures.append(f'{namespace} {version}: {type(exc).__name__}: {exc}')

    if missing:
        joined = ', '.join(missing)
        detail = '; '.join(failures)
        return WebKitGtkAvailability(
            available=False,
            gi_version=gi_version,
            missing=tuple(missing),
            reason=(
                f'typelib(s) {joined} not available ({detail}); '
                f'apt install {_REQUIRED_PACKAGES}'
            ),
        )

    return WebKitGtkAvailability(
        available=True,
        reason='WebKitGTK 6.0 typelibs loaded',
        gi_version=gi_version,
        gtk_version=_version_triplet(loaded['Gtk']),
        webkit_version=_version_triplet(loaded['WebKit']),
    )


def probe_webkitgtk(
    *, environ: Mapping[str, str] | None = None, use_cache: bool = True
) -> WebKitGtkAvailability:
    '''Probe this machine, memoised because loading typelibs is not cheap.

    Passing an explicit environ forces a fresh probe (tests use it); without it the
    result is cached process-wide, since installed typelibs do not appear or
    disappear while the service runs.
    '''
    global _PROBE_CACHE
    env = os.environ if environ is None else environ
    display = _display_from(env)

    if environ is None and use_cache:
        cached = _PROBE_CACHE
        if cached is not None:
            if cached.display == display:
                return cached
            return replace(cached, display=display)

    result = replace(_probe_imports(), display=display)
    if environ is None and use_cache:
        _PROBE_CACHE = result
    return result


# ---------------------------------------------------------------------------
# Names, URLs and the sandbox decision
# ---------------------------------------------------------------------------


def canonicalise_renderer_backend(name: str) -> str:
    '''Map a configured backend name onto its canonical spelling.

    auto / none / native-lvgl pass through unchanged. The WPE-era spellings
    (webview-cog, cog, wpe, wpewebkit) resolve to BACKEND_NAME together with a
    warning that explains the rename, because resolute removed the WPE chain and
    v1 has no cog implementation to offer -- the old name is a placeholder, not
    a second code path. Anything else is an operator typo and worth a ValueError.
    '''
    if not isinstance(name, str):
        raise TypeError(
            f'renderer backend name must be a string, got {type(name).__name__}'
        )
    key = name.strip().lower()
    if not key:
        return 'auto'
    canonical = LEGACY_BACKEND_ALIASES.get(key)
    if canonical is not None:
        if canonical != key:
            log.warning(
                'renderer backend %r is a legacy name: Ubuntu 26.04 (resolute) '
                'removed the whole WPE chain (cog, libwpewebkit, wpebackend-fdo '
                'and wpebackend-rdk) and v1 does not implement cog, so it maps '
                'to %r',
                name,
                canonical,
            )
        return canonical
    if key in RENDERER_BACKEND_NAMES:
        return key
    known = ', '.join(sorted(RENDERER_BACKEND_NAMES | set(LEGACY_BACKEND_ALIASES)))
    raise ValueError(f'unknown renderer backend {name!r}; known names: {known}')


def origin_of(url: str) -> str:
    '''Return scheme://host:port with the default port of the scheme made
    explicit.

    The kiosk policy compares against an origin rather than a URL prefix, so a
    path or a query string cannot be used to smuggle a navigation through.
    '''
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or '').lower()
    if not host:
        raise ValueError(f'cannot derive an origin from {url!r}: no host')
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError(f'invalid port in {url!r}: {exc}') from exc
    if port is None:
        port = 443 if parts.scheme == 'https' else 80
    return f'{parts.scheme}://{host}:{port}'


def is_loopback_url(url: str) -> bool:
    '''Whether the URL points at this machine.

    Used for a warning only: a kiosk that loads a remote host is not an L3 local
    screen any more, but refusing outright would block a legitimate dev setup.
    '''
    try:
        host = (urllib.parse.urlsplit(url).hostname or '').lower()
    except ValueError:
        return False
    return host in _LOOPBACK_HOSTS or host.startswith('127.')


def _validate_url(url: object) -> str:
    '''Reject non-strings, empty strings and non-HTTP(S) schemes loudly.

    A renderer that silently loads nothing is a black screen nobody can explain;
    an operator typo should surface as a message naming the mistake.
    '''
    if not isinstance(url, str):
        raise TypeError(f'renderer url must be a string, got {type(url).__name__}')
    target = url.strip()
    if not target:
        raise ValueError('renderer url must not be empty')
    parts = urllib.parse.urlsplit(target)
    if parts.scheme not in ALLOWED_URL_SCHEMES:
        scheme = parts.scheme or 'no scheme'
        allowed = ', '.join(sorted(ALLOWED_URL_SCHEMES))
        raise ValueError(
            f'renderer url must use one of {allowed}, got {scheme!r} in {target!r}'
        )
    if not parts.hostname:
        raise ValueError(f'renderer url has no host: {target!r}')
    return target


def resolve_sandbox_disabled(
    *, override: bool | None = None, environ: Mapping[str, str] | None = None
) -> tuple[bool, str]:
    '''Decide whether the WebKitGTK sandbox must be turned off, and say why.

    Priority: an explicit override (configuration or code) beats the
    environment, which beats the default -- sandbox ON, because that is what
    WebKitGTK does anyway and edesk has no business weakening it silently.

    The variable is honoured with the exact spelling WebKitGTK itself uses
    (SANDBOX_ENV_VAR), so an operator can set it in the systemd unit and get the
    same behaviour whether or not edesk passes it down. An unparsable value
    raises ValueError on purpose: a typo that silently leaves the sandbox
    enabled shows up later as an unexplainable renderer crash on a board nobody
    can look at, which is worse than a start-up error.

    When to enable it (deploy-time, measured, never guessed):
    run sysctl kernel.apparmor_restrict_unprivileged_userns on the real board.
    If it reads 1 and AppArmor denies bubblewrap an unprivileged user namespace,
    the WebKit web process cannot start at all and this switch is the pragmatic
    answer. Until that has been measured on the target hardware the default
    stays sandbox-on, and using the switch logs a warning naming the risk.
    '''
    if override is not None:
        if not isinstance(override, bool):
            raise TypeError(
                f'disable_sandbox must be a bool or None, got {type(override).__name__}'
            )
        return override, f'explicit override disable_sandbox={override}'

    env = os.environ if environ is None else environ
    raw = env.get(SANDBOX_ENV_VAR)
    if raw is None:
        return False, 'sandbox left enabled (WebKitGTK default, bubblewrap)'
    value = str(raw).strip().lower()
    if value in _TRUTHY:
        return True, f'{SANDBOX_ENV_VAR}={raw}'
    if value in _FALSY:
        return False, f'{SANDBOX_ENV_VAR}={raw}'
    allowed = ', '.join(sorted(_TRUTHY | _FALSY))
    raise ValueError(f'{SANDBOX_ENV_VAR} must be one of {allowed}, got {raw!r}')


def prefer_cairo_under_software_gl(env: MutableMapping[str, str]) -> bool:
    '''Point GTK at cairo and WebKit at CPU paint, and drop accelerated compositing,
    when GL is llvmpipe.

    LIBGL_ALWAYS_SOFTWARE=1 is how the WSL/no-GPU stack gets WebKitGTK to paint
    at all. It also means GTK's gl renderer spends its start-up loading Mesa's
    LLVM JIT and the Vulkan software driver for a compositing path that can
    never reach a GPU. Measured on WSL, same 1280x800 window: the kiosk UI
    process drops from 234 MB to 121 MB of PSS and the pixels stay the same.

    WEBKIT_DISABLE_COMPOSITING_MODE=1 is what actually stops the crash. Under
    software GL the accelerated-compositing layer hands raster work to a worker
    thread that blocks on a GL fence no GPU will ever signal; when the web
    process's main run loop waits on it past the timeout, WebKit's own watchdog
    sends SIGABRT to the whole web process (confirmed via dmesg, signal 6 on
    WatchDogQueue, 8 strikes). Losing the web process is exactly the "it hangs
    and then audio dies" the user reports. Painting on the main thread instead
    has no cross-thread GL dependency to stall, so the watchdog has nothing to
    fire on. WEBKIT_SKIA_ENABLE_CPU_RENDERING=1 keeps Skia off its GPU thread
    pool for the same reason and is cheaper memory, so both go together.

    An explicit GSK_RENDERER in the environment always wins, and a machine with
    real GL is left completely alone.
    '''
    if env.get('LIBGL_ALWAYS_SOFTWARE') != '1':
        return False
    changed = False
    if not env.get('GSK_RENDERER'):
        env['GSK_RENDERER'] = 'cairo'
        changed = True
    if not env.get('WEBKIT_DISABLE_COMPOSITING_MODE'):
        env['WEBKIT_DISABLE_COMPOSITING_MODE'] = '1'
        changed = True
    if not env.get('WEBKIT_SKIA_ENABLE_CPU_RENDERING'):
        env['WEBKIT_SKIA_ENABLE_CPU_RENDERING'] = '1'
        changed = True
    return changed


def force_accelerated_compositing(env: MutableMapping[str, str]) -> bool:
    '''Opt the kiosk into GPU compositing unless an explicit switch opted out.

    WEBKIT_FORCE_COMPOSITING_MODE=1 is WebKitGTK's documented "accelerated
    compositing always on" switch. It is applied by default here so launch
    paths that bypass systemd (the README's manual command, launcher scripts)
    get the same GPU path as the unit. Two things stay untouched: a
    WEBKIT_DISABLE_COMPOSITING_MODE other than "0" (the llvmpipe fallback set
    by prefer_cairo_under_software_gl, or a low-memory board's drop-in),
    because WebKit's HardwareAccelerationManager checks that veto first and
    software compositing is deliberate there; and any explicit
    WEBKIT_FORCE_COMPOSITING_MODE, so an operator can still set it to 0.
    '''
    disabled = env.get('WEBKIT_DISABLE_COMPOSITING_MODE')
    if disabled not in (None, '', '0'):
        return False
    if 'WEBKIT_FORCE_COMPOSITING_MODE' in env:
        return False
    env['WEBKIT_FORCE_COMPOSITING_MODE'] = '1'
    return True


#: WebKitGTK 6.0 ships its own resident memory governor for the web process; these
#: are the dial positions, not a poller of our own (a helper process would cost
#: memory to save memory). WebKit polls the web process every poll_interval seconds
#: and prunes its resource caches as the process crosses each fraction of the
#: limit. WebKit's own default limit is 3072 MB, which a 512 MB machine never
#: reaches, so out of the box the governor exists but never fires.
WEB_MEMORY_LIMIT_MB = 512
#: 5s: the watchdog fires after ~60s of thread stall. At 30s (the old default),
#: a growth spike from 140→435 MB happened between two polls and was never
#: caught. 5s gives the governor 12 chances to prune before the watchdog strikes.
WEB_MEMORY_POLL_SECONDS = 5.0
#: Prune starts at 205 MB (0.4×512) and goes aggressive at 307 MB (0.6×512).
#: The page's cold working set is ~120 MB; growth beyond 200 MB is cache
#: accumulation that the prune can reclaim without hurting the visible content.
WEB_MEMORY_CONSERVATIVE = 0.4
WEB_MEMORY_STRICT = 0.6


def build_memory_pressure_settings(webkit: Any) -> Any:
    '''The web process's resident memory governor, or None if this build lacks it.

    Deliberately does NOT touch kill_threshold: WebKit leaves it at 0 (disabled),
    and a governor that kills the web process is the crash the user would see.
    Pruning caches is the whole ask.

    Individual setters are probed rather than assumed, so a WebKit build that
    renames one still gets the rest of the dial.
    '''
    factory = getattr(webkit, 'MemoryPressureSettings', None)
    if factory is None:
        return None
    try:
        settings = factory()
    except Exception as exc:
        log.info('MemoryPressureSettings unavailable: %s: %s', type(exc).__name__, exc)
        return None

    dial = (
        ('set_memory_limit', WEB_MEMORY_LIMIT_MB),
        ('set_poll_interval', WEB_MEMORY_POLL_SECONDS),
        ('set_strict_threshold', WEB_MEMORY_STRICT),
        ('set_conservative_threshold', WEB_MEMORY_CONSERVATIVE),
    )
    for name, value in dial:
        setter = getattr(settings, name, None)
        if not callable(setter):
            continue
        try:
            setter(value)
        except Exception as exc:
            log.info('memory governor: %s refused %r (%s)', name, value, type(exc).__name__)
    return settings


def _src_root() -> str:
    '''The src directory of the checkout, prepended to the child PYTHONPATH.

    edesk runs straight from the source tree (no build backend, no editable
    install), so the child invocation python3 -m edesk.backends... only
    resolves when src is on the path. Deriving it from this file keeps hardcoded
    prefixes out of the code.
    '''
    return str(Path(__file__).resolve().parents[2])


def build_child_argv(
    *,
    url: str,
    python_executable: str = '',
    child_module: str = CHILD_MODULE,
    fullscreen: bool = True,
    width: int = 0,
    height: int = 0,
    lock_fullscreen: bool = False,
    allowed_origin: str = '',
    disable_sandbox: bool = False,
    retry_seconds: float = 3.0,
) -> list[str]:
    '''The exact child command line. Pure, so tests can pin the contract.'''
    executable = python_executable or sys.executable or 'python3'
    argv = [executable, '-m', child_module, '--url', url]
    if allowed_origin:
        argv += ['--allowed-origin', allowed_origin]
    if not fullscreen:
        argv.append('--no-fullscreen')
    if lock_fullscreen:
        argv.append('--lock-fullscreen')
    if width > 0:
        argv += ['--width', str(int(width))]
    if height > 0:
        argv += ['--height', str(int(height))]
    if disable_sandbox:
        argv.append('--disable-sandbox')
    if retry_seconds > 0:
        argv += ['--retry-seconds', f'{float(retry_seconds):g}']
    return argv


# ---------------------------------------------------------------------------
# Parent half: the RendererBackend implementation
# ---------------------------------------------------------------------------


class WebKitGtkRendererBackend(RendererBackend):
    '''Drives a child process that hosts exactly one URL in a WebKitGTK window.

    Everything about this machine is probed, never assumed. When PyGObject or
    the typelibs are missing the backend reports no renderer capability, refuses
    to spawn, and explains itself in the log, so L1 can carry on with the mock
    backend and the panel still serves remote browsers over L4.

    Construction takes only keyword arguments and every collaborator that talks
    to the outside world is injectable (clock, environment, probe result, spawn
    and signal functions). That is what makes the whole lifecycle testable on a
    machine that has no GTK at all -- which is the situation on the development
    baseline, where python3-gi is installed but the Gtk and WebKit typelibs are
    not.
    '''

    CAPABILITIES: ClassVar[frozenset[str]] = RENDERER_NAMES

    def __init__(
        self,
        *,
        time_fn: Callable[[], float] = time.time,
        monotonic_fn: Callable[[], float] = time.monotonic,
        environ: Mapping[str, str] | None = None,
        availability: WebKitGtkAvailability | None = None,
        disable_sandbox: bool | None = None,
        fullscreen: bool = True,
        lock_fullscreen: bool = False,
        width: int = 0,
        height: int = 0,
        retry_seconds: float = 3.0,
        python_executable: str = '',
        child_module: str = CHILD_MODULE,
        stop_timeout_seconds: float = 3.0,
        poll_interval_seconds: float = 0.05,
        spawn_fn: Callable[[Sequence[str], Mapping[str, str]], Any] | None = None,
        poll_fn: Callable[[Any], int | None] | None = None,
        signal_fn: Callable[[Any, int], None] | None = None,
    ) -> None:
        if width < 0 or height < 0:
            raise ValueError(
                'width and height must be >= 0 (0 means let the display decide)'
            )
        if stop_timeout_seconds <= 0.0:
            raise ValueError('stop_timeout_seconds must be > 0')
        if poll_interval_seconds <= 0.0:
            raise ValueError('poll_interval_seconds must be > 0')
        if not isinstance(fullscreen, bool) or not isinstance(lock_fullscreen, bool):
            raise TypeError('fullscreen and lock_fullscreen must be booleans')
        if disable_sandbox is not None and not isinstance(disable_sandbox, bool):
            raise TypeError('disable_sandbox must be a bool or None')

        self._time_fn = time_fn
        self._monotonic_fn = monotonic_fn
        self._environ = environ
        self._availability_override = availability
        self._disable_sandbox = disable_sandbox
        self._fullscreen = fullscreen
        self._lock_fullscreen = lock_fullscreen
        self._width = int(width)
        self._height = int(height)
        self._retry_seconds = float(retry_seconds)
        self._python_executable = python_executable
        self._child_module = child_module
        self._stop_timeout = float(stop_timeout_seconds)
        self._poll_interval = float(poll_interval_seconds)
        self._spawn_fn = spawn_fn
        self._poll_fn = poll_fn
        self._signal_fn = signal_fn

        self._handle: Any = None
        self._pid: int | None = None
        self._url: str | None = None
        self._restart_count = 0
        self._launch_count = 0
        self._last_error: str | None = None
        self._sandbox_reason = ''
        self._closed = False

    # -- capability probing ------------------------------------------------

    def availability(self) -> WebKitGtkAvailability:
        '''The probe result this backend acts on (overridable for tests).'''
        if self._availability_override is not None:
            return self._availability_override
        return probe_webkitgtk(environ=self._environ)

    def capabilities(self) -> set[str]:
        '''The renderer capability when a WebView could actually be drawn.

        Dropping the capability is how L1 learns to stay on the mock path: no
        exception, no half-initialised window, no black screen nobody explains.
        '''
        if self.availability().available:
            return set(self.CAPABILITIES)
        return set()

    # -- lifecycle ---------------------------------------------------------

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError('WebKitGtkRendererBackend is closed')

    async def launch(self, url: str, env: dict[str, str]) -> None:
        '''Start the kiosk child pointing at url.

        Degrades instead of raising when this machine cannot host a WebView: the
        caller keeps running and the diagnostics endpoint can still explain the
        dark screen through health().
        '''
        self._ensure_open()
        target = _validate_url(url)
        extra = self._coerce_env(env)

        availability = self.availability()
        if not availability.available:
            self._last_error = availability.reason
            log.warning(
                '%s unavailable: the local screen stays dark and L1 keeps running '
                'on the mock backend path. Reason: %s',
                BACKEND_NAME,
                availability.reason,
            )
            return

        child_env = self._build_child_env(extra)
        display = _display_from(child_env)
        if not display:
            self._last_error = (
                'no display to draw on: neither WAYLAND_DISPLAY nor DISPLAY is set '
                'in the service environment or in [renderer].extra_env'
            )
            log.warning('%s not started: %s', BACKEND_NAME, self._last_error)
            return

        if not is_loopback_url(target):
            log.warning(
                'kiosk url %s is not loopback; L3 is meant to load the local L1 '
                'listener, e.g. http://127.0.0.1:8080/',
                target,
            )

        if self._handle is not None and self._poll() is None:
            if self._url == target:
                log.debug(
                    '%s already running (pid=%s) for %s', BACKEND_NAME, self._pid, target
                )
                return
            log.info('%s url changed to %s, restarting the kiosk child',
                     BACKEND_NAME, target)
            await self.stop()

        sandbox_disabled = resolve_sandbox_disabled(
            override=self._disable_sandbox, environ=child_env
        )[0]
        argv = build_child_argv(
            url=target,
            python_executable=self._python_executable,
            child_module=self._child_module,
            fullscreen=self._fullscreen,
            width=self._width,
            height=self._height,
            lock_fullscreen=self._lock_fullscreen,
            allowed_origin=origin_of(target),
            disable_sandbox=sandbox_disabled,
            retry_seconds=self._retry_seconds,
        )

        try:
            handle = self._spawn(argv, child_env)
        except Exception as exc:
            self._last_error = f'cannot start {BACKEND_NAME}: {type(exc).__name__}: {exc}'
            log.error('%s', self._last_error)
            return

        self._handle = handle
        self._pid = _pid_of(handle)
        if self._launch_count:
            self._restart_count += 1
        self._launch_count += 1
        self._url = target
        self._last_error = None
        log.info(
            '%s started: pid=%s url=%s display=%s sandbox=%s',
            BACKEND_NAME,
            self._pid,
            target,
            display,
            'disabled' if sandbox_disabled else 'enabled',
        )
        if sandbox_disabled:
            log.warning(
                'WebKitGTK sandbox DISABLED (%s): a compromised web process now '
                'runs with the privileges of the service user. Measure '
                'sysctl kernel.apparmor_restrict_unprivileged_userns on this '
                'board and re-enable the sandbox as soon as bubblewrap works.',
                self._sandbox_reason,
            )

    async def stop(self) -> None:
        '''Stop the child. Idempotent, and safe when nothing is running.

        SIGTERM first so the child can quit its GTK main loop cleanly, SIGKILL
        after stop_timeout_seconds. Signals go to the whole process group:
        WebKitGTK spawns web and extension processes of its own, and an orphaned
        one would keep the display and the memory it holds.
        '''
        handle = self._handle
        if handle is None:
            self._url = None
            self._pid = None
            return

        code = self._poll()
        if code is None:
            self._signal(signal.SIGTERM)
            deadline = self._monotonic_fn() + self._stop_timeout
            while code is None and self._monotonic_fn() < deadline:
                await asyncio.sleep(self._poll_interval)
                code = self._poll()
            if code is None:
                log.warning(
                    '%s (pid=%s) ignored SIGTERM for %.1fs, sending SIGKILL',
                    BACKEND_NAME,
                    self._pid,
                    self._stop_timeout,
                )
                self._signal(signal.SIGKILL)
                attempts = 0
                while code is None and attempts < 40:
                    await asyncio.sleep(self._poll_interval)
                    code = self._poll()
                    attempts += 1

        self._handle = None
        self._pid = None
        self._url = None
        if code:
            self._last_error = _exit_message(code)
            log.warning('%s stopped with %s', BACKEND_NAME, self._last_error)
        else:
            log.info('%s stopped', BACKEND_NAME)

    async def health(self) -> RendererHealth:
        '''Liveness for the watchdog: is the child still there?

        A child that died between two checks is reaped here (poll performs the
        waitpid), so a crashed kiosk cannot leave a zombie behind and its exit
        code ends up in RendererHealth.last_error.
        '''
        self._ensure_open()
        alive = False
        if self._handle is not None:
            code = self._poll()
            if code is None:
                alive = True
            else:
                self._handle = None
                self._pid = None
                self._last_error = _exit_message(code) if code else None
                if code:
                    log.warning(
                        '%s child exited on its own: %s', BACKEND_NAME, self._last_error
                    )

        last_error = self._last_error
        if last_error is None:
            availability = self.availability()
            if not availability.available:
                last_error = availability.reason
        return RendererHealth(
            alive=alive,
            backend=BACKEND_NAME,
            url=self._url,
            pid=self._pid,
            checked_at=self._time_fn(),
            restart_count=self._restart_count,
            last_error=last_error,
        )

    async def close(self) -> None:
        '''Stop the child and refuse further work (uniform backend contract).'''
        await self.stop()
        self._closed = True

    # -- read-only views for L1 and for tests -----------------------------

    @property
    def pid(self) -> int | None:
        '''PID of the kiosk child, or None when it is not running.'''
        return self._pid

    @property
    def url(self) -> str | None:
        '''URL the running child was started with.'''
        return self._url

    @property
    def restart_count(self) -> int:
        '''How often the child was started again after the first launch.'''
        return self._restart_count

    @property
    def last_error(self) -> str | None:
        '''The most recent reason the local screen is not up.'''
        return self._last_error

    # -- internals --------------------------------------------------------

    @staticmethod
    def _coerce_env(env: Mapping[str, str] | None) -> dict[str, str]:
        '''Validate the environment mapping coming from configuration.

        A non-string value would reach the child as a TypeError inside
        subprocess, far away from the operator mistake that caused it.
        '''
        if env is None:
            return {}
        if not isinstance(env, Mapping):
            raise TypeError(f'renderer env must be a mapping, got {type(env).__name__}')
        result: dict[str, str] = {}
        for key, value in env.items():
            if not isinstance(key, str):
                raise TypeError(
                    f'renderer env keys must be strings, got {type(key).__name__}'
                )
            if not isinstance(value, str):
                raise TypeError(
                    f'renderer env value for {key!r} must be a string, '
                    f'got {type(value).__name__}'
                )
            result[key] = value
        return result

    def _build_child_env(self, extra_env: Mapping[str, str]) -> dict[str, str]:
        '''Process environment + [renderer].extra_env + the additions of L3.'''
        base = os.environ if self._environ is None else self._environ
        env = {str(key): str(value) for key, value in base.items()}
        env.update(extra_env)

        src = _src_root()
        if src:
            parts = [part for part in env.get('PYTHONPATH', '').split(os.pathsep) if part]
            if src not in parts:
                parts.insert(0, src)
            env['PYTHONPATH'] = os.pathsep.join(parts)

        disabled, reason = resolve_sandbox_disabled(
            override=self._disable_sandbox, environ=env
        )
        self._sandbox_reason = reason
        if disabled:
            env[SANDBOX_ENV_VAR] = '1'
        else:
            # An explicit False must win over a stray value in the environment,
            # or the child would run without a sandbox anyway and the log would
            # claim the opposite.
            env.pop(SANDBOX_ENV_VAR, None)
        prefer_cairo_under_software_gl(env)
        force_accelerated_compositing(env)
        return env

    def _spawn(self, argv: Sequence[str], env: Mapping[str, str]) -> Any:
        if self._spawn_fn is not None:
            return self._spawn_fn(argv, env)
        return subprocess.Popen(
            list(argv),
            env=dict(env),
            stdin=subprocess.DEVNULL,
            # stderr stays attached so the child logs land in the service
            # journal; stdout carries nothing by construction.
            stdout=subprocess.DEVNULL,
            # Own process group, so killpg reaches the WebKit helper processes.
            start_new_session=True,
            close_fds=True,
        )

    def _poll(self) -> int | None:
        '''Exit code of the child, or None while it is still running.'''
        if self._handle is None:
            return None
        if self._poll_fn is not None:
            return self._poll_fn(self._handle)
        poll = getattr(self._handle, 'poll', None)
        if callable(poll):
            return poll()
        return None

    def _signal(self, signum: int) -> None:
        '''Send a signal to the child process group, never raising.'''
        handle = self._handle
        if handle is None:
            return
        if self._signal_fn is not None:
            self._signal_fn(handle, signum)
            return
        pid = self._pid
        try:
            if pid:
                os.killpg(os.getpgid(pid), signum)
                return
        except OSError:
            pass  # not a group leader any more, or already gone: fall through
        send = getattr(handle, 'send_signal', None)
        if callable(send):
            try:
                send(signum)
            except OSError:
                pass
            return
        if pid:
            try:
                os.kill(pid, signum)
            except OSError:
                pass


def _pid_of(handle: Any) -> int | None:
    '''A spawned handle is either a Popen or, in tests, a bare pid.'''
    if isinstance(handle, int):
        return handle
    pid = getattr(handle, 'pid', None)
    return int(pid) if pid is not None else None


def _exit_message(code: int) -> str:
    '''Turn an exit status into something an operator can act on.'''
    if code < 0:
        return f'renderer process was killed by signal {-code}'
    return _EXIT_REASONS.get(code, f'renderer process exited with code {code}')


# ---------------------------------------------------------------------------
# Child half: the kiosk window
# ---------------------------------------------------------------------------

#: Modifier names used by BLOCKED_SHORTCUTS mapped to the GdkModifierType
#: spellings to try. GDK 4 renamed MOD1 to ALT and MOD4 to SUPER while older
#: bindings still carry the numeric names, so both spellings are attempted and
#: an unresolved one simply drops that combo instead of guessing a bitmask.
_MODIFIER_CANDIDATES: Mapping[str, tuple[str, ...]] = types.MappingProxyType(
    {
        'SHIFT': ('SHIFT_MASK',),
        'CONTROL': ('CONTROL_MASK',),
        'ALT': ('ALT_MASK', 'MOD1_MASK'),
        'SUPER': ('SUPER_MASK', 'MOD4_MASK'),
    }
)

#: Key combos the kiosk swallows, as (GDK key name, modifier names).
#:
#: The list is deliberately short. WebKitGTK has no browser chrome, so nothing
#: here fights a built-in binding; the point is that a page-level handler, a
#: keyboard carrying browser keys, or a stray gesture cannot reload, zoom, open
#: a developer tool or walk the history of a panel that is supposed to show
#: exactly one origin. Combos the front end may legitimately need
#: (Ctrl+C/V/X/A, Ctrl+F for in-page search, Ctrl+S, Ctrl+K) are NOT listed, and
#: Escape is only swallowed when --lock-fullscreen is passed: trapping an
#: operator in fullscreen with no way out is worse than a kiosk that can be left.
BLOCKED_SHORTCUTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ('F5', ()),                   # reload
    ('F11', ()),                  # fullscreen toggle
    ('F12', ()),                  # inspector
    ('r', ('CONTROL',)),          # reload
    ('r', ('CONTROL', 'SHIFT')),  # reload ignoring the cache
    ('i', ('CONTROL', 'SHIFT')),  # inspector
    ('j', ('CONTROL', 'SHIFT')),  # console
    ('c', ('CONTROL', 'SHIFT')),  # inspect element
    ('u', ('CONTROL',)),          # view source
    ('w', ('CONTROL',)),          # close window
    # Ctrl+T is NOT swallowed since 2026-11-15: the desktop shell binds it to
    # "raise the terminal window" (desktop.js onHotkey), and a kiosk with one
    # webview has no tab strip to open. 'n' below stays because a second window
    # really would put a second origin on screen.
    ('n', ('CONTROL',)),          # new window
    ('q', ('CONTROL',)),          # quit
    ('plus', ('CONTROL',)),       # zoom in
    ('KP_Add', ('CONTROL',)),
    ('minus', ('CONTROL',)),      # zoom out
    ('KP_Subtract', ('CONTROL',)),
    ('equal', ('CONTROL',)),
    ('0', ('CONTROL',)),          # reset zoom
    ('Left', ('ALT',)),           # history back
    ('Right', ('ALT',)),          # history forward
    ('Print', ()),                # screenshot
)

#: Extra combos that only apply when the kiosk must not be escapable.
FULLSCREEN_LOCK_SHORTCUTS: tuple[tuple[str, tuple[str, ...]], ...] = (('Escape', ()),)


def _modifier_value(gdk: Any, candidate: str) -> int | None:
    '''One GdkModifierType bit, or None when this binding does not define it.'''
    enum = getattr(gdk, 'ModifierType', None)
    value = getattr(enum, candidate, None) if enum is not None else None
    if value is None:
        value = getattr(gdk, 'GDK_' + candidate, None)
    return None if value is None else int(value)


def _combo_mask(gdk: Any, names: Sequence[str]) -> int | None:
    '''The bitmask of a modifier combination, or None if any part is unknown.'''
    mask = 0
    for name in names:
        resolved: int | None = None
        for candidate in _MODIFIER_CANDIDATES[name]:
            resolved = _modifier_value(gdk, candidate)
            if resolved is not None:
                break
        if resolved is None:
            return None
        mask |= resolved
    return mask


def _relevant_modifier_mask(gdk: Any) -> int:
    '''Every modifier bit worth comparing, so NumLock and CapsLock do not
    change whether a blocked combo is recognised.'''
    mask = 0
    for candidates in _MODIFIER_CANDIDATES.values():
        for candidate in candidates:
            value = _modifier_value(gdk, candidate)
            if value is not None:
                mask |= value
    return mask


def resolve_blocked_combos(
    gdk: Any, *, lock_fullscreen: bool = False
) -> tuple[tuple[int, int], ...]:
    '''Turn BLOCKED_SHORTCUTS into (keyval, mask) pairs for this Gdk binding.'''
    table = BLOCKED_SHORTCUTS
    if lock_fullscreen:
        table = table + FULLSCREEN_LOCK_SHORTCUTS
    combos: list[tuple[int, int]] = []
    for name, modifiers in table:
        keyval = getattr(gdk, 'KEY_' + name, None)
        if keyval is None:
            log.debug('shortcut %s is unknown to this Gdk binding, not blocked', name)
            continue
        mask = _combo_mask(gdk, modifiers)
        if mask is None:
            log.debug('modifiers of shortcut %s unresolved, not blocked', name)
            continue
        combos.append((int(keyval), mask))
    return tuple(combos)


def shortcut_matches(
    keyval: int, state: int, combos: Sequence[tuple[int, int]], relevant_mask: int
) -> bool:
    '''Pure predicate over integers, so the table is testable headless.'''
    masked = int(state) & int(relevant_mask)
    return any(int(keyval) == key and masked == mask for key, mask in combos)


@dataclass(slots=True)
class _Bindings:
    '''The GIR namespaces the child needs, loaded in exactly one place.'''

    gtk: Any
    gdk: Any
    webkit: Any
    glib: Any


def _load_bindings() -> _Bindings:
    '''Import gi and the typelibs from inside the child process.

    Lazy by construction: module scope never imports gi, so importing this
    module on a board without PyGObject stays harmless. Whatever the binding
    raises propagates to run_kiosk_window(), which turns it into
    EXIT_UNAVAILABLE.
    '''
    import gi

    gi.require_version('Gtk', GTK_TYPELIB_VERSION)
    gi.require_version('WebKit', WEBKIT_TYPELIB_VERSION)
    from gi.repository import GLib, Gdk, Gtk, WebKit

    return _Bindings(gtk=Gtk, gdk=Gdk, webkit=WebKit, glib=GLib)


def _try_set(target: Any, name: str, value: Any) -> bool:
    '''Set one GObject property, tolerating a binding that does not have it.

    Settings differ between WebKit releases; a property that vanished must not
    take the whole kiosk down with it.
    '''
    setter = getattr(target, 'set_property', None)
    if not callable(setter):
        return False
    try:
        setter(name, value)
        return True
    except Exception as exc:
        log.debug('property %s not applied: %s: %s', name, type(exc).__name__, exc)
        return False


def _build_settings(webkit: Any) -> Any:
    '''WebKit.Settings for a kiosk: JavaScript on, everything escapable off.'''
    settings = webkit.Settings()
    _try_set(settings, 'enable-javascript', True)
    # Developer extras off means no inspector, which is what F12 and
    # Ctrl+Shift+I would otherwise reach for.
    _try_set(settings, 'enable-developer-extras', False)
    _try_set(settings, 'javascript-can-open-windows-automatically', False)
    _try_set(settings, 'enable-back-forward-navigation-gestures', False)
    _try_set(settings, 'enable-page-cache', True)
    _try_set(settings, 'enable-fullscreen', True)
    _try_set(settings, 'enable-webgl', True)
    _try_set(settings, 'enable-mediasource', True)
    # The panel is served from loopback; there is nothing to prefetch.
    _try_set(settings, 'enable-dns-prefetching', False)
    _try_set(settings, 'auto-load-images', True)
    # Explicitly request GPU compositing through the supported setting (the
    # env switch only covers builds that still read it). Under software GL
    # WebKit's HardwareAccelerationManager already vetoed acceleration, so
    # the setter is a harmless no-op there.
    policy = getattr(
        getattr(webkit, 'HardwareAccelerationPolicy', None), 'ALWAYS', None
    )
    if policy is not None:
        _try_set(settings, 'hardware-acceleration-policy', policy)
    return settings


def _build_context(webkit: Any, disable_sandbox: bool) -> Any:
    '''A WebContext with the sandbox decision applied, or None for the default.

    The sandbox has to be switched off before the first web process is spawned,
    which is why this runs ahead of WebView construction. The parent also passes
    WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS down in the environment, because
    that is the switch WebKitGTK itself honours; setting the property as well
    keeps the intent visible in code and covers a build that ignores the
    variable.
    '''
    context = None
    governor = build_memory_pressure_settings(webkit)
    attempts: list[tuple[str, Callable[[], Any]]] = []
    if governor is not None:
        attempts.append((
            'memory governor',
            lambda: webkit.WebContext(memory_pressure_settings=governor),
        ))
    for factory_name in ('new', 'get_default'):
        factory = getattr(webkit.WebContext, factory_name, None)
        if callable(factory):
            attempts.append((factory_name, factory))
    for label, attempt in attempts:
        try:
            context = attempt()
        except Exception as exc:
            log.debug('WebContext via %s failed: %s: %s',
                      label, type(exc).__name__, exc)
            continue
        if label == 'memory governor':
            log.info(
                'memory governor armed: %d MB limit, %.0fs poll, prune at %.0f%%/%.0f%%, kill line off',
                WEB_MEMORY_LIMIT_MB, WEB_MEMORY_POLL_SECONDS,
                WEB_MEMORY_CONSERVATIVE * 100, WEB_MEMORY_STRICT * 100,
            )
        break
    if context is None:
        return None
    if disable_sandbox:
        setter = getattr(context, 'set_sandbox_enabled', None)
        if callable(setter):
            try:
                setter(False)
                log.warning('WebKitGTK sandbox disabled on the WebContext')
            except Exception as exc:
                log.warning('cannot disable the sandbox through the API: %s: %s',
                            type(exc).__name__, exc)
    return context


def record_web_process_crash(
    state: dict, limit: int = WEB_CRASH_STRIKE_LIMIT
) -> tuple[int, bool]:
    '''Count one web-process termination; return ``(strike_count, give_up)``.

    Mutates ``state['crashes']`` and, once the count reaches ``limit``, sets
    ``state['give_up']`` so the caller both reloads and stops reloading at the
    right frames. Split out of :func:`run_kiosk_window` so the strike
    arithmetic is testable without a live GTK/WebKit process.
    '''
    state['crashes'] = state.get('crashes', 0) + 1
    count = state['crashes']
    if count >= limit:
        state['give_up'] = True
    return count, bool(state.get('give_up', False))


def record_probe_ack(state: dict, now: float) -> None:
    '''Stamp the moment the page last proved it answers the injected probe.'''
    state['last_probe_ack'] = now


def probe_stalled(
    state: dict,
    now: float,
    timeout: float = PROBE_HANG_SECONDS,
) -> bool:
    '''True when a page that once answered has been silent past the timeout.

    Pure so the arithmetic is testable without GTK. The caller is responsible
    for only asking while the window is focused: WebKit suspends the web
    process on blur by design (#265), so background silence is normal life,
    not evidence of a hang. Silence before the very first ack is also not a
    hang: the page may still be loading.
    '''
    last = state.get('last_probe_ack')
    if last is None:
        return False
    return (now - last) >= timeout


def build_diag_script(*, verbose: bool = False) -> str:
    '''JS injected at load-finished: page errors, warnings and focus changes.

    The WebSocket hooks stay behind verbose (DEBUG) because they JSON.parse
    every frame the page sends or receives, doubling parse work on the page
    main thread for each keystroke and each output chunk. The default kiosk
    logger keeps that cost out of the typing path.
    '''
    ws_hooks = ''
    if verbose:
        ws_hooks = (
            "try{var os=WebSocket.prototype.send;WebSocket.prototype.send=function(d){"
            "try{var o=JSON.parse(d);if(o&&o.type&&String(o.type).indexOf('term.')===0)"
            "push('ws-send',[o.type,o.session_id||'',(o.data||'').slice(0,24)]);}catch(e){}"
            "return os.apply(this,arguments);};"
            "var oam=Object.getOwnPropertyDescriptor(WebSocket.prototype,'onmessage');"
            "if(oam&&oam.set){Object.defineProperty(WebSocket.prototype,'onmessage',{"
            "configurable:true,get:oam.get,set:function(fn){"
            "oam.set.call(this,function(ev){try{var m=JSON.parse(ev.data);"
            "if(m&&m.type&&String(m.type).indexOf('term.')===0)"
            "push('ws-recv',[m.type,m.session_id||'',m.error||'']);}catch(e){}"
            "return fn.apply(this,arguments);});}});}"
            "}catch(e){push('wshook-fail',[e]);}"
        )
    return (
        "(function(){if(window.__ldProbe)return;"
        "window.__ldProbe=1;window.__ldBuf=[];"
        "var push=function(tag,a){"
        "try{window.__ldBuf.push(tag+' '+Array.prototype.slice.call(a).map(String).join(' '));"
        "if(window.__ldBuf.length>200)window.__ldBuf.shift();}catch(e){}};"
        "window.onerror=function(m,s,l){push('jserr',[m,s,l]);};"
        "window.addEventListener('unhandledrejection',function(e){"
        "push('reject',[e.reason&&e.reason.message||e.reason]);});"
        "['error','warn'].forEach(function(k){"
        "var o=console[k];console[k]=function(){push(k,arguments);o.apply(console,arguments);};"
        "});"
        "window.addEventListener('focusin',function(e){"
        "var t=e.target;push('focusin',[t.tagName,t.className,t.id]);},true);"
        f'{ws_hooks}'
        "})()"
    )


def parse_probe_report(raw: str) -> tuple[dict[str, Any], list[str]]:
    '''Split one probe answer into ``(focus_snapshot, buffered_events)``.

    The injected probe sends keepalive, focus and the diagnostics buffer in a
    single JSON object, so one evaluate_javascript round-trip covers what used
    to be three. Malformed answers degrade to empty data instead of raising
    inside a GLib callback.
    '''
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}, []
    if not isinstance(data, dict):
        return {}, []
    focus = data.get('focus')
    items = data.get('items')
    return (
        focus if isinstance(focus, dict) else {},
        [str(item) for item in items] if isinstance(items, list) else [],
    )


def describe_render_flags(env: Mapping[str, str]) -> str:
    '''One-line view of the variables that decide WebKitGTK's paint path.

    Logged with the window-up line so the board's journal shows whether
    compositing was forced or vetoed instead of leaving the operator to guess
    from /proc/<pid>/environ.
    '''
    keys = (
        'WEBKIT_FORCE_COMPOSITING_MODE',
        'WEBKIT_DISABLE_COMPOSITING_MODE',
        'WEBKIT_DISABLE_DMABUF_RENDERER',
        'LIBGL_ALWAYS_SOFTWARE',
        'GSK_RENDERER',
        'WEBKIT_SKIA_ENABLE_CPU_RENDERING',
    )
    parts = [f'{key}={env[key]}' for key in keys if key in env]
    return ' '.join(parts) if parts else 'unset'


def run_kiosk_window(
    *,
    url: str,
    allowed_origin: str = '',
    fullscreen: bool = True,
    width: int = 0,
    height: int = 0,
    lock_fullscreen: bool = False,
    disable_sandbox: bool = False,
    retry_seconds: float = 3.0,
    logger: Any = None,
) -> int:
    '''Child entry point: one window, one URL, one GTK main loop.

    Returns a process exit code instead of raising, so the parent can turn the
    number into a RendererHealth.last_error. Nothing here is reachable from the
    service process: the two halves only share this module and the argv contract
    of build_child_argv().
    '''
    logger = log if logger is None else logger
    # The launcher scripts run this module directly, which bypasses the parent's
    # env builder, so the software-GL decision and the GPU-compositing opt-in
    # are repeated here against the real process environment ahead of GTK
    # taking a renderer.
    prefer_cairo_under_software_gl(os.environ)
    force_accelerated_compositing(os.environ)

    try:
        bindings = _load_bindings()
    except Exception as exc:
        logger.error(
            'cannot load the GTK/WebKit bindings in the kiosk child: %s: %s '
            '(apt install %s)',
            type(exc).__name__,
            exc,
            _REQUIRED_PACKAGES,
        )
        return EXIT_UNAVAILABLE

    gtk, gdk, webkit, glib = bindings.gtk, bindings.gdk, bindings.webkit, bindings.glib

    if not _display_from(os.environ):
        logger.error(
            'refusing to start a kiosk without a display: set WAYLAND_DISPLAY or '
            'DISPLAY for the service (a headless server should switch the whole '
            'layer off with [renderer] enabled = false)'
        )
        return EXIT_NO_DISPLAY

    try:
        init = getattr(gtk, 'init', None)
        if callable(init):
            init()
    except Exception as exc:
        logger.error('GTK initialisation failed, is the display reachable? %s: %s',
                     type(exc).__name__, exc)
        return EXIT_NO_DISPLAY

    origin = allowed_origin or origin_of(url)
    state = {
        'retries': 0,
        'crashes': 0,
        'give_up': False,
        'last_probe_ack': None,
        'probe_scheduled': False,
    }

    try:
        settings = _build_settings(webkit)
        context = _build_context(webkit, disable_sandbox)
        factory = getattr(webkit.WebView, 'new_with_context', None)
        if context is not None and callable(factory):
            webview = factory(context)
        else:
            webview = webkit.WebView()
        setter = getattr(webview, 'set_settings', None)
        if callable(setter):
            setter(settings)
    except Exception as exc:
        logger.error('cannot create the WebView: %s: %s', type(exc).__name__, exc)
        return EXIT_RUNTIME

    hw_policy = 'unknown'
    policy_getter = getattr(settings, 'get_hardware_acceleration_policy', None)
    if callable(policy_getter):
        try:
            hw_policy = str(getattr(policy_getter(), 'value_nick', '') or 'unknown')
        except Exception:
            hw_policy = 'unknown'

    def retry_load() -> bool:
        '''One delayed retry; returning False stops the GLib source.'''
        try:
            webview.load_uri(url)
        except Exception as exc:
            logger.error('retry of %s failed: %s: %s', url, type(exc).__name__, exc)
        return False

    def schedule_retry() -> None:
        '''L1 may still be binding its listener when the kiosk starts, so a
        failed first load is a normal race rather than a fatal condition.'''
        if retry_seconds <= 0:
            return
        adder = getattr(glib, 'timeout_add_seconds', None)
        if not callable(adder):
            return
        delay = max(1, int(retry_seconds))
        try:
            adder(delay, retry_load)
        except Exception as exc:
            logger.debug('cannot schedule a retry: %s: %s', type(exc).__name__, exc)

    def on_decide_policy(view: Any, decision: Any, decision_type: Any) -> bool:
        '''Kiosk policy: one origin, no new windows, no history, no downloads.'''
        try:
            kinds = webkit.PolicyDecisionType
            if decision_type == kinds.NEW_WINDOW_ACTION:
                logger.info('blocked an attempt to open a new window')
                decision.ignore()
                return True
            if decision_type == kinds.NAVIGATION_ACTION:
                action = decision.get_navigation_action()
                target = ''
                getter = getattr(action, 'get_request', None)
                if callable(getter):
                    target = getter().get_uri() or ''
                nav_type = action.get_navigation_type()
                history = {
                    kind
                    for kind in (
                        getattr(webkit.NavigationType, 'BACK_FORWARD', None),
                        getattr(webkit.NavigationType, 'FORM_RESUBMITTED', None),
                    )
                    if kind is not None
                }
                if nav_type in history:
                    logger.info('blocked history navigation to %s', target)
                    decision.ignore()
                    return True
                try:
                    same_origin = bool(target) and origin_of(target) == origin
                except ValueError:
                    same_origin = False
                if not same_origin:
                    logger.info(
                        'blocked navigation outside the panel origin %s: %s',
                        origin,
                        target,
                    )
                    decision.ignore()
                    return True
                decision.use()
                return True
            if decision_type == kinds.RESPONSE:
                supported = getattr(decision, 'is_mime_type_supported', None)
                if callable(supported) and not supported():
                    logger.info('blocked a download from the kiosk')
                    decision.ignore()
                    return True
        except Exception as exc:
            logger.warning('policy handler failed, letting WebKit decide: %s: %s',
                           type(exc).__name__, exc)
        return False

    def on_load_failed(view: Any, load_event: Any, failed_uri: str, error: Any) -> bool:
        message = getattr(error, 'message', None) or str(error)
        state['retries'] += 1
        count = state['retries']
        level = logging.ERROR if count == 1 else logging.WARNING
        logger.log(
            level,
            'loading %s failed (%s); retry %d in %.0fs',
            failed_uri,
            message,
            count,
            retry_seconds,
        )
        schedule_retry()
        return False

    def on_key_pressed(controller: Any, keyval: int, keycode: int, mask: Any) -> bool:
        if shortcut_matches(keyval, mask, combos, relevant_mask):
            logger.debug('swallowed a kiosk shortcut, keyval=%s', keyval)
            return True
        return False

    # WebKit2GTK 6 dropped the console-message signal, so page diagnostics
    # are injected as JS: errors/focus events are buffered on window and
    # polled back into the kiosk log. The WebSocket hooks (which parse every
    # frame the terminal sends or receives) only run at DEBUG.
    is_enabled = getattr(logger, 'isEnabledFor', None)
    verbose_probe = bool(is_enabled(logging.DEBUG)) if callable(is_enabled) else False
    diag_js = build_diag_script(verbose=verbose_probe)

    # 节流期的存活证据入口（GLib tick → native poke）。conn.js 拥有 /ws socket，
    # beat 本应由页面自己发；但页面的 setInterval 会在 Media 暂停、页面空闲时被
    # WebKit 节流定时器队列一起冻结——那正是会话濒死的时刻。下面这条链路走的是
    # GLib timeout_add（见 probe_tick 的挂载点，不受页面节流）：native poke →
    # 注入页的 window.__ldKeepalive → 前端补发一个 beat 帧（必要时重开被节流
    # backoff 卡住未重连的 socket）→ 服务端 RuntimeController 将其归为 BEAT
    # 存活信号，参与 beat=10 / missed=30 / grace=40 / recycle=45 四态裁决。
    # 本注入器职责收窄、仅此「证据入口」一项：不做任何状态裁决，也不新增
    # 任何 Proof 类。一次 eval 同时带回存活 poke、焦点快照与诊断缓冲，把原来
    # 每 tick 三次的 IPC 往返并成一次。
    probe_js = (
        "(function(){"
        "try{if(window.__ldKeepalive)window.__ldKeepalive();}catch(e){}"
        "var b=window.__ldBuf||[];window.__ldBuf=[];"
        "var a=document.activeElement;"
        "return JSON.stringify({focus:{tag:a&&a.tagName,cls:a&&a.className,"
        "id:a&&a.id,termKbd:!!document.querySelector('.term__kbd'),"
        "termWin:!!document.querySelector('.term')},items:b});})()"
    )

    last_focus: dict[str, Any] | None = None

    def _eval(js: str, cb: Any = None) -> None:
        try:
            webview.evaluate_javascript(js, -1, None, None, None, cb)
        except Exception as exc:
            logger.warning('evaluate_javascript failed: %s: %s',
                           type(exc).__name__, exc)

    def on_probe_report(view: Any, result: Any, *ud: Any) -> None:
        nonlocal last_focus
        try:
            value = view.evaluate_javascript_finish(result)
            if value is None or value.is_null() or value.is_undefined():
                return
            focus, items = parse_probe_report(value.to_string())
            record_probe_ack(state, time.monotonic())
            if focus and focus != last_focus:
                last_focus = focus
                logger.warning('page focus: %s', json.dumps(focus, ensure_ascii=False))
            if items:
                shown = [item[:240] for item in items[:8]]
                line = ' | '.join(shown)
                if len(items) > len(shown):
                    line += f' (+{len(items) - len(shown)} more)'
                logger.warning('page probe: %s', line)
        except Exception as exc:
            logger.warning('probe report failed: %s: %s', type(exc).__name__, exc)

    def window_is_focused() -> bool:
        '''Whether the kiosk window currently holds focus.

        Unverifiable focus means "not focused" here: the hang detector only
        ever fires on evidence it can trust, and background silence must
        stay the normal frozen-page state, never a strike.
        '''
        getter = getattr(window, 'get_is_active', None)
        if not callable(getter):
            return False
        try:
            return bool(getter())
        except Exception:
            return False

    def probe_tick() -> bool:
        now = time.monotonic()
        if not window_is_focused():
            # Blurred (throttled or fully suspended per #265): silence is
            # expected, so re-stamp the ack and judge nothing. On refocus,
            # JS resumes and real acks take over within a tick or two.
            record_probe_ack(state, now)
        elif probe_stalled(state, now):
            record_probe_ack(state, now)  # cooldown: next verdict is one timeout away
            count, gave_up = record_web_process_crash(state)
            if gave_up:
                logger.error(
                    'page unresponsive %d times (no probe ack for %.0fs while '
                    'focused); giving up so the supervisor restarts the kiosk',
                    count, PROBE_HANG_SECONDS,
                )
                quit_loop()
                return False
            logger.error(
                'page hung: no probe ack for %.0fs while focused; reloading '
                'in %.0fs (strike %d/%d)',
                PROBE_HANG_SECONDS, retry_seconds, count, WEB_CRASH_STRIKE_LIMIT,
            )
            schedule_retry()
        _eval(probe_js, on_probe_report)
        return True

    def on_load_changed(_view: Any, event: Any) -> None:
        name = getattr(event, 'value_nick', str(event))
        logger.warning('load-changed: %s', name)
        if name != 'finished':
            return
        _eval(diag_js)
        if state.get('probe_scheduled'):
            return
        try:
            glib.timeout_add_seconds(2, probe_tick)
            state['probe_scheduled'] = True
        except Exception as exc:
            logger.warning('cannot schedule probe tick: %s', exc)

    combos = resolve_blocked_combos(gdk, lock_fullscreen=lock_fullscreen)
    relevant_mask = _relevant_modifier_mask(gdk)

    try:
        webview.connect('decide-policy', on_decide_policy)
        webview.connect('load-failed', on_load_failed)
        webview.connect('load-changed', on_load_changed)
        # A create handler that returns nothing means no second WebView is ever
        # built, whatever the page asks for.
        webview.connect('create', lambda *args: None)
    except Exception as exc:
        logger.warning('cannot attach the WebView policy handlers: %s: %s',
                       type(exc).__name__, exc)

    # Crash recovery. A watchdog SIGABRT (the concrete failure under software
    # GL) kills only the render subprocess: this UIProcess main loop keeps
    # running over a dead, blank WebView, so the screen looks "hung" forever.
    # WebKit spawns a fresh web process on the next navigation, so a deferred
    # reload (schedule_retry already defers onto the GLib loop, never re-entrant
    # from inside this signal) resurrects the page without a full child restart.
    # Past the strike limit we stop papering over it and exit with a distinct
    # code so systemd Restart=on-failure and the desktop watcher both see a
    # real failure instead of a live process showing a dead window.
    def on_web_process_terminated(view: Any, reason: Any) -> None:
        name = getattr(reason, 'value_nick', None) or str(reason)
        count, gave_up = record_web_process_crash(state)
        if gave_up:
            logger.error(
                'web process terminated %d times (last: %s); giving up so the '
                'supervisor restarts the kiosk', count, name,
            )
            quit_loop()
            return
        logger.error(
            'web process terminated (%s); strike %d/%d, reloading in %.0fs',
            name, count, WEB_CRASH_STRIKE_LIMIT, retry_seconds,
        )
        schedule_retry()

    try:
        webview.connect('web-process-terminated', on_web_process_terminated)
    except Exception as exc:
        # A build without this signal simply forgoes in-process recovery; the
        # supervisor restart stays as the backstop, so this is not an error.
        logger.info(
            'no web-process-terminated signal on this WebKit build; crash '
            'recovery disabled (%s: %s)', type(exc).__name__, exc,
        )

    try:
        window = gtk.Window()
        # Frameless only when the kiosk is fullscreen-locked. A normal
        # (--no-fullscreen) window keeps decorations: under GTK4/WSLg a
        # frameless window has no titlebar to drag and no edges to resize,
        # so it freezes in place and blocks the desktop behind it.
        if fullscreen:
            window.set_decorated(False)
        if width > 0 and height > 0:
            window.set_default_size(int(width), int(height))
        window.set_child(webview)
        controller = gtk.EventControllerKey()
        phase = getattr(getattr(gtk, 'PropagationPhase', None), 'CAPTURE', None)
        if phase is not None:
            setter = getattr(controller, 'set_propagation_phase', None)
            if callable(setter):
                setter(phase)
        controller.connect('key-pressed', on_key_pressed)
        window.add_controller(controller)
    except Exception as exc:
        logger.error('cannot build the kiosk window: %s: %s', type(exc).__name__, exc)
        return EXIT_RUNTIME

    loop = glib.MainLoop()

    def quit_loop() -> bool:
        try:
            if loop.is_running():
                loop.quit()
        except Exception:
            pass
        return False

    def on_close_request(source: Any) -> bool:
        logger.warning('close-request: the window was closed (by the user or '
                       'the compositor); exiting with code %d, which the '
                       'launcher reads as "user closed the kiosk"', EXIT_OK)
        quit_loop()
        return False

    try:
        window.connect('close-request', on_close_request)
        # The parent stops the kiosk with SIGTERM, so quit the main loop instead
        # of dying mid-paint and leaving the display in a strange state.
        priority = int(getattr(glib, 'PRIORITY_DEFAULT', 0))
        adder = getattr(glib, 'unix_signal_add', None)
        if callable(adder):
            for signum in (signal.SIGTERM, signal.SIGINT):
                try:
                    adder(priority, int(signum), quit_loop)
                except Exception as exc:
                    logger.debug('cannot hook signal %s: %s', signum, exc)
    except Exception as exc:
        logger.warning('cannot install the shutdown handlers: %s: %s',
                       type(exc).__name__, exc)

    try:
        if fullscreen:
            enter = getattr(window, 'fullscreen', None)
            if callable(enter):
                enter()
            else:
                maximise = getattr(window, 'maximize', None)
                if callable(maximise):
                    maximise()
        webview.load_uri(url)
        window.present()
    except Exception as exc:
        logger.error('cannot present the kiosk window: %s: %s', type(exc).__name__, exc)
        return EXIT_RUNTIME

    render_flags = describe_render_flags(os.environ)
    if os.environ.get('WEBKIT_DISABLE_COMPOSITING_MODE') not in (None, '', '0'):
        logger.warning(
            'accelerated compositing is disabled by WEBKIT_DISABLE_COMPOSITING_MODE=%s; '
            'the kiosk will paint in software and input can lag',
            os.environ.get('WEBKIT_DISABLE_COMPOSITING_MODE'),
        )
    logger.info(
        'kiosk window up: url=%s origin=%s fullscreen=%s sandbox=%s '
        'shortcuts_blocked=%d hw_policy=%s render_env=[%s]',
        url,
        origin,
        fullscreen,
        'disabled' if disable_sandbox else 'enabled',
        len(combos),
        hw_policy,
        render_flags,
    )
    try:
        loop.run()
    except Exception as exc:
        logger.error('the GTK main loop failed: %s: %s', type(exc).__name__, exc)
        return EXIT_RUNTIME
    if state['give_up']:
        return EXIT_WEB_CRASH
    return EXIT_OK


def _build_parser() -> argparse.ArgumentParser:
    '''Command line of the child process, mirroring build_child_argv().'''
    parser = argparse.ArgumentParser(
        prog=CHILD_MODULE,
        description=(
            'Host exactly one URL in a frameless WebKitGTK 6.0 window '
            '(edesk L3 local screen).'
        ),
    )
    parser.add_argument('--url', required=True,
                        help='URL to load, e.g. http://127.0.0.1:8080/')
    parser.add_argument('--allowed-origin', default='',
                        help='origin the kiosk may not leave; defaults to the origin of --url')
    parser.add_argument('--no-fullscreen', action='store_true',
                        help='start as a normal window instead of fullscreen')
    parser.add_argument('--lock-fullscreen', action='store_true',
                        help='also swallow Escape so the kiosk cannot be left')
    parser.add_argument('--width', type=int, default=0,
                        help='initial window width, 0 lets the display decide')
    parser.add_argument('--height', type=int, default=0,
                        help='initial window height, 0 lets the display decide')
    parser.add_argument('--disable-sandbox', action='store_true',
                        help='turn the WebKitGTK bubblewrap sandbox off (dangerous, '
                             'see the module docstring and resolve_sandbox_disabled)')
    parser.add_argument('--retry-seconds', type=float, default=3.0,
                        help='delay before retrying a failed load, 0 disables retries')
    parser.add_argument('--log-level', default='INFO',
                        help='DEBUG, INFO, WARNING or ERROR')
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    '''Child process entry point: python3 -m edesk.backends.renderer_webkitgtk.'''
    args = _build_parser().parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, str(args.log_level).upper(), logging.INFO),
        format='%(asctime)s %(levelname)s %(name)s: %(message)s',
        stream=sys.stderr,
    )
    try:
        url = _validate_url(args.url)
    except (TypeError, ValueError) as exc:
        log.error('refusing to start the kiosk: %s', exc)
        return EXIT_USAGE
    return run_kiosk_window(
        url=url,
        allowed_origin=args.allowed_origin,
        fullscreen=not args.no_fullscreen,
        width=args.width,
        height=args.height,
        lock_fullscreen=args.lock_fullscreen,
        disable_sandbox=args.disable_sandbox,
        retry_seconds=args.retry_seconds,
    )


if __name__ == '__main__':  # pragma: no cover - child process entry point
    raise SystemExit(main())
