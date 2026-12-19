"""Run trusted, offline fixtures; report static identifiers and boolean outcomes only."""
from __future__ import annotations

import argparse
import asyncio
from collections.abc import Awaitable, Callable, Sequence
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile


SCHEMA_VERSION = 1
PROTOCOL_VERSION = 1  # Bump when grading semantics change, independently of JSON shape.
PROFILE = "offline-fixture"
_ID = re.compile(r"[a-z][a-z0-9_.-]{0,79}", re.ASCII)


@dataclass(frozen=True)
class Case:
    id: str
    description: str
    run: Callable[[Path], Awaitable[dict[str, bool]]]


def _select(cases: Sequence[Case], selected: Sequence[str], repeat: int) -> list[Case]:
    if type(repeat) is not int or not 1 <= repeat <= 20:
        raise ValueError("--repeat must be between 1 and 20")
    ids = [case.id for case in cases]
    if (not ids or not all(type(i) is str and _ID.fullmatch(i) for i in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("invalid or empty fixture registry")
    requested = set(selected)
    if not requested.issubset(ids):
        raise ValueError("unknown case ID; see --list")
    return [case for case in cases if not requested or case.id in requested]


async def _measure(case: Case, repetition: int, timeout: float, temp_root: Path | None) -> dict:
    result = {"case_id": case.id, "repetition": repetition, "status": "blocked", "checks": {}}
    try:
        with tempfile.TemporaryDirectory(prefix="liancode-eval-", dir=temp_root) as tmp:
            # Fixture diagnostics may include paths, prompts, or tool arguments. Do not
            # echo them or place them in results. Shipped cases are trusted/cooperative.
            with open(os.devnull, "w", encoding="utf-8") as sink, redirect_stdout(sink), redirect_stderr(sink):
                try:
                    fixture = asyncio.ensure_future(case.run(Path(tmp)))
                    values = await asyncio.wait_for(fixture, timeout=timeout)
                except TimeoutError:
                    return {**result, "reason_code": "timeout"}
                except asyncio.CancelledError:
                    # Propagate caller cancellation, but record a self-cancelled fixture.
                    if asyncio.current_task().cancelling():
                        raise
                    return {**result, "reason_code": "fixture_cancelled"}
                except Exception:
                    return {**result, "reason_code": "fixture_error"}

            # Only static, developer-authored check names belong in this interface.
            # Invalid check bundles are dropped wholesale (including the bad key).
            if type(values) is not dict or not values or not all(
                type(k) is str and _ID.fullmatch(k) and type(v) is bool for k, v in values.items()
            ):
                return {**result, "reason_code": "invalid_checks"}
            return {**result, "status": "pass" if all(values.values()) else "fail",
                    "checks": dict(sorted(values.items()))}
    except OSError:
        # Creating or cleaning the workspace failed; never publish a behavior verdict.
        return {**result, "reason_code": "workspace_error"}


async def run_suite(
    cases: Sequence[Case], *, selected: Sequence[str] = (), repeat: int = 1,
    timeout_seconds: float = 30.0, temp_root: Path | None = None,
) -> dict:
    """Plan the entire matrix first, then run each case in a fresh temporary directory."""
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("timeout must be positive and finite")
    chosen = _select(cases, selected, repeat)
    matrix = [(case, n) for case in chosen for n in range(1, repeat + 1)]
    planned = [{"case_id": case.id, "repetition": n} for case, n in matrix]
    results = [await _measure(case, n, timeout_seconds, temp_root) for case, n in matrix]
    passed, failed, blocked = (sum(r["status"] == label for r in results) for label in ("pass", "fail", "blocked"))
    return {
        "schema_version": SCHEMA_VERSION, "protocol_version": PROTOCOL_VERSION, "profile": PROFILE,
        "planned": planned, "results": results,
        "summary": {"planned": len(matrix), "passed": passed, "failed": failed, "blocked": blocked,
                    "pass_rate": None if blocked else passed / len(matrix)},
    }


def main(argv: Sequence[str] | None = None, *, cases: Sequence[Case] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate LianCode with deterministic offline fixtures.")
    parser.add_argument("--list", action="store_true", help="show case IDs without running scenarios")
    parser.add_argument("--case", action="append", default=[], metavar="ID", help="select an ID; repeat for more")
    parser.add_argument("--repeat", type=int, default=1, metavar="N", help="repetitions per case (1–20)")
    parser.add_argument("--output", type=Path, metavar="FILE", help="write a new metadata-only JSON report")
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        return int(e.code)
    if args.list and args.output is not None:
        print("--list does not produce a report", file=sys.stderr)
        return 2
    if cases is None:
        try:
            from .cases import CASES
            cases = CASES
        except Exception:
            print("blocked: offline fixture registry could not be loaded", file=sys.stderr)
            return 2
    try:
        chosen = _select(cases, args.case, args.repeat)
    except ValueError as e:
        print(e, file=sys.stderr)  # _select emits only static diagnostics.
        return 2
    if args.list:
        for case in chosen:
            print(f"{case.id}\t{case.description}")
        return 0
    report = asyncio.run(run_suite(chosen, repeat=args.repeat))
    if args.output is not None:
        try:
            with args.output.open("x", encoding="utf-8", newline="\n") as out:
                json.dump(report, out, ensure_ascii=False, indent=2, allow_nan=False)
                out.write("\n")
        except OSError:
            print("blocked: could not create report (use a new path in an existing directory)", file=sys.stderr)
            return 2
    for result in report["results"]:
        failed_checks = [k for k, v in result["checks"].items() if not v]
        detail = result.get("reason_code") or ", ".join(failed_checks)
        print(f"{result['case_id']} #{result['repetition']}: {result['status']}" + (f" ({detail})" if detail else ""))
    s = report["summary"]
    print(f"{s['planned']} planned; {s['passed']} passed, {s['failed']} failed, {s['blocked']} blocked")
    return 2 if s["blocked"] else 1 if s["failed"] else 0
