"""SAT 键位规范串：后端判据必须与前端 sat.js 逐字同条。

两侧各写一套判据的漂移，症状是「本机配好了、桌面上按了没反应」，最难查。
所以这张表在 tests/js/sat_combo.test.mjs 与本文件里各存一份，用例逐字对齐。
2026-11-27 新增的一形：只有修饰键、没有主键（裸 Win/Super）。
"""

from __future__ import annotations

import pytest

from edesk.backends import sat


@pytest.mark.parametrize("raw, spec", [
    ("Ctrl-Alt S", "ctrl+alt+s"),
    ("ctrl+alt+shift+s", "ctrl+alt+shift+s"),
    ("Win", "meta"),
    ("Super", "meta"),
    ("super alt", "alt+meta"),          # 定序按 _MOD_ORDER：ctrl+alt+shift+meta
    ("Win+T", "meta+t"),
    ("Ctrl+Alt+F7", "ctrl+alt+f7"),
])
def test_normalize_keys_写法千般规范只一枚(raw: str, spec: str) -> None:
    assert sat.normalize_keys(raw) == spec


@pytest.mark.parametrize("raw", [
    "",                    # 空
    "a",                   # 无修饰的裸字母
    "Shift",              # 只有 Shift
    "Ctrl",               # 裸 Ctrl：打字天天按，绑上去等于随机触发
    "Alt",                # 裸 Alt：同上
    "Ctrl+Alt",           # 无主键又不含 Meta
    "Ctrl+Alt+S+D",       # 主键多于一个
    "Ctrl+Alt+F13",       # 不存在的键名
])
def test_normalize_keys_不合法一律报错(raw: str) -> None:
    with pytest.raises(sat.SatError):
        sat.normalize_keys(raw)


def test_裸meta绑定写得进读得出(tmp_path) -> None:
    """Win 单按当 SAT 键：这一条通了，用户口径「SAT 键就是 Win 键」才落地。"""
    target = tmp_path / "sat.json"
    b = sat.set_binding("Win", "htop", override=target)
    assert b.keys == "meta"
    assert [x.keys for x in sat.load(target)] == ["meta"]
    assert sat.load(target)[0].command == "htop"


def test_裸ctrl根本存不进去(tmp_path) -> None:
    with pytest.raises(sat.SatError):
        sat.set_binding("Ctrl", "htop", override=tmp_path / "sat.json")
