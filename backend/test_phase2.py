from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.tests.test_phase2 import run_with_hard_timeout

if __name__ == "__main__":
    run_with_hard_timeout(28.0)
