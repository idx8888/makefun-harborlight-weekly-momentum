"""Sandbox entrypoint for predicted-stocks-week-01 (Python 3.13, stdlib only).

The make.fun grading sandbox is network-isolated and carries no secrets.
For this bounty its whole job is to hand over the bind file: copy
PREDICTED.json from the repository root (/bot) to /output/PREDICTED.json,
byte for byte. The live paper-trading bot (bot.py) runs on our own
infrastructure; nothing in this file trades.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    source = bot_dir / "PREDICTED.json"
    try:
        payload = source.read_bytes()
    except OSError as exc:
        print(f"cannot read {source}: {exc}", file=sys.stderr)
        return 1
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        (output_dir / "PREDICTED.json").write_bytes(payload)
    except OSError as exc:
        print(f"cannot write PREDICTED.json to {output_dir}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
