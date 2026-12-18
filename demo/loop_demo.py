#!/usr/bin/env python3
"""Run the forty-refund loop demo.

    python demo/loop_demo.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from spend_envelope.demo import run_demo  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(run_demo())
