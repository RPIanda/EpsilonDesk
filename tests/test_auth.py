"""Tests for the auth mechanism: mock backend, lockout math, fail-closed."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from edesk.auth import (  # noqa: E402
    AuthError,
    LoginGuard,
    MockAuthBackend,
    PamAuthBackend,
    build_auth_backend,
)


class TestMockAuth(unittest.TestCase):
    def test_good_and_bad_credentials(self) -> None:
        auth = MockAuthBackend({"operator": "pw123456"})
        ok = auth.verify("operator", "pw123456")
        self.assertTrue(ok.ok)
        self.assertTrue(ok.admin)
        bad = auth.verify("operator", "nope")
        self.assertFalse(bad.ok)
        self.assertEqual(bad.reason, "bad-credentials")
        unknown = auth.verify("ghost", "pw123456")
        self.assertFalse(unknown.ok)

    def test_non_admin_membership(self) -> None:
        auth = MockAuthBackend({"viewer": "pw123456"}, admins=())
        self.assertFalse(auth.verify("viewer", "pw123456").admin)


class TestLoginGuard(unittest.TestCase):
    class Clock:
        def __init__(self) -> None:
            self.now = 1000.0

        def time(self) -> float:
            return self.now

    def _guard(self, clock: "TestLoginGuard.Clock") -> LoginGuard:  # noqa: F821
        guard = LoginGuard(self._dbfile(), clock=clock.time)
        self.addCleanup(guard.close)
        return guard

    def _dbfile(self) -> str:
        tmp = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
        tmp.close()
        self.addCleanup(os.unlink, tmp.name)
        return tmp.name

    def test_lockout_after_five_failures(self) -> None:
        clock = self.Clock()
        guard = self._guard(clock)
        for attempt in range(1, 5):
            self.assertEqual(guard.record_failure("root"), attempt)
            self.assertEqual(guard.locked_remaining("root"), 0.0)
        self.assertEqual(guard.record_failure("root"), 5)
        self.assertAlmostEqual(guard.locked_remaining("root"), 900.0)

    def test_lockout_expires_and_success_resets(self) -> None:
        clock = self.Clock()
        guard = self._guard(clock)
        for _ in range(5):
            guard.record_failure("ops")
        clock.now += 901.0
        self.assertEqual(guard.locked_remaining("ops"), 0.0)
        self.assertEqual(guard.record_failure("ops"), 1)  # window restarted
        guard.record_success("ops")
        self.assertEqual(guard.locked_remaining("ops"), 0.0)

    def test_lockout_survives_reopen(self) -> None:
        clock = self.Clock()
        path = self._dbfile()
        guard = LoginGuard(path, clock=clock.time)
        for _ in range(5):
            guard.record_failure("persist")
        guard.close()
        reopened = LoginGuard(path, clock=clock.time)
        self.addCleanup(reopened.close)
        self.assertAlmostEqual(reopened.locked_remaining("persist"), 900.0)

    def test_principals_are_isolated(self) -> None:
        clock = self.Clock()
        guard = self._guard(clock)
        for _ in range(5):
            guard.record_failure("alice")
        self.assertGreater(guard.locked_remaining("alice"), 0.0)
        self.assertEqual(guard.locked_remaining("bob"), 0.0)


@unittest.skipIf(sys.platform.startswith("linux"),
                 "non-Linux: PAM must be structurally unavailable")
class TestPamUnavailableElsewhere(unittest.TestCase):
    def test_pam_construction_fails_closed_off_linux(self) -> None:
        with self.assertRaises(AuthError):
            PamAuthBackend()

    def test_auto_without_mock_optin_raises(self) -> None:
        os.environ.pop("EDESK_ALLOW_MOCK_AUTH", None)
        with self.assertRaises(AuthError):
            build_auth_backend(mode="auto")

    def test_auto_with_optin_yields_mock(self) -> None:
        os.environ["EDESK_ALLOW_MOCK_AUTH"] = "1"
        self.addCleanup(os.environ.pop, "EDESK_ALLOW_MOCK_AUTH", None)
        backend = build_auth_backend(mode="auto")
        self.assertEqual(backend.name, "mock")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
