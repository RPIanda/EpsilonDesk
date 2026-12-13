"""edesk test suite (standard library ``unittest`` only, no pytest).

The project uses a ``src/`` layout without a build backend or an editable
install, so the tests put ``src`` on ``sys.path`` themselves. The bootstrap is
repeated in every test module on purpose: ``unittest discover`` may import them
either as ``tests.test_x`` or as top-level ``test_x`` depending on how it is
invoked, and both paths must work.
"""

from __future__ import annotations

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

__all__: list[str] = []