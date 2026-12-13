"""Feature 3 (journald) + feature 9 (audit trail viewer, admin only)."""

from __future__ import annotations

from aiohttp import web

from ..middleware import fail, ok, require_admin, state_of


def register(app: web.Application) -> None:
    app.router.add_get("/api/v1/logs", journal)
    app.router.add_get("/api/v1/audit", require_admin(audit_trail))


async def journal(request: web.Request) -> web.Response:
    state = state_of(request)
    q = request.query
    try:
        limit = int(q.get("limit", "200"))
    except ValueError:
        return fail(400, "limit must be an integer")
    entries = await state.ops.journal_tail(
        limit=limit,
        unit=q.get("unit") or None,
        priority=q.get("priority") or None,
    )
    return ok({"logs": list(entries), "count": len(entries)})


async def audit_trail(request: web.Request) -> web.Response:
    """Reads the JSON-Lines file itself -- the log the panel writes must not
    be trusted through an in-memory ring buffer that resets on restart."""
    state = state_of(request)
    path = state.audit_path
    if not path:
        return fail(501, "audit sink is not a file log")
    try:
        limit = max(1, min(int(request.query.get("limit", "200")), 2000))
    except ValueError:
        return fail(400, "limit must be an integer")
    lines = _tail_lines(str(path), limit)
    records = []
    for line in lines:
        try:
            import json

            records.append(json.loads(line))
        except ValueError:
            continue
    return ok({"audit": records, "source": str(path)})


def _tail_lines(path: str, count: int) -> list[str]:
    """Read the last `count` lines without loading a multi-MB file."""
    from collections import deque
    import os

    if not os.path.isfile(path):
        return []
    chunk = 64 * 1024
    lines: deque[str] = deque(maxlen=count)
    with open(path, "rb") as handle:
        handle.seek(0, os.SEEK_END)
        position = handle.tell()
        remainder = b""
        while position > 0 and len(lines) < count:
            step = min(chunk, position)
            position -= step
            handle.seek(position)
            block = handle.read(step)
            data = block + remainder
            parts = data.split(b"\n")
            remainder = parts[0]
            for raw in reversed(parts[1:]):
                line = raw.decode("utf-8", "replace").strip()
                if line:
                    lines.appendleft(line)
                if len(lines) >= count:
                    break
        if len(lines) < count and remainder:
            lines.appendleft(remainder.decode("utf-8", "replace").strip())
    return list(lines)
