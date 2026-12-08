"""Short-lived plot generation worker spawned by ``ai-quotas dash``.

Running ``generate_plots`` in a subprocess keeps pandas/numpy/SQLite heap out
of the long-lived dashboard server so macOS reclaims all plot RAM on exit.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

RESULT_PREFIX = "__AI_QUOTAS_RESULT__:"
MISSING_PREFIX = "__AI_QUOTAS_MISSING__:"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="ai_quotas.plots._worker")
    ap.add_argument("--samples", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--engines", default="plotly,uplot")
    args = ap.parse_args(argv)

    from ai_quotas.plots.generate import generate_plots
    from ai_quotas.squares_web import write_squares_static

    engines = tuple(e for e in (args.engines or "").split(",") if e)
    samples_path = Path(args.samples)
    out_dir = Path(args.out)
    try:
        result = generate_plots(
            samples=samples_path,
            out_dir=out_dir,
            engines=engines,
        )
    except FileNotFoundError as exc:
        print(f"{MISSING_PREFIX}{exc}", file=sys.stderr, flush=True)
        return 3
    write_squares_static(out_dir, samples_path)
    payload = {
        "index": str(result.get("index", "")),
        "sampled_at": result.get("sampled_at"),
    }
    print(f"{RESULT_PREFIX}{json.dumps(payload)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
