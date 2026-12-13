'''Opaque session storage and lifecycle, decoupled from authentication.

Scope (deliberate, do not widen)
--------------------------------
This module knows nothing about how a principal was authenticated. PAM, the
ctypes libpam binding, the HTTP layer and the cookie transport all live above it
(L1). A principal here is an opaque string; a session is a record with a
high-entropy id, a few binding facts and some timestamps. Nothing imports
edesk.audit either: when a session is rejected as a hijack suspect or
rotated, this module reports why through a SessionStatus, and the caller decides
which audit event to emit (auth.session.hijack_suspect, auth.session.rotated,
auth.logout, ...).

Login back-pressure is likewise out of scope. pam_faillock is not enabled in the
Ubuntu 26.04 common-auth stack, so a 5-per-15-minutes lockout has to be applied
somewhere -- but that somewhere is the L1 authentication layer, not this module.
Session storage only recycles sessions; it never counts failed logins.

Two-layer storage
-----------------
* tmpfs ('/run/edesk/sessions/<sid>.json'): fast, and volatile by design --
  a reboot wipes every session, which is exactly what we want on a panel that
  should not survive a power cut with live credentials. Each file is written
  under 'fcntl.flock(LOCK_EX)' and published with 'os.replace' so a reader never
  sees a half-written record.
* sqlite ('/var/lib/edesk/sessions.sqlite'): durable, WAL journal, every
  write inside 'BEGIN IMMEDIATE' so concurrent writers serialise instead of
  throwing SQLITE_BUSY.

Both paths are injected. Neither layer is touched at import or construction time;
a directory that does not exist yet is created lazily (mode 0700 for the tmpfs
dir), and a layer that cannot be written degrades the manager to the other layer
instead of raising. Only when both layers fail does SessionManager.create raise
SessionStorageError, because a session that is stored nowhere is not a session.

Anti-fixation and anti-replay
-----------------------------
SessionManager.rotate mints a fresh id and migrates the record, which is what a
caller must do immediately after a successful login. Every session binds a
'user_agent_hash' and a 'client_ip_prefix' (IPv4 /24, IPv6 /64 -- a prefix, not
the host, so a phone that roams within one subnet is not logged out, but a
replayed cookie from another network is flagged). A mismatch marks the session
suspicious and forces re-authentication.

Cookie strings only
-------------------
build_session_cookie and friends return a Set-Cookie value; they never touch an
HTTP response. The CSRF token is returned to the caller to be placed in the login
response body and kept in front-end memory -- it is never written into a cookie.
'''

from __future__ import annotations

try:
    import fcntl  # POSIX advisory locking -- the real deployment platform
except ImportError:  # non-POSIX dev box: stores degrade to unlocked writes
    fcntl = None

import hashlib
import ipaddress
import json
import os
import secrets
import sqlite3
import tempfile
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from collections.abc import Callable, Mapping
from typing import Any

__all__ = [
    'DEFAULT_ABSOLUTE_TIMEOUT',
    'DEFAULT_COOKIE_MAX_AGE',
    'DEFAULT_DB_PATH',
    'DEFAULT_HEARTBEAT_TIMEOUT',
    'DEFAULT_IDLE_TIMEOUT',
    'DEFAULT_RUN_DIR',
    'FileSessionStore',
    'Session',
    'SessionManager',
    'SessionPolicy',
    'SessionStatus',
    'SessionStorageError',
    'SqliteSessionStore',
    'build_session_cookie',
    'client_ip_prefix',
    'generate_csrf_token',
    'generate_session_id',
    'hash_user_agent',
    'session_cookie_for_https',
    'session_cookie_for_loopback',
]

#: tmpfs session directory. Volatile across reboots on purpose.
DEFAULT_RUN_DIR = '/run/edesk/sessions'

#: Durable sqlite database. Deployment pre-creates /var/lib/edesk (0750).
DEFAULT_DB_PATH = '/var/lib/edesk/sessions.sqlite'

#: Seconds of inactivity before a session is recycled.
DEFAULT_IDLE_TIMEOUT = 30 * 60

#: Hard ceiling on a session lifetime, however active.
DEFAULT_ABSOLUTE_TIMEOUT = 12 * 60 * 60

#: Seconds without a heartbeat before the session is considered abandoned.
#: 45 s by user decision (was 90). Under connection-as-liveness (批㊴) an *open*
#: WebSocket renews this clock every ``server.session_renew_seconds`` (20 s), so a
#: live panel never trips it; this ceiling only bites once the socket has truly
#: closed (panel closed / crash / real disconnect), and it must then recycle faster
#: than a user walks away. Keep it above ``session_renew_seconds`` (>= 2x) so a
#: connected session has headroom, and above the reconnect backoff so a brief
#: network blip re-joins without a re-login: 45 tolerates a ~20 s gap, 90 lingered
#: over a minute after the panel was already gone.
DEFAULT_HEARTBEAT_TIMEOUT = 45

#: Cookie Max-Age, aligned with the idle timeout.
DEFAULT_COOKIE_MAX_AGE = 1800

#: Cookie names. The __Host- prefix is a hardening contract the browser enforces
#: (Secure, Path=/, no Domain) and is only valid over HTTPS.
COOKIE_NAME = 'edesk-sid'
HOST_COOKIE_NAME = '__Host-edesk-sid'


class SessionStatus(str, Enum):
    '''Why a session was accepted or rejected. String-valued for easy logging.'''

    VALID = 'valid'
    NOT_FOUND = 'not_found'
    REVOKED = 'revoked'
    EXPIRED_IDLE = 'expired_idle'
    EXPIRED_ABSOLUTE = 'expired_absolute'
    EXPIRED_HEARTBEAT = 'expired_heartbeat'
    HIJACK_SUSPECT = 'hijack_suspect'


class SessionStorageError(RuntimeError):
    '''Raised when a session cannot be persisted to any layer.

    A single unwritable layer degrades silently to the other; this is raised only
    when there is nowhere left to put the session, which the caller must treat as
    a failed login rather than a session that lives only in memory.
    '''


# ---------------------------------------------------------------------------
# Pure helpers: identifiers, binding facts, cookie strings
# ---------------------------------------------------------------------------


def generate_session_id() -> str:
    '''Mint a session id with at least 256 bits of entropy.

    token_urlsafe(32) draws 32 random bytes (256 bits) from the OS CSPRNG and
    base64url-encodes them, so the id is both unguessable and cookie-safe.
    '''
    return secrets.token_urlsafe(32)


def generate_csrf_token() -> str:
    '''Mint a double-submit CSRF token.

    Returned to the caller to be placed in the login response body and held in
    front-end memory. It is deliberately NOT a cookie: a token that rode in a
    cookie would be attached by the browser automatically and defeat the check.
    '''
    return secrets.token_urlsafe(32)


def hash_user_agent(user_agent: str) -> str:
    '''Stable digest of a User-Agent header, for replay binding.

    We store a hash rather than the header itself: the trail and the session file
    have no business keeping a full UA string, and equality is all we need.
    '''
    return hashlib.sha256((user_agent or '').encode('utf-8')).hexdigest()


def client_ip_prefix(client_ip: str) -> str:
    '''Collapse a client address to its binding prefix (IPv4 /24, IPv6 /64).

    Binding the exact address would log a phone out every time it roamed between
    two APs on the same subnet; binding the prefix tolerates that while still
    flagging a cookie replayed from a different network. An unparseable address
    is returned lowercased and unchanged so distinct inputs stay distinct.
    '''
    text = (client_ip or '').strip()
    try:
        addr = ipaddress.ip_address(text)
    except ValueError:
        return text.lower()
    if isinstance(addr, ipaddress.IPv4Address):
        net = ipaddress.ip_network(text + '/24', strict=False)
    else:
        net = ipaddress.ip_network(text + '/64', strict=False)
    return str(net.network_address)


def build_session_cookie(
    sid: str,
    *,
    secure: bool = True,
    host_prefix: bool = True,
    max_age: int | None = DEFAULT_COOKIE_MAX_AGE,
    path: str = '/',
    samesite: str = 'Strict',
) -> str:
    '''Assemble a Set-Cookie value. Returns a string; touches no HTTP layer.

    secure=True + host_prefix=True is the LAN/HTTPS form and yields the
    '__Host-' prefixed cookie the browser only accepts over TLS with Path=/ and
    no Domain. secure=False + host_prefix=False is the loopback HTTP form
    (http://127.0.0.1 is already a secure context, and __Host-/Secure are invalid
    without TLS), so both are dropped there.
    '''
    name = HOST_COOKIE_NAME if host_prefix else COOKIE_NAME
    parts = [name + '=' + sid, 'Path=' + path, 'HttpOnly']
    if secure:
        parts.append('Secure')
    parts.append('SameSite=' + samesite)
    if max_age is not None:
        parts.append('Max-Age=' + str(int(max_age)))
    return '; '.join(parts)


def session_cookie_for_https(sid: str, max_age: int = DEFAULT_COOKIE_MAX_AGE) -> str:
    '''Cookie for the LAN https://<ip>:8443 transport (Secure + __Host-).'''
    return build_session_cookie(sid, secure=True, host_prefix=True, max_age=max_age)


def session_cookie_for_loopback(sid: str, max_age: int = DEFAULT_COOKIE_MAX_AGE) -> str:
    '''Cookie for the local http://127.0.0.1:8080 transport (no Secure/__Host-).'''
    return build_session_cookie(sid, secure=False, host_prefix=False, max_age=max_age)


# ---------------------------------------------------------------------------
# Policy and the session record
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SessionPolicy:
    '''Recycling thresholds, all in seconds and all overridable.

    A non-positive heartbeat_timeout disables heartbeat enforcement, for callers
    (a pure API client, say) that never send one.
    '''

    idle_timeout: float = DEFAULT_IDLE_TIMEOUT
    absolute_timeout: float = DEFAULT_ABSOLUTE_TIMEOUT
    heartbeat_timeout: float = DEFAULT_HEARTBEAT_TIMEOUT


@dataclass(slots=True)
class Session:
    '''One stored session. Plain data; no behaviour beyond serialisation.'''

    sid: str
    principal: str
    created_at: float
    last_seen_at: float
    heartbeat_at: float
    user_agent_hash: str = ''
    client_ip_prefix: str = ''
    revoked: bool = False
    suspicious: bool = False
    attributes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            'sid': self.sid,
            'principal': self.principal,
            'created_at': self.created_at,
            'last_seen_at': self.last_seen_at,
            'heartbeat_at': self.heartbeat_at,
            'user_agent_hash': self.user_agent_hash,
            'client_ip_prefix': self.client_ip_prefix,
            'revoked': self.revoked,
            'suspicious': self.suspicious,
            'attributes': dict(self.attributes),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> 'Session':
        attributes = data.get('attributes') or {}
        return cls(
            sid=str(data['sid']),
            principal=str(data.get('principal', '')),
            created_at=float(data.get('created_at', 0.0)),
            last_seen_at=float(data.get('last_seen_at', 0.0)),
            heartbeat_at=float(data.get('heartbeat_at', 0.0)),
            user_agent_hash=str(data.get('user_agent_hash', '')),
            client_ip_prefix=str(data.get('client_ip_prefix', '')),
            revoked=bool(data.get('revoked', False)),
            suspicious=bool(data.get('suspicious', False)),
            attributes=dict(attributes),
        )


# ---------------------------------------------------------------------------
# Storage layers
# ---------------------------------------------------------------------------


class SessionStore:
    '''Interface for one persistence layer.

    A plain base class rather than an ABC so this module keeps a single import
    surface; every method raises NotImplementedError unless overridden. A layer
    must never raise at construction: probe it with available() instead.
    '''

    def save(self, session: Session) -> None:
        raise NotImplementedError

    def load(self, sid: str) -> Session | None:
        raise NotImplementedError

    def delete(self, sid: str) -> None:
        raise NotImplementedError

    def sids_for_principal(self, principal: str) -> list[str]:
        raise NotImplementedError

    def available(self) -> bool:
        '''True when this layer can currently be written. Never raises.'''
        return True

    def close(self) -> None:
        '''Release any held resource. Default: no-op.'''


class FileSessionStore(SessionStore):
    '''tmpfs JSON layer: one file per sid, flock + atomic os.replace.

    The write path opens a per-sid temp file (same name for every writer of that
    sid, so flock serialises them), takes LOCK_EX, writes, fsyncs, then publishes
    with os.replace while still holding the lock. A reader therefore sees either
    the previous record or the new one, never a torn file.
    '''

    def __init__(
        self,
        directory: os.PathLike[str] | str,
        *,
        dir_mode: int = 0o700,
        fsync: bool = True,
        encoding: str = 'utf-8',
    ) -> None:
        self._dir = Path(directory)
        self._dir_mode = dir_mode
        self._fsync = fsync
        self._encoding = encoding

    @property
    def directory(self) -> Path:
        return self._dir

    def _ensure_dir(self) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self._dir, self._dir_mode)
        except OSError:
            pass

    def _path(self, sid: str) -> Path:
        return self._dir / (sid + '.json')

    def _tmp_path(self, sid: str) -> Path:
        return self._dir / (sid + '.json.tmp')

    def available(self) -> bool:
        try:
            self._ensure_dir()
            probe = self._dir / ('.probe-' + str(os.getpid()))
            probe.write_text('x', encoding=self._encoding)
            probe.unlink()
            return True
        except OSError:
            return False

    def save(self, session: Session) -> None:
        self._ensure_dir()
        dest = self._path(session.sid)
        payload = json.dumps(session.to_dict(), ensure_ascii=False).encode(self._encoding)
        # A unique temp file per write: two threads saving the same sid must not
        # race on one shared tmp path, or the second os.replace would rename a
        # file the first already consumed (FileNotFoundError). mkstemp creates it
        # O_EXCL, we flock the handle while writing, fsync, then publish with an
        # atomic os.replace so a reader sees either the old or the new record.
        fd, tmp_name = tempfile.mkstemp(dir=self._dir, prefix='tmp-', suffix='.json.tmp')
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, 'wb') as handle:
                if fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                handle.write(payload)
                handle.flush()
                if self._fsync:
                    os.fsync(handle.fileno())
            os.replace(tmp, dest)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def load(self, sid: str) -> Session | None:
        path = self._path(sid)
        try:
            with open(path, 'rb') as handle:
                if fcntl is not None:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
                raw = handle.read()
        except OSError:
            return None
        try:
            return Session.from_dict(json.loads(raw.decode(self._encoding)))
        except (ValueError, KeyError):
            return None

    def delete(self, sid: str) -> None:
        for path in (self._path(sid), self._tmp_path(sid)):
            try:
                os.unlink(path)
            except OSError:
                pass

    def sids_for_principal(self, principal: str) -> list[str]:
        found: list[str] = []
        try:
            entries = sorted(self._dir.glob('*.json'))
        except OSError:
            return found
        for entry in entries:
            session = self.load(entry.name[: -len('.json')])
            if session is not None and session.principal == principal:
                found.append(session.sid)
        return found


class SqliteSessionStore(SessionStore):
    '''Durable sqlite layer: WAL journal, every write inside BEGIN IMMEDIATE.

    The connection is opened lazily (construction never touches disk), shared
    across threads under one lock (sqlite3 reports threadsafety=3 on the target,
    and check_same_thread=False plus our own mutex makes the sharing explicit),
    and driven in autocommit mode so BEGIN IMMEDIATE / COMMIT are ours to place.
    IMMEDIATE acquires the write lock up front, which turns a concurrent write
    into a short wait instead of an SQLITE_BUSY surprise mid-transaction.
    '''

    _SCHEMA: tuple[str, ...] = (
        'CREATE TABLE IF NOT EXISTS sessions ('
        'sid TEXT PRIMARY KEY, '
        'principal TEXT NOT NULL, '
        'data TEXT NOT NULL, '
        'created_at REAL NOT NULL, '
        'last_seen_at REAL NOT NULL, '
        'heartbeat_at REAL NOT NULL, '
        'revoked INTEGER NOT NULL DEFAULT 0)',
        'CREATE INDEX IF NOT EXISTS ix_sessions_principal ON sessions (principal)',
    )

    def __init__(
        self,
        path: os.PathLike[str] | str,
        *,
        timeout: float = 5.0,
    ) -> None:
        self._path = Path(path)
        self._timeout = timeout
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None

    @property
    def path(self) -> Path:
        return self._path

    def _connect(self) -> sqlite3.Connection:
        # Caller holds self._lock.
        if self._conn is not None:
            return self._conn
        self._path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(
            str(self._path),
            timeout=self._timeout,
            check_same_thread=False,
            isolation_level=None,
        )
        conn.execute('PRAGMA journal_mode=WAL')
        conn.execute('PRAGMA synchronous=NORMAL')
        for statement in self._SCHEMA:
            conn.execute(statement)
        self._conn = conn
        return conn

    def available(self) -> bool:
        try:
            with self._lock:
                self._connect()
            return True
        except (OSError, sqlite3.Error):
            return False

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def save(self, session: Session) -> None:
        with self._lock:
            conn = self._connect()
            conn.execute('BEGIN IMMEDIATE')
            try:
                conn.execute(
                    'INSERT OR REPLACE INTO sessions '
                    '(sid, principal, data, created_at, last_seen_at, '
                    'heartbeat_at, revoked) VALUES (?,?,?,?,?,?,?)',
                    (
                        session.sid,
                        session.principal,
                        json.dumps(session.to_dict(), ensure_ascii=False),
                        session.created_at,
                        session.last_seen_at,
                        session.heartbeat_at,
                        1 if session.revoked else 0,
                    ),
                )
                conn.execute('COMMIT')
            except BaseException:
                conn.execute('ROLLBACK')
                raise

    def load(self, sid: str) -> Session | None:
        with self._lock:
            conn = self._connect()
            row = conn.execute(
                'SELECT data FROM sessions WHERE sid=?', (sid,)
            ).fetchone()
        if row is None:
            return None
        try:
            return Session.from_dict(json.loads(row[0]))
        except (ValueError, KeyError):
            return None

    def delete(self, sid: str) -> None:
        with self._lock:
            conn = self._connect()
            conn.execute('BEGIN IMMEDIATE')
            try:
                conn.execute('DELETE FROM sessions WHERE sid=?', (sid,))
                conn.execute('COMMIT')
            except BaseException:
                conn.execute('ROLLBACK')
                raise

    def sids_for_principal(self, principal: str) -> list[str]:
        with self._lock:
            conn = self._connect()
            rows = conn.execute(
                'SELECT sid FROM sessions WHERE principal=?', (principal,)
            ).fetchall()
        return [row[0] for row in rows]


# ---------------------------------------------------------------------------
# The manager: two layers, one policy, injected clock
# ---------------------------------------------------------------------------


class SessionManager:
    '''Coordinates the storage layers and applies the recycling policy.

    Layering
    --------
    The tmpfs layer (primary) is authoritative for liveness: a sid that is not
    in tmpfs is treated as gone, which is what makes a reboot log everyone out.
    The durable sqlite layer is written alongside and is consulted only when the
    primary is known to be unwritable, so a board whose /run cannot be created
    degrades to durable-only instead of failing every login. When both layers
    reject a write, create() raises SessionStorageError.

    Every wall-clock read goes through the injected clock callable, so tests
    drive expiry, rotation and heartbeat recycling without ever sleeping.
    '''

    def __init__(
        self,
        primary: SessionStore | None = None,
        durable: SessionStore | None = None,
        *,
        policy: SessionPolicy | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._primary = primary
        self._durable = durable
        self._policy = policy if policy is not None else SessionPolicy()
        self._clock = clock
        self._lock = threading.RLock()
        # None = not yet observed; True/False = last write to the primary layer
        # succeeded/failed. Cached so the load path never probes the disk.
        self._primary_ok: bool | None = None
        self._degraded = ''

    @classmethod
    def open(
        cls,
        *,
        run_dir: os.PathLike[str] | str = DEFAULT_RUN_DIR,
        db_path: os.PathLike[str] | str = DEFAULT_DB_PATH,
        policy: SessionPolicy | None = None,
        clock: Callable[[], float] = time.time,
        dir_mode: int = 0o700,
        sqlite_timeout: float = 5.0,
    ) -> 'SessionManager':
        '''Wire the standard two-layer manager from injected paths.

        Construction touches no filesystem; the directories are created lazily on
        the first write, so this is safe to call before /run/edesk exists.
        '''
        primary = FileSessionStore(run_dir, dir_mode=dir_mode)
        durable = SqliteSessionStore(db_path, timeout=sqlite_timeout)
        return cls(primary=primary, durable=durable, policy=policy, clock=clock)

    @property
    def policy(self) -> SessionPolicy:
        return self._policy

    @property
    def degraded(self) -> str:
        '''Empty when healthy; otherwise why a layer was bypassed.'''
        return self._degraded

    def close(self) -> None:
        for store in (self._primary, self._durable):
            if store is not None:
                try:
                    store.close()
                except Exception:
                    pass

    def _layers(self) -> list[SessionStore]:
        return [s for s in (self._primary, self._durable) if s is not None]

    def _save(self, session: Session) -> int:
        saved = 0
        failures: list[str] = []
        for store in self._layers():
            is_primary = store is self._primary
            try:
                store.save(session)
            except (OSError, sqlite3.Error) as exc:
                failures.append(type(store).__name__ + ':' + type(exc).__name__)
                if is_primary:
                    self._primary_ok = False
            else:
                saved += 1
                if is_primary:
                    self._primary_ok = True
        if saved == 0:
            self._degraded = 'no writable session layer (' + ', '.join(failures) + ')'
            raise SessionStorageError(self._degraded)
        self._degraded = '' if not failures else 'partial persistence (' + ', '.join(failures) + ')'
        return saved

    def _delete(self, sid: str) -> None:
        for store in self._layers():
            try:
                store.delete(sid)
            except (OSError, sqlite3.Error):
                pass

    def _load(self, sid: str) -> Session | None:
        if self._primary is not None:
            try:
                session = self._primary.load(sid)
            except (OSError, sqlite3.Error):
                session = None
                self._primary_ok = False
            if session is not None:
                return session
            # The tmpfs layer is authoritative while it is healthy: a missing
            # sid here means gone (this is what a reboot looks like), so we do not
            # silently resurrect it from the durable layer.
            if self._primary_ok is not False:
                return None
        if self._durable is not None:
            try:
                return self._durable.load(sid)
            except (OSError, sqlite3.Error):
                return None
        return None

    def create(
        self,
        principal: str,
        *,
        user_agent: str = '',
        client_ip: str = '',
        attributes: Mapping[str, Any] | None = None,
        now: float | None = None,
    ) -> Session:
        '''Create and persist a brand-new session bound to the caller facts.'''
        moment = self._clock() if now is None else float(now)
        session = Session(
            sid=generate_session_id(),
            principal=principal,
            created_at=moment,
            last_seen_at=moment,
            heartbeat_at=moment,
            user_agent_hash=hash_user_agent(user_agent),
            client_ip_prefix=client_ip_prefix(client_ip),
            attributes=dict(attributes or {}),
        )
        with self._lock:
            self._save(session)
        return session

    def get(self, sid: str) -> Session | None:
        '''Raw fetch with no policy applied. Returns None when unknown.'''
        if not sid:
            return None
        with self._lock:
            return self._load(sid)

    def validate(
        self,
        sid: str,
        *,
        user_agent: str | None = None,
        client_ip: str | None = None,
        now: float | None = None,
    ) -> tuple[Session | None, SessionStatus]:
        '''Apply recycling policy and replay binding.

        Returns (session, status). The session object is returned whenever it was
        found -- even when rejected -- so the caller can audit the principal; it
        is None only for NOT_FOUND. Expired and revoked sessions are deleted as a
        side effect. A binding mismatch marks the session suspicious and returns
        HIJACK_SUSPECT; the caller emits auth.session.hijack_suspect and forces
        re-authentication.
        '''
        moment = self._clock() if now is None else float(now)
        with self._lock:
            session = self._load(sid) if sid else None
            if session is None:
                return None, SessionStatus.NOT_FOUND
            if session.revoked:
                self._delete(session.sid)
                return session, SessionStatus.REVOKED
            policy = self._policy
            if policy.absolute_timeout > 0 and (moment - session.created_at) > policy.absolute_timeout:
                self._delete(session.sid)
                return session, SessionStatus.EXPIRED_ABSOLUTE
            if policy.idle_timeout > 0 and (moment - session.last_seen_at) > policy.idle_timeout:
                self._delete(session.sid)
                return session, SessionStatus.EXPIRED_IDLE
            if policy.heartbeat_timeout > 0 and (moment - session.heartbeat_at) > policy.heartbeat_timeout:
                self._delete(session.sid)
                return session, SessionStatus.EXPIRED_HEARTBEAT
            if user_agent is not None and session.user_agent_hash:
                if session.user_agent_hash != hash_user_agent(user_agent):
                    return self._mark_suspicious(session), SessionStatus.HIJACK_SUSPECT
            if client_ip is not None and session.client_ip_prefix:
                if session.client_ip_prefix != client_ip_prefix(client_ip):
                    return self._mark_suspicious(session), SessionStatus.HIJACK_SUSPECT
            return session, SessionStatus.VALID

    def _mark_suspicious(self, session: Session) -> Session:
        session.suspicious = True
        try:
            self._save(session)
        except SessionStorageError:
            pass
        return session

    def touch(self, sid: str, *, now: float | None = None) -> bool:
        '''Reset the idle clock. Returns True when the session exists.'''
        moment = self._clock() if now is None else float(now)
        with self._lock:
            session = self._load(sid) if sid else None
            if session is None:
                return False
            session.last_seen_at = moment
            try:
                self._save(session)
            except SessionStorageError:
                return False
            return True

    def heartbeat(self, sid: str, *, now: float | None = None) -> bool:
        '''Record a liveness beat; also refreshes the idle clock.'''
        moment = self._clock() if now is None else float(now)
        with self._lock:
            session = self._load(sid) if sid else None
            if session is None:
                return False
            session.heartbeat_at = moment
            session.last_seen_at = moment
            try:
                self._save(session)
            except SessionStorageError:
                return False
            return True

    def rotate(self, sid: str, *, now: float | None = None) -> Session | None:
        '''Anti-fixation: mint a fresh sid and migrate the record atomically.

        The old id is destroyed inside the same critical section, so there is no
        window where both are valid. Returns the new Session, or None when the old
        sid was unknown. The caller emits auth.session.rotated.
        '''
        moment = self._clock() if now is None else float(now)
        with self._lock:
            old = self._load(sid) if sid else None
            if old is None:
                return None
            migrated = Session(
                sid=generate_session_id(),
                principal=old.principal,
                created_at=old.created_at,
                last_seen_at=moment,
                heartbeat_at=moment,
                user_agent_hash=old.user_agent_hash,
                client_ip_prefix=old.client_ip_prefix,
                revoked=False,
                suspicious=False,
                attributes=dict(old.attributes),
            )
            self._save(migrated)
            self._delete(old.sid)
            return migrated

    def renew_csrf(self, sid: str) -> str | None:
        '''Mint a fresh CSRF token for an existing session and store it.

        A page reload throws away the front end's in-memory token while the
        session cookie survives, so this is the only channel through which a
        still-authenticated browser gets write access back. The old token stops
        working the moment this returns. Returns None when the sid is unknown;
        callers must have validated the session before trusting the cookie.
        '''
        if not sid:
            return None
        with self._lock:
            session = self._load(sid)
            if session is None:
                return None
            token = generate_csrf_token()
            session.attributes['csrf'] = token
            self._save(session)
            return token

    def revoke(self, sid: str) -> bool:
        '''Drop one session (logout, or an admin force-kick). True if it existed.'''
        if not sid:
            return False
        with self._lock:
            existed = self._load(sid) is not None
            self._delete(sid)
            return existed

    def revoke_principal(self, principal: str) -> int:
        '''Drop every session of a principal and return how many were revoked.

        This is the immediate-logout path for a password change or a group
        membership change: all devices lose their sessions at once.
        '''
        with self._lock:
            sids: set[str] = set()
            for store in self._layers():
                try:
                    sids.update(store.sids_for_principal(principal))
                except (OSError, sqlite3.Error):
                    pass
            for sid in sids:
                self._delete(sid)
            return len(sids)
