"""Dual-port listeners (design 4.2 t4): 8080 loopback for L3, 8443 TLS for L4.

One aiohttp Application serves both sites -- same routes, same state, one
heartbeat. HTTPS starts only when ``[tls].enabled`` AND both files exist;
a missing/expired certificate degrades to "no HTTPS + audit line", because
killing the panel over a cert would also kill the hotspot recovery path.
Per-request ``__Host-`` cookie vs loopback cookie is decided at login time
from the actual TLS-ness of the connection, not from the port table.
"""

from __future__ import annotations

import asyncio
import logging
import signal
import ssl
from pathlib import Path

from aiohttp import web

from ..audit import EVENT_PANEL_CERT_EXPIRED
from ..backends.tls_cert import KEY_NAME, PEM_NAME, cert_dir, ensure_cert
from ..config import EdeskConfig
from .middleware import STATE_KEY

__all__ = ["build_ssl_context", "run_server"]

log = logging.getLogger("edesk.api.listeners")


def build_ssl_context(config: EdeskConfig) -> ssl.SSLContext | None:
    """None means "do not open 8443", never "fail the boot".

    批㊺②：证书缺席不再只留一行 warning——首启就地自签一张再试。人工跑
    ``scripts/gen_tls_cert.py`` 那条路保留（要换 SAN 就用它），但默认路径不该
    要求人手补一步，否则「[tls] enabled」和「手机能连」中间还隔着一句没人读的注释。
    """
    tls = config.tls
    if not tls.enabled:
        return None
    if tls.cert_file and tls.key_file:
        cert, key = Path(tls.cert_file), Path(tls.key_file)
        where: Path | None = cert.parent
    else:
        base = cert_dir()
        cert = Path(tls.cert_file) if tls.cert_file else base / PEM_NAME
        key = Path(tls.key_file) if tls.key_file else base / KEY_NAME
        where = None if tls.cert_file or tls.key_file else base
    if (not cert.is_file() or not key.is_file()) and ensure_cert(where) is None:
        log.warning("TLS enabled 但 %s/%s 缺席且自签未成功；HTTPS 监听不开", cert, key)
        return None
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(str(cert), str(key))
    except (OSError, ssl.SSLError) as exc:
        log.error("TLS certificate unusable: %s", exc)
        return None
    return context


async def start_sites(
    runner: web.AppRunner,
    app: web.Application,
    config: EdeskConfig,
) -> list[web.TCPSite]:
    srv = config.server
    sites: list[web.TCPSite] = [
        web.TCPSite(runner, srv.listen_address, srv.http_port,
                    shutdown_timeout=3.0),
    ]
    context = build_ssl_context(config)
    if context is not None:
        sites.append(web.TCPSite(runner, srv.tls_listen_address, srv.https_port,
                                 ssl_context=context, shutdown_timeout=3.0))
        app[STATE_KEY].https_enabled = True
    elif config.tls.enabled:
        app[STATE_KEY].audit.record(
            EVENT_PANEL_CERT_EXPIRED, "error", resource="https-listener",
            detail={"result": "HTTPS listener not started"},
        )
    for site in sites:
        await site.start()
        log.info("listening: %s", getattr(site, "name", "?"))
    return sites


async def _amain(app: web.Application, config: EdeskConfig) -> None:
    runner = web.AppRunner(app, handle_signals=False, access_log=None)
    await runner.setup()
    sites = await start_sites(runner, app, config)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows: signals wired by the caller
            pass
    try:
        await stop.wait()
    finally:
        for site in sites:
            await site.stop()
        await runner.cleanup()


def run_server(app: web.Application, config: EdeskConfig) -> int:
    """Blocking entry for ``python -m edesk serve`` (systemd ExecStart).
    Returns the process exit code; asyncio.run installs its own SIGINT
    handling, which is enough for Ctrl-C on a dev box."""
    try:
        asyncio.run(_amain(app, config))
        return 0
    except (KeyboardInterrupt, SystemExit):
        return 0
