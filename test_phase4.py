from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.tests.test_phase4 import Phase4VerificationTests, run_with_hard_timeout

__all__ = ["Phase4VerificationTests", "run_with_hard_timeout"]

if __name__ == "__main__":
    run_with_hard_timeout(20.0)
