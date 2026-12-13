'''Tests for edesk.session: helpers, both storage layers, and the manager.'''

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / 'src'
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from edesk.session import (  # noqa: E402
    DEFAULT_ABSOLUTE_TIMEOUT,
    DEFAULT_HEARTBEAT_TIMEOUT,
    DEFAULT_IDLE_TIMEOUT,
    FileSessionStore,
    Session,
    SessionManager,
    SessionPolicy,
    SessionStatus,
    SessionStorageError,
    SqliteSessionStore,
    build_session_cookie,
    client_ip_prefix,
    generate_csrf_token,
    generate_session_id,
    hash_user_agent,
    session_cookie_for_https,
    session_cookie_for_loopback,
)


class FakeClock:
    '''A manually stepped clock; no test ever sleeps.'''

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class TestHelpers(unittest.TestCase):
    def test_session_id_has_256_bit_entropy(self) -> None:
        sid = generate_session_id()
        self.assertGreaterEqual(len(sid), 43)
        self.assertNotEqual(sid, generate_session_id())

    def test_csrf_tokens_are_unique(self) -> None:
        self.assertNotEqual(generate_csrf_token(), generate_csrf_token())

    def test_user_agent_hash_is_stable_and_distinct(self) -> None:
        self.assertEqual(hash_user_agent('UA/1'), hash_user_agent('UA/1'))
        self.assertNotEqual(hash_user_agent('UA/1'), hash_user_agent('UA/2'))

    def test_ipv4_prefix_is_24(self) -> None:
        self.assertEqual(client_ip_prefix('10.0.0.5'), '10.0.0.0')
        self.assertEqual(client_ip_prefix('10.0.0.99'), '10.0.0.0')
        self.assertEqual(client_ip_prefix('10.0.1.5'), '10.0.1.0')

    def test_ipv6_prefix_is_64(self) -> None:
        self.assertEqual(client_ip_prefix('2001:db8:abcd:12::1'), '2001:db8:abcd:12::')

    def test_invalid_ip_is_preserved_lowercased(self) -> None:
        self.assertEqual(client_ip_prefix('Not-An-IP'), 'not-an-ip')

    def test_https_cookie_string(self) -> None:
        self.assertEqual(
            session_cookie_for_https('SID'),
            '__Host-edesk-sid=SID; Path=/; HttpOnly; Secure; '
            'SameSite=Strict; Max-Age=1800',
        )

    def test_loopback_cookie_drops_host_and_secure(self) -> None:
        self.assertEqual(
            session_cookie_for_loopback('SID'),
            'edesk-sid=SID; Path=/; HttpOnly; SameSite=Strict; Max-Age=1800',
        )

    def test_build_session_cookie_session_cookie(self) -> None:
        value = build_session_cookie('X', secure=False, host_prefix=False, max_age=None)
        self.assertEqual(value, 'edesk-sid=X; Path=/; HttpOnly; SameSite=Strict')


class TestSessionRecord(unittest.TestCase):
    def test_round_trip(self) -> None:
        s = Session(sid='a', principal='alice', created_at=1.0, last_seen_at=2.0,
                    heartbeat_at=3.0, user_agent_hash='h', client_ip_prefix='p',
                    attributes={'role': 'admin'})
        back = Session.from_dict(json.loads(json.dumps(s.to_dict())))
        self.assertEqual(back.sid, 'a')
        self.assertEqual(back.attributes, {'role': 'admin'})
        self.assertFalse(back.revoked)

    def test_from_dict_tolerates_missing_keys(self) -> None:
        s = Session.from_dict({'sid': 'z'})
        self.assertEqual(s.principal, '')
        self.assertEqual(s.attributes, {})

    def test_policy_defaults(self) -> None:
        p = SessionPolicy()
        self.assertEqual(p.idle_timeout, DEFAULT_IDLE_TIMEOUT)
        self.assertEqual(p.absolute_timeout, DEFAULT_ABSOLUTE_TIMEOUT)
        self.assertEqual(p.heartbeat_timeout, DEFAULT_HEARTBEAT_TIMEOUT)
        self.assertEqual(DEFAULT_IDLE_TIMEOUT, 1800)
        self.assertEqual(DEFAULT_HEARTBEAT_TIMEOUT, 45)


class TestFileSessionStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name) / 'run'
        self.store = FileSessionStore(self.dir)

    def _sess(self, sid: str = 'sid1', principal: str = 'alice') -> Session:
        return Session(sid=sid, principal=principal, created_at=1.0,
                       last_seen_at=1.0, heartbeat_at=1.0)

    @unittest.skipUnless(os.name == "posix",
                         "NTFS cannot model 0700 directory modes")
    def test_dir_created_with_mode_0700(self) -> None:
        self.store.save(self._sess())
        self.assertTrue(self.dir.is_dir())
        self.assertEqual(os.stat(self.dir).st_mode & 0o777, 0o700)

    def test_save_load_delete(self) -> None:
        self.store.save(self._sess())
        loaded = self.store.load('sid1')
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.principal, 'alice')
        self.store.delete('sid1')
        self.assertIsNone(self.store.load('sid1'))

    def test_atomic_replace_leaves_no_temp(self) -> None:
        self.store.save(self._sess())
        leftovers = [p.name for p in self.dir.glob('*.tmp')]
        self.assertEqual(leftovers, [], 'os.replace must consume the temp file')

    def test_load_missing_returns_none(self) -> None:
        self.assertIsNone(self.store.load('nope'))

    def test_available_true_for_writable_dir(self) -> None:
        self.assertTrue(self.store.available())

    def test_sids_for_principal(self) -> None:
        self.store.save(self._sess('s1', 'alice'))
        self.store.save(self._sess('s2', 'alice'))
        self.store.save(self._sess('s3', 'bob'))
        self.assertEqual(sorted(self.store.sids_for_principal('alice')), ['s1', 's2'])

    @unittest.skipUnless(os.name == "posix",
                         "concurrent os.replace relies on flock, absent on Windows")
    def test_concurrent_saves_never_tear(self) -> None:
        errors: list[Exception] = []

        def worker(i: int) -> None:
            try:
                for _ in range(20):
                    self.store.save(self._sess('shared', 'p' + str(i)))
                    self.store.load('shared')
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertIsNotNone(self.store.load('shared'))
        self.assertEqual([p.name for p in self.dir.glob('*.tmp')], [])

class TestSqliteSessionStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.db = Path(self._tmp.name) / 'sessions.sqlite'
        self.store = SqliteSessionStore(self.db)
        self.addCleanup(self.store.close)

    def _sess(self, sid: str = 's1', principal: str = 'alice') -> Session:
        return Session(sid=sid, principal=principal, created_at=1.0,
                       last_seen_at=2.0, heartbeat_at=3.0,
                       attributes={'role': 'admin'})

    def test_save_load_delete(self) -> None:
        self.store.save(self._sess())
        loaded = self.store.load('s1')
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.attributes, {'role': 'admin'})
        self.store.delete('s1')
        self.assertIsNone(self.store.load('s1'))

    def test_wal_journal_mode_is_enabled(self) -> None:
        self.store.save(self._sess())
        conn = sqlite3.connect(str(self.db))
        try:
            mode = conn.execute('PRAGMA journal_mode').fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(str(mode).lower(), 'wal')

    def test_available_and_sids_for_principal(self) -> None:
        self.assertTrue(self.store.available())
        self.store.save(self._sess('a', 'alice'))
        self.store.save(self._sess('b', 'alice'))
        self.store.save(self._sess('c', 'bob'))
        self.assertEqual(sorted(self.store.sids_for_principal('alice')), ['a', 'b'])

    def test_load_missing_returns_none(self) -> None:
        self.assertIsNone(self.store.load('nope'))

    def test_concurrent_writers_serialise(self) -> None:
        errors: list[Exception] = []

        def worker(i: int) -> None:
            try:
                for n in range(15):
                    sid = 'w' + str(i) + '_' + str(n)
                    self.store.save(self._sess(sid, 'p' + str(i)))
                    self.store.load(sid)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(self.store.sids_for_principal('p0')), 15)

class TestSessionManager(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.run_dir = base / 'run'
        self.db = base / 'db.sqlite'
        self.clock = FakeClock(10000.0)
        self.mgr = SessionManager.open(
            run_dir=self.run_dir, db_path=self.db, clock=self.clock,
        )
        self.addCleanup(self.mgr.close)

    def test_create_and_validate_valid(self) -> None:
        s = self.mgr.create('alice', user_agent='UA/1', client_ip='10.0.0.5')
        got, status = self.mgr.validate(s.sid, user_agent='UA/1', client_ip='10.0.0.5')
        self.assertEqual(status, SessionStatus.VALID)
        self.assertIsNotNone(got)
        self.assertEqual(got.principal, 'alice')

    def test_validate_unknown_sid(self) -> None:
        got, status = self.mgr.validate('does-not-exist')
        self.assertIsNone(got)
        self.assertEqual(status, SessionStatus.NOT_FOUND)

    def test_both_layers_persist(self) -> None:
        s = self.mgr.create('alice')
        self.assertIsNotNone(FileSessionStore(self.run_dir).load(s.sid))
        durable = SqliteSessionStore(self.db)
        try:
            self.assertIsNotNone(durable.load(s.sid))
        finally:
            durable.close()

    def test_tmpfs_is_authoritative_reboot_logs_out(self) -> None:
        s = self.mgr.create('alice')
        for entry in self.run_dir.glob('*.json'):
            entry.unlink()
        got, status = self.mgr.validate(s.sid)
        self.assertEqual(status, SessionStatus.NOT_FOUND)
        durable = SqliteSessionStore(self.db)
        try:
            self.assertIsNotNone(durable.load(s.sid))
        finally:
            durable.close()

    def test_idle_expiry(self) -> None:
        s = self.mgr.create('alice')
        self.clock.advance(DEFAULT_IDLE_TIMEOUT + 1)
        got, status = self.mgr.validate(s.sid)
        self.assertEqual(status, SessionStatus.EXPIRED_IDLE)
        self.assertIsNone(self.mgr.get(s.sid))

    def test_absolute_expiry_checked_before_idle(self) -> None:
        s = self.mgr.create('alice')
        self.clock.advance(DEFAULT_ABSOLUTE_TIMEOUT + 1)
        got, status = self.mgr.validate(s.sid)
        self.assertEqual(status, SessionStatus.EXPIRED_ABSOLUTE)

    def test_heartbeat_expiry(self) -> None:
        s = self.mgr.create('alice')
        self.clock.advance(DEFAULT_HEARTBEAT_TIMEOUT + 1)
        got, status = self.mgr.validate(s.sid)
        self.assertEqual(status, SessionStatus.EXPIRED_HEARTBEAT)

    def test_heartbeat_refreshes_liveness(self) -> None:
        s = self.mgr.create('alice')
        # Step just inside the window, beat, then step just inside again: the
        # beat must reset the clock so the second window stays VALID. Kept
        # relative to the ceiling so tightening it can never leave the session
        # already-expired before the beat lands.
        self.clock.advance(DEFAULT_HEARTBEAT_TIMEOUT - 10)
        self.assertTrue(self.mgr.heartbeat(s.sid))
        self.clock.advance(DEFAULT_HEARTBEAT_TIMEOUT - 10)
        got, status = self.mgr.validate(s.sid)
        self.assertEqual(status, SessionStatus.VALID)

    def test_heartbeat_unknown_returns_false(self) -> None:
        self.assertFalse(self.mgr.heartbeat('nope'))

    def test_touch_updates_last_seen(self) -> None:
        s = self.mgr.create('alice')
        self.clock.advance(500)
        self.assertTrue(self.mgr.touch(s.sid))
        got = self.mgr.get(s.sid)
        self.assertEqual(got.last_seen_at, 10500.0)

    def test_rotate_mints_new_sid_and_destroys_old(self) -> None:
        s = self.mgr.create('alice', user_agent='UA/1', attributes={'role': 'admin'})
        new = self.mgr.rotate(s.sid)
        self.assertIsNotNone(new)
        self.assertNotEqual(new.sid, s.sid)
        self.assertEqual(new.attributes, {'role': 'admin'})
        self.assertEqual(new.user_agent_hash, s.user_agent_hash)
        self.assertIsNone(self.mgr.get(s.sid))
        got, status = self.mgr.validate(new.sid, user_agent='UA/1')
        self.assertEqual(status, SessionStatus.VALID)

    def test_rotate_unknown_returns_none(self) -> None:
        self.assertIsNone(self.mgr.rotate('nope'))

    def test_renew_csrf_rotates_token_in_place(self) -> None:
        s = self.mgr.create('alice', attributes={'admin': True, 'csrf': 'old-token'})
        fresh = self.mgr.renew_csrf(s.sid)
        self.assertTrue(fresh)
        self.assertNotEqual(fresh, 'old-token')
        got = self.mgr.get(s.sid)
        self.assertEqual(got.attributes['csrf'], fresh)
        self.assertTrue(got.attributes['admin'])   # sibling attributes survive
        self.assertEqual(got.sid, s.sid)           # same session, same sid
        self.assertNotEqual(self.mgr.renew_csrf(s.sid), fresh)  # every call mints new

    def test_renew_csrf_unknown_or_empty_sid(self) -> None:
        self.assertIsNone(self.mgr.renew_csrf('nope'))
        self.assertIsNone(self.mgr.renew_csrf(''))

    def test_revoke_logs_out(self) -> None:
        s = self.mgr.create('alice')
        self.assertTrue(self.mgr.revoke(s.sid))
        got, status = self.mgr.validate(s.sid)
        self.assertEqual(status, SessionStatus.NOT_FOUND)
        self.assertFalse(self.mgr.revoke(s.sid))

    def test_revoked_flag_session_is_rejected(self) -> None:
        s = self.mgr.create('alice')
        s.revoked = True
        FileSessionStore(self.run_dir).save(s)
        got, status = self.mgr.validate(s.sid)
        self.assertEqual(status, SessionStatus.REVOKED)
        self.assertEqual(got.sid, s.sid)
        self.assertIsNone(self.mgr.get(s.sid))

    def test_revoke_principal_logs_out_every_device(self) -> None:
        a1 = self.mgr.create('alice')
        a2 = self.mgr.create('alice')
        b1 = self.mgr.create('bob')
        count = self.mgr.revoke_principal('alice')
        self.assertEqual(count, 2)
        self.assertIsNone(self.mgr.get(a1.sid))
        self.assertIsNone(self.mgr.get(a2.sid))
        self.assertIsNotNone(self.mgr.get(b1.sid))

    def test_user_agent_mismatch_marks_hijack(self) -> None:
        s = self.mgr.create('alice', user_agent='UA/1')
        got, status = self.mgr.validate(s.sid, user_agent='UA/2')
        self.assertEqual(status, SessionStatus.HIJACK_SUSPECT)
        self.assertTrue(got.suspicious)

    def test_ip_prefix_change_marks_hijack(self) -> None:
        s = self.mgr.create('alice', client_ip='10.0.0.5')
        got, status = self.mgr.validate(s.sid, client_ip='10.0.9.5')
        self.assertEqual(status, SessionStatus.HIJACK_SUSPECT)

    def test_same_subnet_ip_is_not_hijack(self) -> None:
        s = self.mgr.create('alice', client_ip='10.0.0.5')
        got, status = self.mgr.validate(s.sid, client_ip='10.0.0.99')
        self.assertEqual(status, SessionStatus.VALID)

    def test_construction_touches_no_filesystem(self) -> None:
        base = Path(self._tmp.name)
        run = base / 'lazy_run'
        db = base / 'lazy_db.sqlite'
        mgr = SessionManager.open(run_dir=run, db_path=db)
        self.addCleanup(mgr.close)
        self.assertFalse(run.exists())
        self.assertFalse(db.exists())

    def test_primary_unwritable_degrades_to_durable(self) -> None:
        blocker = Path(self._tmp.name) / 'blocker'
        blocker.write_text('not a directory')
        bad_run = blocker / 'run'
        mgr = SessionManager.open(run_dir=bad_run, db_path=self.db, clock=self.clock)
        self.addCleanup(mgr.close)
        s = mgr.create('alice')
        self.assertNotEqual(mgr.degraded, '')
        got, status = mgr.validate(s.sid)
        self.assertEqual(status, SessionStatus.VALID)
        self.assertIsNotNone(got)

    def test_both_layers_unwritable_raises(self) -> None:
        blocker = Path(self._tmp.name) / 'blocker2'
        blocker.write_text('x')
        mgr = SessionManager.open(
            run_dir=blocker / 'run', db_path=blocker / 'db.sqlite', clock=self.clock,
        )
        self.addCleanup(mgr.close)
        with self.assertRaises(SessionStorageError):
            mgr.create('alice')


if __name__ == '__main__':
    unittest.main()
