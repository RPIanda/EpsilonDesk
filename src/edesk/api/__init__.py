"""L1 HTTP / WebSocket surface: REST ``/api/v1/*``, ``/ws``, static hosting.

The only package in the tree allowed to import aiohttp (red line: the
mechanism layer and every backend stay standard-library pure). Assembly
entry points: :func:`create_app` (tests drive it with mock backends) and
:func:`run_server` (what ``python -m edesk serve`` executes).
"""

from __future__ import annotations

from .app import PanelState, create_app, supervised
from .listeners import run_server

__all__ = ["PanelState", "create_app", "run_server", "supervised"]
