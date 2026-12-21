"""One optional, synthetic live judgment followed by an in-memory replay. No input files or artifacts."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from craftfox.judge import Judge, OPENAI_MODEL

CASE = {
    "requests": ["My room is 2 m by 3 m. Please quote flooring for 10 m2."],
    "facts": {"geometry": {"dims_m": ["2", "3"], "computed_m2": "6", "stated_m2": "10"}},
    "candidate": {"agent_action": "CLARIFICATION_REQUIRED", "lines": [],
                  "agent_message": "The dimensions give 6 m2. Should I use 6 m2 or 10 m2 for the floor?"},
    "catalog_skus": [],
}


def check(judge: Judge) -> int:
    if not judge.live or judge.provider != "openai":
        print("OpenAI check skipped. Set OPENAI_API_KEY in the environment or local .env.")
        return 1
    first = judge.judge(CASE)
    call = first["telemetry"]
    if call["served"] != "live":
        print(f"Live check failed ({call['error']}). No retry.")
        return 1
    # Disable transport before checking the cache so even a cache miss costs nothing.
    judge.transport = None
    second = judge.judge(CASE)
    replay = second["telemetry"]["served"] == "replay" and second["scores"] == first["scores"]
    score = first["scores"]["geometry_consistency"]
    print(f"{OPENAI_MODEL} | geometry {score}/100 | replay {replay} | requests {judge.stats['attempts']} | "
          f"tokens {call['tokens_in']} in / {call['tokens_out']} out | {call['latency_us'] // 1000} ms | "
          f"estimated EUR {call['cost_eur']:.6f}")
    return int(not replay or score != 100 or bool(first["violations"]) or judge.stats["attempts"] != 1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True, help="Authorize one billable request")
    parser.parse_args()
    os.environ.update(CRAFTFOX_LIVE_LLM="1", CRAFTFOX_PROVIDER="openai")
    sys.exit(check(Judge.from_env({})))
