"""edesk -- a self-contained, lightweight web system panel.

Python core (L0 hardware abstraction + L1 aiohttp service) plus one plain
HTML/CSS/JS front end (L2) that is rendered either by a local WebView (L3) or
by a phone browser over the LAN (L4). The renderer is always a **separate
process** reached over URL + WebSocket; Python never touches it through a
language binding.

Standard library only. Importing this package stays cheap on purpose -- pull in
what you need (``from edesk import config, model``) instead of getting the
whole tree, because L1 is the only long-running process on boards with as
little as 512 MB of RAM.
"""

from __future__ import annotations

__version__ = "0.1.0-beta.1"

__all__ = ["__version__"]