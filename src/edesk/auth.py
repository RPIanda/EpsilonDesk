"""Authentication mechanism: PAM (ctypes) + mock + persistent login lockout.

Sits one layer below the API (``api/`` owns cookies and HTTP): this module
knows *users*, not *sessions*. The API glue hands a verified username to
:mod:`edesk.session` as the opaque principal.

Rules honoured:

* **fail-closed**: if PAM cannot be bound at run time (``libpam.so`` missing,
  conversation never answered), every login is refused -- a broken auth stack
  must never degrade into "open door"; the only opt-out is the explicit mock
  backend for development, which the factory below only selects when asked;
* the 5-failures / 15-minutes lockout survives process restarts (sqlite), so
  rebooting the service cannot reset an attacker's counter;
* pure standard library (ctypes/sqlite3/pwd/grp), like the rest of the layer.
"""

from __future__ import annotations

import ctypes
import os
import sqlite3
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable

__all__ = [
    "AuthError",
    "AuthResult",
    "LoginGuard",
    "MockAuthBackend",
    "PamAuthBackend",
    "build_auth_backend",
]

MAX_FAILED_ATTEMPTS = 5
LOCK_SECONDS = 15 * 60.0
#: Groups whose members count as admin (main spec 5.4 "admin 判定").
ADMIN_GROUPS = ("sudo", "wheel", "edesk-admin")


class AuthError(Exception):
    """Authentication could not be performed at all (distinct from "wrong password")."""


@dataclass(slots=True)
class AuthResult:
    ok: bool = False
    admin: bool = False
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "admin": self.admin, "reason": self.reason}


# ---------------------------------------------------------------------------
# PAM
# ---------------------------------------------------------------------------

PAM_SUCCESS = 0
PAM_PROMPT_ECHO_OFF = 1
PAM_AUTH_ERR = 7
PAM_CONV_ERR = 19


class _PamMessage(ctypes.Structure):
    _fields_ = [("msg_style", ctypes.c_int), ("msg", ctypes.c_char_p)]


class _PamResponse(ctypes.Structure):
    _fields_ = [("resp", ctypes.c_char_p), ("resp_retcode", ctypes.c_int)]


_Conversation = ctypes.CFUNCTYPE(
    ctypes.c_int,
    ctypes.c_int,
    ctypes.POINTER(ctypes.POINTER(_PamMessage)),
    ctypes.POINTER(ctypes.POINTER(_PamResponse)),
    ctypes.c_void_p,
)


class _PamConvStruct(ctypes.Structure):
    _fields_ = [("conv", _Conversation), ("appdata_ptr", ctypes.c_void_p)]


class PamAuthBackend:
    """ctypes -> libpam direct binding (no third-party pam python package)."""

    name = "pam"

    def __init__(self, *, service: str = "edesk",
                 lib_candidates: tuple[str, ...] = ("libpam.so.0", "libpam.so")) -> None:
        if not sys.platform.startswith("linux"):
            raise AuthError(f"PAM is unavailable on {sys.platform}")
        self._lib = None
        errors: list[str] = []
        for candidate in lib_candidates:
            try:
                self._lib = ctypes.CDLL(candidate)
                break
            except OSError as exc:
                errors.append(f"{candidate}: {exc}")
        if self._lib is None:
            raise AuthError("cannot bind libpam: " + "; ".join(errors))
        self._service = service
        libc = ctypes.CDLL(None)
        self._malloc = libc.malloc
        self._malloc.restype = ctypes.c_void_p
        self._free = libc.free
        # pam_end() frees conversation responses; they MUST come from malloc.

    def verify(self, username: str, password: str) -> AuthResult:
        """Full authenticate + account-management check. Never raises for
        wrong credentials; raises :class:`AuthError` only for stack failures."""
        if not isinstance(username, str) or not username or len(username) > 256:
            return AuthResult(reason="invalid username")
        password = password if isinstance(password, str) else ""
        lib = self._lib
        handle = ctypes.c_void_p()
        captured: dict[str, Any] = {"asked": False}

        @_Conversation
        def conversation(n_msg, msg, resp, appdata_ptr):  # noqa: ANN001
            try:
                array = ctypes.cast(
                    self._malloc(ctypes.sizeof(_PamResponse) * max(1, n_msg)),
                    ctypes.POINTER(_PamResponse),
                )
                if not array:
                    return PAM_CONV_ERR
                for i in range(n_msg):
                    array[i].resp_retcode = 0
                    if msg[0][i].msg_style == PAM_PROMPT_ECHO_OFF:
                        encoded = password.encode("utf-8") + b"\x00"
                        slot = self._malloc(len(encoded))
                        if not slot:
                            return PAM_CONV_ERR
                        ctypes.memmove(slot, encoded, len(encoded))
                        array[i].resp = ctypes.cast(slot, ctypes.c_char_p)
                        captured["asked"] = True
                    else:
                        array[i].resp = None
                resp[0] = array
                return PAM_SUCCESS
            except Exception:  # noqa: BLE001 - never let py raise across the C boundary
                return PAM_CONV_ERR

        struct = _PamConvStruct()
        struct.conv = conversation  # keeps the callback alive for this scope
        struct.appdata_ptr = None
        encoded_user = username.encode("utf-8")
        start = lib.pam_start(self._service.encode("utf-8"), encoded_user,
                              ctypes.byref(struct), ctypes.byref(handle))
        if start != PAM_SUCCESS:
            raise AuthError(f"pam_start failed ({start}): stack broken")
        try:
            auth = lib.pam_authenticate(handle, 0)
            if auth != PAM_SUCCESS:
                if not captured["asked"] and auth == PAM_AUTH_ERR:
                    raise AuthError("PAM never asked for a password; refusing")
                return AuthResult(reason="bad-credentials")
            acct = lib.pam_acct_mgmt(handle, 0)
            if acct != PAM_SUCCESS:
                return AuthResult(reason=f"account-unavailable({acct})")
            return AuthResult(ok=True)
        finally:
            lib.pam_end(handle, 0)

    def close(self) -> None:
        return None


def _membership_admin_check(username: str) -> bool:
    """POSIX group membership probe; on any surprise the answer is False."""
    try:
        import grp
        import pwd
        entry = pwd.getpwnam(username)
        names: set[str] = set()
        for group in grp.getgrall():
            if username in group.gr_mem or group.gr_gid == entry.pw_gid:
                names.add(group.gr_name)
        return bool(names & set(ADMIN_GROUPS))
    except (ImportError, KeyError, OSError):
        return False


# ---------------------------------------------------------------------------
# Mock (development / tests only)
# ---------------------------------------------------------------------------


class MockAuthBackend:
    """In-memory user table. Selected ONLY by explicit configuration."""

    name = "mock"

    def __init__(self, users: dict[str, str] | None = None,
                 admins: tuple[str, ...] = ("operator",)) -> None:
        self._users = dict(users or {"operator": "edesk-dev"})
        self._admins = set(admins)

    def verify(self, username: str, password: str) -> AuthResult:
        expected = self._users.get(username)
        if expected is None or not isinstance(password, str) or password != expected:
            return AuthResult(reason="bad-credentials")
        return AuthResult(ok=True, admin=username in self._admins)

    def close(self) -> None:
        return None


def build_auth_backend(*, mode: str = "auto",
                       mock_users: dict[str, str] | None = None) -> Any:
    """mode: ``pam`` | ``mock`` | ``auto`` (pam, mock only when explicitly
    allowed by env EDESK_ALLOW_MOCK_AUTH=1 -- e.g. a Windows dev box).

    ``auto`` with no usable PAM and no opt-in raises AuthError: fail-closed.
    """
    if mode == "mock":
        return MockAuthBackend(mock_users)
    if mode == "pam":
        backend = PamAuthBackend()
    else:
        try:
            backend = PamAuthBackend()
        except AuthError:
            if os.environ.get("EDESK_ALLOW_MOCK_AUTH") == "1":
                return MockAuthBackend(mock_users)
            raise
    # decorate PAM with the admin-group probe
    original_verify = backend.verify

    def verify(username: str, password: str) -> AuthResult:
        result = original_verify(username, password)
        if result.ok:
            result.admin = _membership_admin_check(username)
        return result

    backend.verify = verify  # type: ignore[method-assign]
    return backend


# ---------------------------------------------------------------------------
# Login lockout (5 failures -> 15 min, sqlite-persistent)
# ---------------------------------------------------------------------------


class LoginGuard:
    """Per-principal failure window. ``key`` is normally just the username;
    including the source IP would lock an attacker out of *your* guess budget
    against *their* other targets -- usernames alone match the spec."""

    def __init__(self, db_path: str | os.PathLike[str], *,
                 clock: Callable[[], float] = time.time,
                 max_attempts: int = MAX_FAILED_ATTEMPTS,
                 lock_seconds: float = LOCK_SECONDS) -> None:
        self._clock = clock
        self._max = int(max_attempts)
        self._lock = float(lock_seconds)
        self._db = sqlite3.connect(os.fspath(db_path), check_same_thread=False, timeout=5.0)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS login_failures ("
            " key TEXT PRIMARY KEY, count INTEGER NOT NULL,"
            " first_at REAL NOT NULL, locked_until REAL NOT NULL DEFAULT 0)"
        )
        self._db.commit()

    def locked_remaining(self, key: str) -> float:
        row = self._db.execute(
            "SELECT count, locked_until FROM login_failures WHERE key = ?", (key,)
        ).fetchone()
        if not row:
            return 0.0
        count, locked_until = row
        remaining = locked_until - self._clock()
        if remaining > 0:
            return remaining
        if count == 0:
            self._db.execute("DELETE FROM login_failures WHERE key = ?", (key,))
            self._db.commit()
        return 0.0

    def record_failure(self, key: str) -> int:
        """Returns attempts consumed *including* this one."""
        now = self._clock()
        row = self._db.execute(
            "SELECT count, first_at FROM login_failures WHERE key = ?", (key,)
        ).fetchone()
        if row is None or now - row[1] > self._lock:
            attempts = 1
            locked_until = now + self._lock if attempts >= self._max else 0.0
            self._db.execute(
                "INSERT OR REPLACE INTO login_failures(key, count, first_at, locked_until)"
                " VALUES(?,?,?,?)", (key, attempts, now, locked_until))
        else:
            attempts = row[0] + 1
            locked_until = now + self._lock if attempts >= self._max else 0.0
            self._db.execute(
                "UPDATE login_failures SET count = ?, locked_until = ? WHERE key = ?",
                (attempts, locked_until, key))
        self._db.commit()
        return attempts

    def record_success(self, key: str) -> None:
        self._db.execute("DELETE FROM login_failures WHERE key = ?", (key,))
        self._db.commit()

    def close(self) -> None:
        try:
            self._db.close()
        except sqlite3.Error:
            pass
