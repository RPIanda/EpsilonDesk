"""Python 3.12 compatibility guard for everything under ``src/``.

``pyproject.toml`` declares ``requires-python = ">=3.12"``. That promise is
only worth something if the source tree is continuously checked against it:
development and deployment run on Python 3.14, where newer syntax and newer
stdlib names work fine locally and fail only on the oldest supported
interpreter. This module makes the floor executable. It guards three things,
all of them about *syntax and stdlib names*, never about packaging metadata:

1. grammar -- every file under ``src/`` must parse under the Python 3.12
   grammar (``ast.parse(..., feature_version=(3, 12))``), so any construct
   newer than 3.12 is rejected even though the test suite itself runs on a
   newer interpreter;
2. project-banned 3.12-era constructs -- the PEP 695 ``type`` statement
   (checked through the AST *and* through a line-oriented text scan) and
   ``except*`` / PEP 654 exception groups (checked through ``ast.TryStar``
   *and* a text scan). Both are legal 3.12 grammar but are banned by project
   policy: they are exotic, they interact badly with the
   ``from __future__ import annotations`` convention used across the tree,
   and nothing in edesk needs them;
3. stdlib names introduced in 3.13 or later -- ``BANNED_MODULES`` and
   ``BANNED_ATTRIBUTES`` below. Importing or reaching for them means the code
   only works above the floor, which is exactly the drift this file exists to
   catch.

Division of labour with ``tests/test_config.py`` (do not duplicate):
``test_config.TestProjectMetadata`` asserts the *literal* pyproject value
``">=3.12"`` together with the other packaging metadata; this module asserts
that the pyproject value still equals the floor *these guards actually
enforce* (``MIN_PYTHON`` / ``REQUIRES_PYTHON``), so the two files cannot
silently disagree, and keeps every syntax/name scan here.

The constants below are the extension point: when a new Python is released,
add its new stdlib modules to ``BANNED_MODULES`` and its new attributes of
already-importable modules to ``BANNED_ATTRIBUTES``.

This file must itself stay parseable under the 3.12 grammar and ASCII-only:
it is part of the tree that the floor applies to.
"""

from __future__ import annotations

import ast
import re
import tomllib
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"

#: The floor this guard defends, as a ``(major, minor)`` tuple. Every scan in
#: this module derives from it; nothing here may hardcode a different version.
#: This is the *grammar* floor -- ``ast.parse`` feature_version only speaks
#: (major, minor). The release floor edesk commits to is 3.12.1 (see
#: ``REQUIRES_PYTHON``), matching the WSL Python guide's fully-supported tier.
MIN_PYTHON: tuple[int, int] = (3, 12)

#: The exact ``requires-python`` string. ``test_requires_python_matches_guarded_floor``
#: asserts that ``pyproject.toml`` carries precisely this value, which is what
#: keeps the metadata (also asserted literally in test_config.py) and the
#: guards in this file from drifting apart. The .1 micro floor is policy
#: (Ubuntu 24.04 ships 3.12.3; 3.12.0 predates the WSL "fully supported" line),
#: while the syntax guards below stay pinned to the 3.12 grammar.
REQUIRES_PYTHON: str = ">=3.12.1"

#: Stdlib modules (or module subtrees, matched by dotted prefix) that first
#: appeared in a Python newer than the floor. Importing any of them means the
#: importing module cannot run on 3.12. Values name the introducing release
#: and are documentation only -- the guard keys off the names.
BANNED_MODULES: dict[str, str] = {
    # --- new in 3.13 ---
    "dbm.sqlite3": "3.13",        # new default dbm backend, PEP 594 replacement
    # --- new in 3.14 ---
    "annotationlib": "3.14",      # PEP 649, annotation evaluation machinery
    "compression": "3.14",        # new package root (bz2/lzma/zlib/zstd moved under it)
}

#: Stdlib *attributes* newer than the floor, on modules that are themselves
#: fine to import: ``import typing`` works on 3.12, ``typing.TypeIs`` does
#: not exist there. Keys are canonical dotted paths ``<module>.<attribute>``;
#: values name the introducing release and are documentation only. Note that
#: ``typing.ReadOnly`` never entered the stdlib ``typing`` at all (it is
#: typing_extensions-only as of 3.14) and is listed precisely because code
#: must not reach for it through either name; a third-party
#: ``typing_extensions`` import is independently impossible, being already
#: banned by test_config.TestStandardLibraryOnly.
BANNED_ATTRIBUTES: dict[str, str] = {
    "typing.TypeIs": "3.13",            # PEP 742
    "typing.NoDefault": "3.13",         # PEP 696
    "warnings.deprecated": "3.13",      # PEP 702
    "typing.ReadOnly": "never in stdlib typing (typing_extensions only)",
}

#: The PEP 695 ``type`` statement: soft keyword at statement position, i.e.
#: at the start of a (possibly indented) line. The AST check
#: (``ast.TypeAlias``) is authoritative; this text scan is a second,
#: parser-independent channel that also produces a readable line number.
_TYPE_STATEMENT_RE = re.compile(r"^\s*type\s+[A-Za-z_]\w*\s*(\[[^\]]*\])?\s*=")

#: PEP 654 ``except*``. ``ast.TryStar`` is authoritative; same rationale as
#: above for keeping a textual channel next to it.
_EXCEPT_STAR_RE = re.compile(r"\bexcept\s*\*")


def _version_str(version: tuple[int, int]) -> str:
    return ".".join(str(part) for part in version)


def _source_modules() -> list[Path]:
    """Every ``*.py`` under ``src/``, in a stable order."""
    modules = sorted(SRC_DIR.rglob("*.py"))
    if not modules:  # a guard that silently scans nothing guards nothing
        raise AssertionError(f"no Python sources found under {SRC_DIR}")
    return modules


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _is_banned_module(dotted: str) -> bool:
    """True if ``dotted`` is, or lives inside, a banned module subtree."""
    parts = dotted.split(".")
    for banned in BANNED_MODULES:
        banned_parts = banned.split(".")
        if parts[: len(banned_parts)] == banned_parts:
            return True
    return False


class _FileScan:
    """All compatibility findings for one source file.

    ``parse_error`` and ``post_floor_nodes`` are populated by parsing under
    ``feature_version=MIN_PYTHON``: newer-than-floor grammar fails the parse
    itself, while constructs that are legal 3.12 grammar but banned by
    project policy (``type`` statements, ``except*``) surface as AST node
    classes, which is why a successful parse still has to be walked.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.source = _read(path)
        self.tree: ast.AST | None = None
        self.parse_error: str | None = None
        self.type_alias_nodes: list[int] = []   # line numbers of ast.TypeAlias
        self.try_star_nodes: list[int] = []     # line numbers of ast.TryStar
        self.type_statement_lines: list[int] = []  # line numbers, text scan
        self.except_star_lines: list[int] = []     # line numbers, text scan
        self.banned_imports: list[str] = []
        self.banned_attrs: list[str] = []
        self._parse()
        if self.tree is not None:
            self._walk()
        self._text_scan()

    # -- grammar -----------------------------------------------------------

    def _parse(self) -> None:
        try:
            self.tree = ast.parse(
                self.source, filename=str(self.path), feature_version=MIN_PYTHON
            )
        except SyntaxError as exc:
            # Under feature_version, SyntaxError means: this file uses grammar
            # that did not exist yet in MIN_PYTHON.
            self.parse_error = f"line {exc.lineno}: {exc.msg}"

    def _walk(self) -> None:
        assert self.tree is not None
        aliases: dict[str, str] = {}  # local alias -> canonical module name
        for node in ast.walk(self.tree):
            if isinstance(node, ast.TypeAlias):
                # PEP 695 statement: legal 3.12 grammar, banned by policy.
                self.type_alias_nodes.append(node.lineno)
            elif isinstance(node, ast.TryStar):
                # PEP 654 statement: legal 3.11+ grammar, banned by policy.
                self.try_star_nodes.append(node.lineno)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if _is_banned_module(alias.name):
                        self.banned_imports.append(
                            f"line {node.lineno}: import {alias.name}"
                        )
                    if alias.asname:
                        aliases[alias.asname] = alias.name
                    else:
                        root = alias.name.split(".")[0]
                        aliases[root] = root
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    continue  # relative import inside the package: never stdlib
                module = node.module or ""
                if _is_banned_module(module):
                    self.banned_imports.append(
                        f"line {node.lineno}: from {module} import ..."
                    )
                star = False
                for alias in node.names:
                    if alias.name == "*":
                        star = True
                        continue
                    dotted = f"{module}.{alias.name}" if module else alias.name
                    if dotted in BANNED_ATTRIBUTES:
                        self.banned_imports.append(
                            f"line {node.lineno}: from {module} import {alias.name}"
                        )
                    if alias.asname:
                        aliases[alias.asname] = dotted
                if star and module:
                    # A star import can smuggle in any banned attribute of the
                    # module without ever spelling its name at import site.
                    self.banned_imports.append(
                        f"line {node.lineno}: from {module} import * "
                        "(star import of a stdlib module)"
                    )
            elif isinstance(node, ast.Attribute):
                base = node.value
                if isinstance(base, ast.Name):
                    # "import typing as t" -> t.TypeIs must resolve to
                    # typing.TypeIs, hence the alias map; unaliased module
                    # names resolve to themselves.
                    canonical = aliases.get(base.id, base.id)
                    dotted = f"{canonical}.{node.attr}"
                    if dotted in BANNED_ATTRIBUTES:
                        self.banned_attrs.append(f"line {node.lineno}: {dotted}")

    # -- text channel --------------------------------------------------------

    def _text_scan(self) -> None:
        for lineno, line in enumerate(self.source.splitlines(), start=1):
            if _TYPE_STATEMENT_RE.match(line):
                self.type_statement_lines.append(lineno)
            if _EXCEPT_STAR_RE.search(line):
                self.except_star_lines.append(lineno)


class _SrcScanMixin(unittest.TestCase):
    """Shared plumbing: scan ``src/`` once per test and report per file."""

    def _scans(self) -> list[_FileScan]:
        return [_FileScan(path) for path in _source_modules()]

    def _assert_no_findings(self, pick) -> None:
        violations: list[str] = []
        for scan in self._scans():
            findings = pick(scan)
            if findings:
                rendered = ", ".join(str(item) for item in findings)
                violations.append(
                    f"{scan.path.relative_to(PROJECT_ROOT)}: {rendered}"
                )
        self.assertEqual(
            violations, [],
            "sources must stay compatible with Python " + _version_str(MIN_PYTHON),
        )


class TestGrammarFloor(_SrcScanMixin):
    """``src/`` must be valid Python 3.12 -- and free of banned constructs."""

    def test_sources_parse_under_min_python_grammar(self) -> None:
        """Parse every file with ``feature_version=(3, 12)``.

        A SyntaxError here means the file uses grammar introduced after the
        floor; because the suite itself runs on a newer interpreter, this is
        the only place where such a regression can be caught before it ships.
        """
        self._assert_no_findings(
            lambda scan: [scan.parse_error] if scan.parse_error else []
        )

    def test_no_type_alias_statements(self) -> None:
        """No PEP 695 statements (AST node channel and text channel agree)."""
        self._assert_no_findings(
            lambda scan: [
                f"line {lineno}: type statement (ast.TypeAlias)"
                for lineno in scan.type_alias_nodes
            ] + [
                f"line {lineno}: type statement (text scan)"
                for lineno in scan.type_statement_lines
            ]
        )

    def test_no_except_star(self) -> None:
        """No PEP 654 ``except*`` (AST node channel and text channel agree)."""
        self._assert_no_findings(
            lambda scan: [
                f"line {lineno}: except* (ast.TryStar)"
                for lineno in scan.try_star_nodes
            ] + [
                f"line {lineno}: except* (text scan)"
                for lineno in scan.except_star_lines
            ]
        )


class TestStdlibNameFloor(_SrcScanMixin):
    """No stdlib module or attribute newer than the floor may be used."""

    def test_no_banned_module_imports(self) -> None:
        """``import`` / ``from ... import`` must not touch BANNED_MODULES."""
        self._assert_no_findings(lambda scan: scan.banned_imports)

    def test_no_banned_attribute_access(self) -> None:
        """Attribute access must not touch BANNED_ATTRIBUTES (alias-aware)."""
        self._assert_no_findings(lambda scan: scan.banned_attrs)

    def test_banned_name_lists_cover_the_documented_minimum(self) -> None:
        """The required 3.13+ names must stay on the banned lists.

        The lists are meant to grow, never to shrink below the names this
        guard was created for; deleting one of them silently narrows the
        floor's coverage, which is what this assertion blocks.
        """
        required_modules = {"dbm.sqlite3"}
        required_attributes = {
            "typing.TypeIs", "typing.ReadOnly", "typing.NoDefault",
            "warnings.deprecated",
        }
        self.assertTrue(required_modules <= set(BANNED_MODULES))
        self.assertTrue(required_attributes <= set(BANNED_ATTRIBUTES))
        for name, since in list(BANNED_MODULES.items()) + list(
            BANNED_ATTRIBUTES.items()
        ):
            self.assertTrue(
                name and since, f"banned entry {name!r} needs a release note"
            )


class TestFloorIsNotDrifting(unittest.TestCase):
    """The pyproject floor and the floor guarded here must be the same."""

    def test_requires_python_matches_guarded_floor(self) -> None:
        with (PROJECT_ROOT / "pyproject.toml").open("rb") as handle:
            data = tomllib.load(handle)
        declared = data["project"]["requires-python"]
        self.assertEqual(
            declared,
            REQUIRES_PYTHON,
            "pyproject.toml requires-python and the floor guarded by "
            "tests/test_py_compat.py disagree; update MIN_PYTHON, "
            "REQUIRES_PYTHON and pyproject.toml together (test_config.py "
            "asserts the same literal for the metadata side)",
        )

    def test_guarded_floor_is_consistent_with_its_own_constants(self) -> None:
        # REQUIRES_PYTHON may pin a micro patch (the 3.12.1 policy floor);
        # its (major, minor) part must equal the grammar floor MIN_PYTHON.
        self.assertTrue(
            REQUIRES_PYTHON.startswith(">=" + _version_str(MIN_PYTHON) + "."),
            "REQUIRES_PYTHON must be '>=' + MIN_PYTHON plus a micro patch",
        )

    def test_guarded_floor_is_at_least_the_runtime_need(self) -> None:
        """tomllib (3.11+) is the newest facility the tree relies on, so the
        floor can never go below 3.11; project policy currently puts it at
        3.12.1 (see the comment in pyproject.toml)."""
        self.assertGreaterEqual(MIN_PYTHON, (3, 11))
        self.assertTrue(
            hasattr(ast, "TypeAlias") and hasattr(ast, "TryStar"),
            "the running interpreter cannot even see the guarded constructs; "
            "this suite must run on Python 3.12+",
        )


if __name__ == "__main__":
    unittest.main()
