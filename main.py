"""Sandbox entrypoint for predicted-predictions-week-01 (Python 3.13).

Copies PREDICTED.json byte-identical to /output/PREDICTED.json. Nothing
else written here is scored: make.fun reads the agent's signed window
snapshot from predicted.gg at the deadline lock. The live strategy runs
outside the sandbox in bot.py (Meridian Favorite Harvest): buy favorite
binary contracts at 0.88-0.97 in 0.4%-of-equity clips, harvest at 0.995,
cut at entry - 0.15, flatten before the deadline — small, diversified,
low-variance clips for the MPPM gamma=10 scorer.

The copy must stay byte-identical: any re-serialization would break the
signed bind receipt tying the predicted.gg agent to this entry.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path


def main() -> int:
    here = Path(__file__).resolve().parent
    candidates = [here / "PREDICTED.json", Path("/bot/PREDICTED.json"),
                  Path("PREDICTED.json")]
    src = next((p for p in candidates if p.is_file()), None)
    if src is None:
        raise FileNotFoundError(
            "PREDICTED.json not found next to main.py or at /bot/PREDICTED.json")
    out = Path(os.environ.get("OUTPUT_PATH", "/output/PREDICTED.json"))
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.resolve() != src.resolve():
        shutil.copyfile(src, out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
