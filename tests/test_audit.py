'''Tests for edesk.audit: redaction, records, sinks and the bounded log.'''

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / 'src'
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from edesk.audit import (  # noqa: E402
    AUDIT_SCHEMA_VERSION,
    DEFAULT_RULES,
    MASK,
    AuditLog,
    AuditRecord,
    AuditResult,
    AuditSink,
    AuditWriteError,
    FileAuditSink,
    NullSink,
    RedactionRule,
    Redactor,
    RESULT_VALUES,
    format_timestamp,
    is_known_event,
    systemd_cat_mirror,
)


class RecordingSink(AuditSink):
    '''Collects records in memory; optionally fails on demand.'''

    def __init__(self, fail: bool = False) -> None:
        self.records: list[AuditRecord] = []
        self.fail = fail
        self.lock = threading.Lock()

    def emit(self, record: AuditRecord) -> None:
        if self.fail:
            raise OSError('simulated disk full')
        with self.lock:
            self.records.append(record)


class TestRedactor(unittest.TestCase):
    def setUp(self) -> None:
        self.r = Redactor()

    def test_password_key_is_masked(self) -> None:
        self.assertEqual(self.r.redact({'password': 'hunter2'}), {'password': MASK})

    def test_token_and_secret_keys_are_masked(self) -> None:
        out = self.r.redact({'auth_token': 'a', 'client_secret': 'b', 'otp': '1'})
        self.assertEqual(out, {'auth_token': MASK, 'client_secret': MASK, 'otp': MASK})

    def test_camel_case_api_key_normalises_and_masks(self) -> None:
        self.assertEqual(self.r.redact({'apiKey': 'x'}), {'apiKey': MASK})

    def test_keyboard_is_not_masked(self) -> None:
        self.assertEqual(self.r.redact({'keyboard': 'qwerty'}), {'keyboard': 'qwerty'})

    def test_mapping_is_not_masked_by_pin(self) -> None:
        self.assertEqual(self.r.redact({'mapping': 'x'}), {'mapping': 'x'})

    def test_pin_key_is_masked(self) -> None:
        self.assertEqual(self.r.redact({'pin': '1234'}), {'pin': MASK})

    def test_nested_mapping_is_walked(self) -> None:
        out = self.r.redact({'user': {'name': 'bob', 'password': 'x'}})
        self.assertEqual(out, {'user': {'name': 'bob', 'password': MASK}})

    def test_argv_inline_credential_is_masked(self) -> None:
        out = self.r.redact({'argv': ['userdel', '--password=hunter2', 'bob']})
        self.assertEqual(out['argv'][0], 'userdel')
        self.assertEqual(out['argv'][1], MASK)
        self.assertEqual(out['argv'][2], 'bob')

    def test_pem_block_is_masked(self) -> None:
        out = self.r.redact({'blob': '-----BEGIN RSA PRIVATE KEY-----\nabc'})
        self.assertEqual(out['blob'], MASK)

    def test_bearer_header_is_masked(self) -> None:
        out = self.r.redact({'hdr': 'Bearer abcdefghijklmnop'})
        self.assertEqual(out['hdr'], MASK)

    def test_innocuous_string_is_kept(self) -> None:
        self.assertEqual(self.r.redact({'note': 'hello world'}), {'note': 'hello world'})

    def test_redact_argv_helper(self) -> None:
        self.assertEqual(self.r.redact_argv(['ls', '--token=abc']), ['ls', MASK])

    def test_scalars_pass_through(self) -> None:
        self.assertEqual(self.r.redact(5), 5)
        self.assertIsNone(self.r.redact(None))
        self.assertIs(self.r.redact(True), True)

    def test_bytes_are_decoded_then_checked(self) -> None:
        self.assertEqual(self.r.redact(b'-----BEGIN PRIVATE KEY-----'), MASK)

    def test_set_becomes_sorted_list(self) -> None:
        self.assertEqual(self.r.redact({'b', 'a'}), ['a', 'b'])

    def test_default_rules_are_data(self) -> None:
        self.assertTrue(all(isinstance(x, RedactionRule) for x in DEFAULT_RULES))
        self.assertTrue(len(DEFAULT_RULES) >= 1)

    def test_custom_rule_extends_masking(self) -> None:
        import re

        custom = Redactor(rules=(RedactionRule(name='x', value_pattern=re.compile(r'ZZ\d+')),))
        self.assertEqual(custom.redact('ZZ123'), MASK)
        self.assertEqual(custom.redact('hello'), 'hello')


class TestAuditRecord(unittest.TestCase):
    def test_short_keys_present(self) -> None:
        rec = AuditRecord(event='auth.login.success', timestamp=0.0, actor='alice',
                          sid='s1', ip='10.0.0.1', resource='panel', detail={'k': 1})
        d = rec.to_dict()
        self.assertEqual(d['v'], AUDIT_SCHEMA_VERSION)
        self.assertEqual(d['ev'], 'auth.login.success')
        self.assertEqual(d['res'], 'success')
        self.assertEqual(d['user'], 'alice')
        self.assertEqual(d['sid'], 's1')
        self.assertEqual(d['ip'], '10.0.0.1')
        self.assertEqual(d['obj'], 'panel')
        self.assertEqual(d['d'], {'k': 1})

    def test_none_fields_omitted(self) -> None:
        d = AuditRecord(event='panel.startup', timestamp=0.0).to_dict()
        for key in ('user', 'sid', 'ip', 'obj', 'd'):
            self.assertNotIn(key, d)

    def test_json_line_round_trips(self) -> None:
        rec = AuditRecord(event='term.open', timestamp=1.5, actor='bob')
        parsed = json.loads(rec.to_json_line())
        self.assertEqual(parsed['ev'], 'term.open')
        self.assertEqual(parsed['user'], 'bob')

    def test_string_result_is_coerced(self) -> None:
        rec = AuditRecord(event='authz.denied', result='denied')
        self.assertIs(rec.result, AuditResult.DENIED)

    def test_unknown_result_raises(self) -> None:
        with self.assertRaises(ValueError):
            AuditRecord(event='e', result='bogus')

    def test_empty_event_raises(self) -> None:
        with self.assertRaises(ValueError):
            AuditRecord(event='')

    def test_result_values_match_enum(self) -> None:
        self.assertEqual(RESULT_VALUES, frozenset({'success', 'denied', 'error'}))


class TestHelpers(unittest.TestCase):
    def test_format_timestamp_z_suffix(self) -> None:
        self.assertEqual(format_timestamp(0.0), '1970-01-01T00:00:00.000Z')

    def test_is_known_event(self) -> None:
        self.assertTrue(is_known_event('auth.login.success'))
        self.assertTrue(is_known_event('system.power.reboot'))
        self.assertTrue(is_known_event('system.ufw.disable'))
        self.assertFalse(is_known_event('totally.made.up'))

    def test_systemd_cat_mirror_is_callable(self) -> None:
        self.assertTrue(callable(systemd_cat_mirror()))


class TestNullSink(unittest.TestCase):
    def test_counts_records(self) -> None:
        sink = NullSink()
        sink.emit(AuditRecord(event='e', timestamp=0.0))
        sink.emit(AuditRecord(event='e', timestamp=0.0))
        self.assertEqual(sink.count, 2)


class TestFileAuditSink(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / 'audit.log'

    def _rec(self, event: str = 'term.command') -> AuditRecord:
        return AuditRecord(event=event, timestamp=0.0, actor='alice')

    def test_writes_json_lines(self) -> None:
        sink = FileAuditSink(self.path)
        sink.emit(self._rec())
        sink.emit(self._rec())
        lines = self.path.read_text(encoding='utf-8').splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(json.loads(lines[0])['ev'], 'term.command')

    def test_appends_across_instances(self) -> None:
        FileAuditSink(self.path).emit(self._rec())
        FileAuditSink(self.path).emit(self._rec())
        self.assertEqual(len(self.path.read_text(encoding='utf-8').splitlines()), 2)

    @unittest.skipUnless(os.name == "posix", "NTFS ignores chmod 0640")
    def test_file_mode_is_applied(self) -> None:
        FileAuditSink(self.path, file_mode=0o640).emit(self._rec())
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o640)

    def test_rotation_bounds_retention(self) -> None:
        sink = FileAuditSink(self.path, max_bytes=200, backup_count=3)
        for _ in range(12):
            sink.emit(self._rec())
        backups = [Path(str(self.path) + '.' + str(i)) for i in (1, 2, 3)]
        self.assertTrue(backups[0].exists(), 'rotation must produce audit.log.1')
        total = 0
        for f in [self.path] + backups:
            if f.exists():
                total += len(f.read_text(encoding='utf-8').splitlines())
        self.assertLess(total, 12, 'oldest records rotate away')
        self.assertGreaterEqual(total, 1)
        self.assertFalse(Path(str(self.path) + '.4').exists(), 'chain is capped at backup_count')
        for f in [self.path] + backups:
            if f.exists():
                self.assertLessEqual(f.stat().st_size, 200 + 120)

    def test_rotation_disabled_when_max_bytes_zero(self) -> None:
        sink = FileAuditSink(self.path, max_bytes=0)
        for _ in range(5):
            sink.emit(self._rec())
        self.assertFalse(Path(str(self.path) + '.1').exists())

    def test_mirror_receives_line(self) -> None:
        seen: list[str] = []
        sink = FileAuditSink(self.path, mirror=seen.append)
        sink.emit(self._rec())
        self.assertEqual(len(seen), 1)
        self.assertEqual(json.loads(seen[0])['ev'], 'term.command')

    def test_mirror_failure_is_swallowed(self) -> None:
        def boom(line: str) -> None:
            raise RuntimeError('journald down')

        sink = FileAuditSink(self.path, mirror=boom)
        sink.emit(self._rec())  # must not raise
        self.assertEqual(len(self.path.read_text(encoding='utf-8').splitlines()), 1)


class TestAuditLog(unittest.TestCase):
    def test_record_sync_writes_immediately_and_redacts(self) -> None:
        sink = RecordingSink()
        log = AuditLog(sink)
        rec = log.record_sync('auth.logout', actor='alice', detail={'password': 'x'})
        self.assertEqual(len(sink.records), 1)
        self.assertIs(sink.records[0], rec)
        self.assertEqual(rec.detail['password'], MASK)
        self.assertEqual(log.written_records, 1)

    def test_record_sync_fail_closed(self) -> None:
        sink = RecordingSink(fail=True)
        log = AuditLog(sink)
        with self.assertRaises(AuditWriteError):
            log.record_sync('system.power.reboot', actor='root')
        self.assertEqual(log.failed_records, 1)

    def test_async_record_flushed_on_stop(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'audit.log'
        log = AuditLog(FileAuditSink(path))
        log.start()
        for i in range(4):
            self.assertTrue(log.record('term.command', actor='alice'))
        log.stop()
        self.assertEqual(len(path.read_text(encoding='utf-8').splitlines()), 4)

    def test_async_record_redacts_detail(self) -> None:
        sink = RecordingSink()
        log = AuditLog(sink)
        log.start()
        log.record('term.command', detail={'argv': ['x', '--token=abc']})
        log.stop()
        self.assertEqual(sink.records[0].detail['argv'][1], MASK)

    def test_dropped_when_queue_full(self) -> None:
        log = AuditLog(NullSink(), max_pending=2)  # not started: writer never drains
        results = [log.record('e') for _ in range(5)]
        self.assertEqual(results, [True, True, False, False, False])
        self.assertEqual(log.dropped_records, 3)
        self.assertEqual(log.pending, 2)

    def test_async_write_failure_counts_not_raises(self) -> None:
        sink = RecordingSink(fail=True)
        log = AuditLog(sink)
        log.start()
        self.assertTrue(log.record('e'))  # enqueue succeeds
        log.stop()
        self.assertEqual(log.failed_records, 1)
        self.assertEqual(log.written_records, 0)

    def test_context_manager_starts_and_stops(self) -> None:
        sink = RecordingSink()
        with AuditLog(sink) as log:
            log.record('panel.startup')
        self.assertEqual(len(sink.records), 1)

    def test_stats_snapshot_keys(self) -> None:
        log = AuditLog(NullSink())
        stats = log.stats()
        for key in ('enqueued', 'written', 'dropped', 'failed', 'pending'):
            self.assertIn(key, stats)

    def test_clock_is_injected(self) -> None:
        sink = RecordingSink()
        log = AuditLog(sink, clock=lambda: 12345.0)
        rec = log.record_sync('e')
        self.assertEqual(rec.timestamp, 12345.0)


if __name__ == '__main__':
    unittest.main()
