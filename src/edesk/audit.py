"""Append-only audit trail: JSON Lines, redacted *before* it reaches the disk.

Why this is not ``logging``
---------------------------
Operational logs answer "what did the process do"; the audit trail answers "who
did what to which resource, and were they allowed to". Those two have different
lifetimes, different readers and different failure modes, so edesk keeps
them in separate sinks and separate files. This module therefore **does not
import :mod:`logging` at all**: no handler chain, no formatter, no propagation.
An audit record is one JSON object on one line, appended, optionally fsync-ed,
and rotated by size.

Design decisions (each one deliberate)
--------------------------------------
1. **Redaction happens in the producer, before the enqueue.** Once a secret is
   in the queue it is already in process memory and one bug away from the file;
   a post-hoc filter would have to re-read and rewrite history.
   :class:`Redactor` runs synchronously inside :meth:`AuditLog.record`, so the
   object handed to the writer thread is already clean. The rule table is data
   (:data:`DEFAULT_RULES`), not code: adding a vendor token shape is a
   one-line change and needs no new call site.
2. **Bounded queue + one dedicated writer thread.** The producer side is
   ``queue.SimpleQueue.put`` -- one lock acquisition and one deque append. It is
   O(1) and cannot block on I/O, so calling it straight from an aiohttp handler
   never stalls the event loop. We deliberately do *not* use
   ``loop.run_in_executor`` on the hot path: the default executor is a shared,
   bounded ``ThreadPoolExecutor``, and a wedged eMMC/SD card would eat its
   workers and starve every other blocking call in L1. A dedicated thread
   isolates audit I/O, which is exactly the split the standard library's
   ``logging.handlers.QueueHandler`` / ``QueueListener`` pair uses. This is the
   only asyncio-safe strategy that needs neither a third-party dependency nor a
   per-record thread hop.
3. **Dropping beats blocking.** If the writer falls behind by more than
   ``max_pending`` records, new records are dropped and
   :attr:`AuditLog.dropped_records` grows. A panel that freezes because the
   audit disk is full is a worse outage than a gap in the trail -- and the gap
   is *counted*, not silent, so L1 can surface it on the health endpoint.
4. **Size-based rotation, not time-based.** Target boards have 16-64 GB of
   flash and no logrotate; a byte ceiling (``max_bytes`` x ``backup_count``)
   makes the worst-case disk cost of the trail a number you can state at review
   time. Time-based rotation on a device that may sit idle for weeks produces
   either hundreds of empty files or none at all.
5. **Short JSON keys.** ``ts``/``user``/``ip``/``sid`` rather than
   ``timestamp``/``username``/``source_ip``/``session_id``: the trail is the one
   file that grows forever, and ~25 bytes per line is ~25 MB per million events
   on a device where that is a real fraction of the storage budget. The mapping
   is written down once, here, instead of being rediscovered by every reader.

Threading contract
------------------
:meth:`AuditLog.record` is safe from any thread. The sink, in contrast, is only
ever touched by the writer thread (or by the caller while the log is not
started); :class:`FileAuditSink` still takes an internal lock, so sharing one
sink between two logs cannot interleave a partial line.

Nothing here reads :mod:`edesk.config`. Every number is a constructor
parameter, so the configuration layer can move without touching this module.
"""

from __future__ import annotations

import json
import os
import queue
import re
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any

__all__ = [
    "AUDIT_SCHEMA_VERSION",
    "DEFAULT_RULES",
    "MASK",
    "SENSITIVE_KEY_PATTERN",
    "AuditLog",
    "AuditRecord",
    "AuditResult",
    "AuditSink",
    "FileAuditSink",
    "NullSink",
    "RedactionRule",
    "Redactor",
    "format_timestamp",
]

#: Bumped only when the *meaning* of an existing key changes. Adding a key is
#: not a schema change: readers of JSON Lines must tolerate unknown keys.
AUDIT_SCHEMA_VERSION = 1

#: The single fixed mask. A constant (not a per-rule string) so that grepping
#: the trail for leaked material is one pattern, and so that an observer cannot
#: tell a password field from a token field by the shape of the mask.
MASK = "***REDACTED***"

#: Key names that always lose their value, whatever it is. Matched against a
#: normalised key (lowercased, every run of non-alphanumerics collapsed to
#: ``_``) with ``(?:^|_)`` boundaries, so ``mapping`` does not trip on ``pin``
#: and ``keyboard`` does not trip on ``key``.
SENSITIVE_KEY_PATTERN = re.compile(
    r"(?:^|_)(?:"
    r"pass(?:word|wd|phrase)?|pwd|secret(?:s)?|token(?:s)?|"
    r"api_?key(?:s)?|access_?key(?:s)?|secret_?key(?:s)?|private_?key(?:s)?|"
    r"session_?token(?:s)?|auth_?token(?:s)?|refresh_?token(?:s)?|"
    r"cookie(?:s)?|authorization|credentials?|otp|totp|pin|pins|"
    r"keytab|shadow|bearer|signature|ssh_?key(?:s)?"
    r")(?:$|_)"
)

_KEY_SEPARATOR = re.compile(r"[^a-z0-9]+")


class AuditResult(str, Enum):
    """Outcome of an audited action. Exactly three values, on purpose.

    ``DENIED`` is an authorisation decision (the panel refused); ``ERROR`` is a
    failure while carrying the action out. Keeping them apart is what makes the
    trail useful for spotting someone probing for privileges they do not have.
    """

    SUCCESS = "success"
    DENIED = "denied"
    ERROR = "error"


#: Accepted string spellings of :class:`AuditResult`, frozen once.
RESULT_VALUES = frozenset(item.value for item in AuditResult)


def format_timestamp(epoch_seconds: float) -> str:
    """Render UNIX epoch seconds as UTC ISO-8601 with a ``Z`` suffix.

    ``datetime.isoformat()`` would emit ``+00:00``; ``Z`` is the same instant,
    shorter, and what ``jq``, ``grep`` and JavaScript ``Date`` all expect.
    Millisecond precision is enough to order events on a single-core board and
    keeps the line short.
    """
    moment = datetime.fromtimestamp(epoch_seconds, tz=timezone.utc)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Canonical event types
# ---------------------------------------------------------------------------
#
# Plain strings, not an enum and not an account/registry system: the trail must
# tolerate a brand-new event with no code change on the reader side, exactly as
# it tolerates an unknown key. This is the agreed v1 vocabulary; record() takes
# any string and never rejects an unknown one.

EVENT_AUTH_LOGIN_SUCCESS = 'auth.login.success'
EVENT_AUTH_LOGIN_FAILURE = 'auth.login.failure'
EVENT_AUTH_LOGOUT = 'auth.logout'
EVENT_AUTH_SESSION_ROTATED = 'auth.session.rotated'
EVENT_AUTH_SESSION_HIJACK_SUSPECT = 'auth.session.hijack_suspect'
EVENT_AUTH_CSRF_RENEWED = 'auth.session.csrf_renewed'
EVENT_AUTHZ_DENIED = 'authz.denied'
EVENT_SYSTEM_NETPLAN_APPLY = 'system.netplan.apply'
EVENT_SYSTEM_WIFI_PROFILE_ADD = 'system.wifi.profile_add'
EVENT_SYSTEM_WIFI_PROFILE_DELETE = 'system.wifi.profile_delete'
EVENT_SYSTEM_WIFI_HOTSPOT_UP = 'system.wifi.hotspot_up'
EVENT_SYSTEM_WIFI_HOTSPOT_DOWN = 'system.wifi.hotspot_down'
EVENT_SYSTEM_WIFI_BOOT_GUARD_PHASE = 'system.wifi.boot_guard_phase'
EVENT_SYSTEM_BLUETOOTH_TOGGLE = 'system.bluetooth.toggle'
EVENT_FS_WRITE = 'fs.write'
EVENT_FS_MKDIR = 'fs.mkdir'
EVENT_FS_RENAME = 'fs.rename'
EVENT_FS_DELETE = 'fs.delete'
EVENT_FS_COPY = 'fs.copy'
EVENT_FS_MOVE = 'fs.move'
EVENT_TERM_OPEN = 'term.open'
EVENT_TERM_COMMAND = 'term.command'
EVENT_TERM_CLOSE = 'term.close'
EVENT_CONFIG_ACL_CHANGED = 'config.acl_changed'
EVENT_CONFIG_PANEL_SETTINGS_CHANGED = 'config.panel_settings_changed'
EVENT_PANEL_STARTUP = 'panel.startup'
EVENT_PANEL_SHUTDOWN = 'panel.shutdown'
EVENT_PANEL_CERT_ROTATED = 'panel.cert.rotated'
EVENT_PANEL_CERT_EXPIRED = 'panel.cert_expired'

#: The concrete v1 vocabulary. system.unit.*, system.ufw.*, system.time.*,
#: system.power.* and system.wifi.* are open families (for example
#: system.power.reboot or system.ufw.disable); is_known_event accepts
#: anything under those prefixes.
EVENT_TYPES: frozenset[str] = frozenset({
    EVENT_AUTH_LOGIN_SUCCESS,
    EVENT_AUTH_LOGIN_FAILURE,
    EVENT_AUTH_LOGOUT,
    EVENT_AUTH_SESSION_ROTATED,
    EVENT_AUTH_SESSION_HIJACK_SUSPECT,
    EVENT_AUTHZ_DENIED,
    EVENT_SYSTEM_NETPLAN_APPLY,
    EVENT_SYSTEM_WIFI_PROFILE_ADD,
    EVENT_SYSTEM_WIFI_PROFILE_DELETE,
    EVENT_SYSTEM_WIFI_HOTSPOT_UP,
    EVENT_SYSTEM_WIFI_HOTSPOT_DOWN,
    EVENT_SYSTEM_WIFI_BOOT_GUARD_PHASE,
    EVENT_SYSTEM_BLUETOOTH_TOGGLE,
    EVENT_FS_WRITE,
    EVENT_FS_MKDIR,
    EVENT_FS_RENAME,
    EVENT_FS_DELETE,
    EVENT_FS_COPY,
    EVENT_FS_MOVE,
    EVENT_TERM_OPEN,
    EVENT_TERM_COMMAND,
    EVENT_TERM_CLOSE,
    EVENT_CONFIG_ACL_CHANGED,
    EVENT_CONFIG_PANEL_SETTINGS_CHANGED,
    EVENT_PANEL_STARTUP,
    EVENT_PANEL_SHUTDOWN,
    EVENT_PANEL_CERT_ROTATED,
    EVENT_PANEL_CERT_EXPIRED,
})

#: Open event families: any prefix + action is a known event.
_EVENT_PREFIXES: tuple[str, ...] = (
    'system.unit.',
    'system.ufw.',
    'system.time.',
    'system.power.',
    'system.wifi.',
)


def is_known_event(event: str) -> bool:
    '''Return True when event belongs to the agreed v1 vocabulary.

    Advisory only: AuditLog.record never refuses an unknown event, this lets
    operators lint their call sites from a test.
    '''
    return event in EVENT_TYPES or event.startswith(_EVENT_PREFIXES)


# ---------------------------------------------------------------------------
# Redaction: the rule table is data, not code
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RedactionRule:
    '''One declarative redaction rule.

    A rule can fire in two independent ways:

    * key_pattern -- searched against the normalised mapping key (lowercased,
      every run of non-alphanumerics collapsed to a single underscore). Use it
      for a field whose name is sensitive whatever the value is.
    * value_pattern -- searched against any string leaf, including each element
      of a command argv. Use it for a shape that betrays a secret even under an
      innocuous key: a PEM block, a bearer header, a --password=hunter2 argument.

    Both patterns are optional; a rule with neither is inert. Because the table
    is data (DEFAULT_RULES), adding a vendor token shape is a one-line change
    and needs no new call site.
    '''

    name: str
    key_pattern: re.Pattern[str] | None = None
    value_pattern: re.Pattern[str] | None = None


#: Value shapes that betray a secret under any key. Key-name masking is driven
#: by SENSITIVE_KEY_PATTERN (defined above); these rules cover the cases where
#: the value itself is the giveaway.
DEFAULT_RULES: tuple[RedactionRule, ...] = (
    RedactionRule(
        name='pem-private-key',
        value_pattern=re.compile(r'-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----'),
    ),
    RedactionRule(
        name='authorization-header',
        value_pattern=re.compile(
            r'(?i)\b(?:bearer|basic|token)\s+[A-Za-z0-9._~+/=-]{8,}'
        ),
    ),
    RedactionRule(
        name='inline-credential',
        value_pattern=re.compile(
            r'(?i)(?:password|passwd|pwd|passphrase|token|secret|api_?key|'
            r'access_?key|secret_?key|private_?key|authorization|otp|totp|pin)'
            r'[=:]\S+'
        ),
    ),
)


class Redactor:
    '''Recursively strips secrets from a value before it is enqueued.

    Mappings, sequences and strings are walked; scalars that cannot carry a
    recognisable secret shape (int, float, bool, None) pass through. A mapping
    key is masked when its normalised form matches the key pattern (default
    SENSITIVE_KEY_PATTERN) or any rule key_pattern; a string leaf is masked when
    any rule value_pattern searches it. On a hit the whole value becomes MASK: a
    partial mask would still leak length and structure, which is half the secret.

    The Redactor is immutable and side-effect free, so one instance is shared by
    every AuditLog and is safe to call from any thread.
    '''

    __slots__ = ('_rules', '_mask', '_key_pattern')

    def __init__(
        self,
        rules: Iterable[RedactionRule] = DEFAULT_RULES,
        *,
        mask: str = MASK,
        key_pattern: re.Pattern[str] = SENSITIVE_KEY_PATTERN,
    ) -> None:
        self._rules = tuple(rules)
        self._mask = mask
        self._key_pattern = key_pattern

    @property
    def rules(self) -> tuple[RedactionRule, ...]:
        return self._rules

    @staticmethod
    def _normalise_key(key: Any) -> str:
        return _KEY_SEPARATOR.sub('_', str(key).lower()).strip('_')

    def _key_is_sensitive(self, normalised: str) -> bool:
        if self._key_pattern.search(normalised):
            return True
        return any(
            rule.key_pattern is not None and rule.key_pattern.search(normalised)
            for rule in self._rules
        )

    def _value_is_sensitive(self, text: str) -> bool:
        return any(
            rule.value_pattern is not None and rule.value_pattern.search(text)
            for rule in self._rules
        )

    def redact(self, value: Any) -> Any:
        '''Return a JSON-friendly copy of value with every secret masked.'''
        if isinstance(value, Mapping):
            redacted: dict[str, Any] = {}
            for key, item in value.items():
                normalised = self._normalise_key(key)
                if self._key_is_sensitive(normalised):
                    redacted[str(key)] = self._mask
                else:
                    redacted[str(key)] = self.redact(item)
            return redacted
        if isinstance(value, (bytes, bytearray)):
            value = bytes(value).decode('utf-8', 'replace')
        if isinstance(value, str):
            return self._mask if self._value_is_sensitive(value) else value
        if isinstance(value, (list, tuple)):
            return [self.redact(item) for item in value]
        if isinstance(value, (set, frozenset)):
            return [self.redact(item) for item in sorted(value, key=repr)]
        return value

    def redact_argv(self, argv: Sequence[str]) -> list[str]:
        '''Redact a command vector element by element.

        argv normally reaches the trail through detail (for example
        {'argv': ['userdel', '--password=x', 'bob']}), but this helper makes the
        intent explicit at the call site and guarantees a list result.
        '''
        return [self.redact(str(argument)) for argument in argv]


# ---------------------------------------------------------------------------
# The record and the sinks
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AuditRecord:
    '''One immutable audit event, ready to serialise to a single JSON line.

    detail is expected to be already redacted (the Redactor runs inside
    AuditLog.record before the record is built). The short keys used by to_dict
    are documented once in the module docstring.
    '''

    event: str
    result: AuditResult = AuditResult.SUCCESS
    timestamp: float = 0.0
    actor: str | None = None
    sid: str | None = None
    ip: str | None = None
    resource: str | None = None
    detail: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if not self.event or not isinstance(self.event, str):
            raise ValueError('audit event must be a non-empty string')
        result = self.result
        if not isinstance(result, AuditResult):
            if result not in RESULT_VALUES:
                raise ValueError('unknown audit result: ' + repr(result))
            object.__setattr__(self, 'result', AuditResult(result))
        if self.detail is None:
            object.__setattr__(self, 'detail', {})

    def to_dict(self) -> dict[str, Any]:
        '''Return the short-key dict that to_json_line serialises.

        None and empty fields are omitted so an idle event stays about 60 bytes.
        '''
        payload: dict[str, Any] = {
            'v': AUDIT_SCHEMA_VERSION,
            'ts': format_timestamp(self.timestamp),
            'ev': self.event,
            'res': self.result.value,
        }
        if self.actor is not None:
            payload['user'] = self.actor
        if self.sid is not None:
            payload['sid'] = self.sid
        if self.ip is not None:
            payload['ip'] = self.ip
        if self.resource is not None:
            payload['obj'] = self.resource
        if self.detail:
            payload['d'] = dict(self.detail)
        return payload

    def to_json_line(self) -> str:
        '''Serialise to one line of JSON with no trailing newline.'''
        return json.dumps(
            self.to_dict(), ensure_ascii=False, separators=(',', ':')
        )


class AuditWriteError(RuntimeError):
    '''Raised by the synchronous path when a record could not be persisted.

    Sensitive actions must fail closed. When AuditLog.record_sync raises this,
    the caller must refuse the action (reboot, ufw disable, userdel, ...) rather
    than carry it out un-audited. The asynchronous AuditLog.record never raises:
    it drops and counts instead, the right trade for high-volume events.
    '''


class AuditSink(ABC):
    '''Where a serialised record lands.

    A sink is only ever touched by the writer thread or by a synchronous
    AuditLog.record_sync call, so implementations take their own lock to make
    those two paths mutually exclusive and never interleave a partial line.
    '''

    __slots__ = ()

    @abstractmethod
    def emit(self, record: AuditRecord) -> None:
        '''Persist one record. May raise; the caller decides how to react.'''

    def flush(self) -> None:
        '''Push buffered data to stable storage. Default: no-op.'''

    def close(self) -> None:
        '''Release resources. Default: flush.'''
        self.flush()


class NullSink(AuditSink):
    '''Discards every record.

    Used by tests and as the degradation target when the trail is switched off or
    the log directory is unwritable: the panel keeps running and the health
    endpoint can still report that auditing is degraded.
    '''

    __slots__ = ('_count',)

    def __init__(self) -> None:
        self._count = 0

    def emit(self, record: AuditRecord) -> None:
        self._count += 1

    @property
    def count(self) -> int:
        '''How many records reached the sink, handy for assertions.'''
        return self._count


def systemd_cat_mirror(
    identifier: str = 'edesk-audit',
    *,
    command: Sequence[str] = ('systemd-cat',),
    timeout: float = 2.0,
) -> Callable[[str], None]:
    '''Build a best-effort journald mirror for FileAuditSink.

    The returned callable pipes one line to systemd-cat -t identifier so the
    trail is also queryable via journalctl -t edesk-audit. Every failure
    (binary missing, timeout, non-zero exit) is swallowed by the sink: journald
    mirroring must never take the primary file trail down with it. subprocess is
    imported lazily so a board that never mirrors pays nothing.
    '''

    def mirror(line: str) -> None:
        import subprocess

        subprocess.run(
            [*command, '-t', identifier],
            input=line.encode('utf-8'),
            timeout=timeout,
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    return mirror


class FileAuditSink(AuditSink):
    '''Append-only JSON Lines sink with size-based rotation.

    Operational target (paths are injected, never hardcoded here): write to
    /var/log/edesk/audit.log as 0640 root:edesk-audit so the service user
    can append but not read the trail back, and pass mirror=systemd_cat_mirror()
    to duplicate every line into journald. The owner/group split is a deployment
    concern (chown needs root); this class only sets the mode bits.

    Rotation is by size: when the current file would exceed max_bytes the chain
    path -> path.1 -> ... -> path.backup_count shifts and the oldest backup is
    dropped, bounding the worst-case disk cost to max_bytes * (backup_count + 1).
    In production, rotation is logrotate's job (a /etc/logrotate.d/edesk
    snippet ships with the deployment); this built-in rotation is the fallback
    for a board with no logrotate, and its path.N naming and append-in-place
    behaviour are deliberately copytruncate-compatible so the two never fight.

    Degradation: if the target directory cannot be created or the file cannot be
    opened, emit raises OSError. Construct a NullSink-backed AuditLog instead when
    the trail must never take the panel down; the constructor itself never
    touches the filesystem, so importing and wiring it is always safe.
    '''

    __slots__ = (
        '_path', '_max_bytes', '_backup_count', '_fsync', '_file_mode',
        '_encoding', '_mirror', '_lock', '_written',
    )

    def __init__(
        self,
        path: os.PathLike[str] | str,
        *,
        max_bytes: int = 5 * 1024 * 1024,
        backup_count: int = 3,
        fsync: bool = False,
        file_mode: int = 0o640,
        encoding: str = 'utf-8',
        mirror: Callable[[str], None] | None = None,
    ) -> None:
        self._path = Path(path)
        self._max_bytes = int(max_bytes)
        self._backup_count = int(backup_count)
        self._fsync = bool(fsync)
        self._file_mode = file_mode
        self._encoding = encoding
        self._mirror = mirror
        self._lock = threading.Lock()
        self._written = 0

    @property
    def path(self) -> Path:
        return self._path

    @property
    def written(self) -> int:
        return self._written

    def emit(self, record: AuditRecord) -> None:
        line = record.to_json_line() + '\n'
        data = line.encode(self._encoding)
        with self._lock:
            self._rotate_if_needed(len(data))
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open('a', encoding=self._encoding) as handle:
                handle.write(line)
                if self._fsync:
                    handle.flush()
                    os.fsync(handle.fileno())
            self._apply_mode()
            self._written += 1
        # Mirroring runs outside the lock and is best effort: a journald outage
        # must never stall or fail the primary file write.
        if self._mirror is not None:
            try:
                self._mirror(line.rstrip('\n'))
            except Exception:
                pass

    def flush(self) -> None:
        # Every emit opens, appends and closes, so nothing is buffered; the
        # method exists for interface symmetry and future buffered sinks.
        return None

    def _apply_mode(self) -> None:
        try:
            os.chmod(self._path, self._file_mode)
        except OSError:
            # A read-only mount or an odd umask must not fail the audit write.
            pass

    def _rotate_if_needed(self, incoming_bytes: int) -> None:
        if self._max_bytes <= 0 or self._backup_count <= 0:
            return
        try:
            size = self._path.stat().st_size
        except OSError:
            size = 0
        if size + incoming_bytes <= self._max_bytes:
            return
        name = self._path.name
        oldest = self._path.with_name(name + '.' + str(self._backup_count))
        if oldest.exists():
            oldest.unlink()
        for index in range(self._backup_count - 1, 0, -1):
            src = self._path.with_name(name + '.' + str(index))
            if src.exists():
                src.replace(self._path.with_name(name + '.' + str(index + 1)))
        self._path.replace(self._path.with_name(name + '.1'))


# ---------------------------------------------------------------------------
# The log: bounded queue + one dedicated writer thread
# ---------------------------------------------------------------------------

#: In-band shutdown marker for the writer thread SimpleQueue.
_SENTINEL = object()


class AuditLog:
    '''Producer-side facade: redact, enqueue, hand off to one writer thread.

    Two write paths, deliberately:

    * record -- asynchronous, O(1), never blocks. Used for the firehose of
      ordinary events. When more than max_pending records are waiting on the
      writer the new record is dropped and dropped_records grows; a panel that
      freezes because the audit disk is wedged is a worse outage than a counted
      gap in the trail.
    * record_sync -- synchronous, writes straight to the sink under the sink lock
      and raises AuditWriteError on failure. This is the fail-closed path for
      sensitive actions: if it raises, refuse the action.

    Redaction runs synchronously inside both, so the object handed to the writer
    thread is already clean. record is safe from any thread.
    '''

    __slots__ = (
        '_sink', '_redactor', '_max_pending', '_clock', '_queue', '_thread',
        '_lifecycle_lock', '_counter_lock', '_enqueued', '_written',
        '_dropped', '_failed',
    )

    def __init__(
        self,
        sink: AuditSink,
        *,
        redactor: Redactor | None = None,
        max_pending: int = 1024,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._sink = sink
        self._redactor = redactor if redactor is not None else Redactor()
        self._max_pending = int(max_pending)
        self._clock = clock
        self._queue: queue.SimpleQueue[Any] = queue.SimpleQueue()
        self._thread: threading.Thread | None = None
        self._lifecycle_lock = threading.Lock()
        self._counter_lock = threading.Lock()
        self._enqueued = 0
        self._written = 0
        self._dropped = 0
        self._failed = 0

    def start(self) -> 'AuditLog':
        '''Start the dedicated writer thread (idempotent). Returns self.'''
        with self._lifecycle_lock:
            if self._thread is not None and self._thread.is_alive():
                return self
            self._thread = threading.Thread(
                target=self._run, name='edesk-audit', daemon=True
            )
            self._thread.start()
        return self

    def stop(self, timeout: float = 5.0) -> None:
        '''Signal the writer to finish, drain the queue, flush the sink.

        The sentinel is queued after every pending record, so a clean stop writes
        the whole backlog before the thread exits.
        '''
        with self._lifecycle_lock:
            thread = self._thread
            self._thread = None
        if thread is not None and thread.is_alive():
            self._queue.put(_SENTINEL)
            thread.join(timeout)
        self._drain()
        self._sink.flush()

    def __enter__(self) -> 'AuditLog':
        return self.start()

    def __exit__(self, *exc_info: object) -> bool:
        self.stop()
        return False

    def record(
        self,
        event: str,
        result: AuditResult | str = AuditResult.SUCCESS,
        *,
        actor: str | None = None,
        sid: str | None = None,
        ip: str | None = None,
        resource: str | None = None,
        detail: Mapping[str, Any] | None = None,
        timestamp: float | None = None,
    ) -> bool:
        '''Redact and enqueue one event. True if queued, False if dropped.

        Never blocks and never raises: this is the high-volume path. The durable
        back-pressure counter is dropped_records.
        '''
        if self._queue.qsize() >= self._max_pending:
            with self._counter_lock:
                self._dropped += 1
            return False
        built = self._build(
            event, result, actor=actor, sid=sid, ip=ip, resource=resource,
            detail=detail, timestamp=timestamp,
        )
        self._queue.put(built)
        with self._counter_lock:
            self._enqueued += 1
        return True

    def record_sync(
        self,
        event: str,
        result: AuditResult | str = AuditResult.SUCCESS,
        *,
        actor: str | None = None,
        sid: str | None = None,
        ip: str | None = None,
        resource: str | None = None,
        detail: Mapping[str, Any] | None = None,
        timestamp: float | None = None,
    ) -> AuditRecord:
        '''Redact and write one event synchronously; fail closed.

        Bypasses the queue and calls the sink directly under the sink lock. On any
        sink error it raises AuditWriteError so a sensitive action can be refused
        instead of proceeding un-audited. Returns the written record.
        '''
        built = self._build(
            event, result, actor=actor, sid=sid, ip=ip, resource=resource,
            detail=detail, timestamp=timestamp,
        )
        try:
            self._sink.emit(built)
        except Exception as exc:
            with self._counter_lock:
                self._failed += 1
            raise AuditWriteError(
                'audit write failed for event ' + repr(event)
            ) from exc
        with self._counter_lock:
            self._written += 1
        return built

    @property
    def dropped_records(self) -> int:
        '''How many records were discarded because the queue was full.'''
        with self._counter_lock:
            return self._dropped

    @property
    def written_records(self) -> int:
        with self._counter_lock:
            return self._written

    @property
    def failed_records(self) -> int:
        with self._counter_lock:
            return self._failed

    @property
    def enqueued_records(self) -> int:
        with self._counter_lock:
            return self._enqueued

    @property
    def pending(self) -> int:
        '''Records waiting on the writer thread right now.'''
        return self._queue.qsize()

    def stats(self) -> dict[str, int]:
        '''A snapshot of every counter, for the health endpoint.'''
        with self._counter_lock:
            return {
                'enqueued': self._enqueued,
                'written': self._written,
                'dropped': self._dropped,
                'failed': self._failed,
                'pending': self._queue.qsize(),
            }

    def _build(
        self,
        event: str,
        result: AuditResult | str,
        *,
        actor: str | None,
        sid: str | None,
        ip: str | None,
        resource: str | None,
        detail: Mapping[str, Any] | None,
        timestamp: float | None,
    ) -> AuditRecord:
        clean = self._redactor.redact(dict(detail)) if detail else {}
        resolved = result if isinstance(result, AuditResult) else AuditResult(result)
        moment = self._clock() if timestamp is None else float(timestamp)
        return AuditRecord(
            event=event, result=resolved, timestamp=moment, actor=actor,
            sid=sid, ip=ip, resource=resource, detail=clean,
        )

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is _SENTINEL:
                break
            self._emit(item)

    def _drain(self) -> None:
        while True:
            try:
                item = self._queue.get(block=False)
            except queue.Empty:
                break
            if item is _SENTINEL:
                continue
            self._emit(item)

    def _emit(self, record: AuditRecord) -> None:
        try:
            self._sink.emit(record)
        except Exception:
            with self._counter_lock:
                self._failed += 1
        else:
            with self._counter_lock:
                self._written += 1
