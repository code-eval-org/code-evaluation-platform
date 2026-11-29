"""Make the sandbox_manager package importable when pytest runs from the repo root."""

import sys
from pathlib import Path

_PACKAGE_ROOT = str(Path(__file__).resolve().parent)
if _PACKAGE_ROOT not in sys.path:
    sys.path.insert(0, _PACKAGE_ROOT)
