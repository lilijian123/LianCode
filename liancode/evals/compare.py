"""Compare the same fixture cohort across two local LianCode revisions."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

_ID = re.compile(r"[a-z][a-z0-9_.-]{0,79}")
_MAX_BYTES = 8 * 1024 * 1024
_MAX_ARMS = 2000
_OUTCOMES = ("stable_pass", "stable_fail", "regression", "improvement", "blocked")


def _identity(value):
    if not isinstance(value, dict):
        raise ValueError("运行记录格式不正确")
    case, repeat = value.get("case_id"), value.get("repetition")
    if not isinstance(case, str) or not _ID.fullmatch(case) or type(repeat) is not int or not 1 <= repeat <= 20:
        raise ValueError("运行标识格式不正确")
    return case, repeat


def _read_cohort(report):
    if (not isinstance(report, dict) or type(report.get("schema_version")) is not int
            or report["schema_version"] != 1 or type(report.get("protocol_version")) is not int
            or report["protocol_version"] < 1 or report.get("profile") not in ("offline-fixture", "live-programming")):
        raise ValueError("不支持的 Eval 报告版本或评测模式")
    planned, seen = report.get("planned"), report.get("results")
    if (not isinstance(planned, list) or not 1 <= len(planned) <= _MAX_ARMS
            or not isinstance(seen, list) or len(seen) > _MAX_ARMS * 2):
        raise ValueError("计划或结果数量不可用")
    cohort = {_identity(row) for row in planned}
    if len(cohort) != len(planned):
        raise ValueError("运行计划存在重复标识")
    out = {key: [] for key in cohort}
    for row in seen:
        key = _identity(row)
        if key not in cohort:
            raise ValueError("报告含计划外的结果")
        out[key].append(row)
    return report["protocol_version"], out


def _grade(rows, side):
    if len(rows) != 1:
        return None, side + "_cardinality"
    row = rows[0]
    status, checks = row.get("status"), row.get("checks")
    if status == "blocked":
        return None, side + "_blocked"
    if (status not in ("pass", "fail") or not isinstance(checks, dict)
            or not 1 <= len(checks) <= 128 or any(not isinstance(key, str) or not _ID.fullmatch(key)
                                                    or type(value) is not bool for key, value in checks.items())
            or status != ("pass" if all(checks.values()) else "fail")):
        return None, side + "_invalid_result"
    return (status, frozenset(checks)), None


def compare_reports(baseline, candidate):
    base_protocol, base = _read_cohort(baseline)
    next_protocol, new = _read_cohort(candidate)
    if baseline["profile"] != candidate["profile"] or (baseline["profile"] == "live-programming" and
            (not baseline.get("model") or baseline["model"] != candidate.get("model"))):
        raise ValueError("两份报告的评测模式或模型不同，不能配对")
    if base_protocol != next_protocol or base.keys() != new.keys():
        raise ValueError("两份报告的评测协议或计划不同，不能配对")
    counts = dict.fromkeys(_OUTCOMES, 0)
    pairs = []
    classified = {("pass", "pass"): "stable_pass", ("fail", "fail"): "stable_fail",
                  ("pass", "fail"): "regression", ("fail", "pass"): "improvement"}
    for case, repeat in sorted(base):
        a, a_error = _grade(base[case, repeat], "baseline")
        b, b_error = _grade(new[case, repeat], "candidate")
        reason = a_error or b_error or ("checks_changed" if a[1] != b[1] else None)
        outcome = "blocked" if reason else classified[a[0], b[0]]
        counts[outcome] += 1
        pairs.append({"case_id": case, "repetition": repeat, "outcome": outcome,
                      "baseline_status": a[0] if a else None, "candidate_status": b[0] if b else None,
                      "reason_code": reason})
    baseline_pass = counts["stable_pass"] + counts["regression"]
    candidate_pass = counts["stable_pass"] + counts["improvement"]
    return {"schema_version": 1, "profile": baseline["profile"], "protocol_version": base_protocol,
            "counts": counts, "pairs": pairs, "headline": None if counts["blocked"] else {
                "planned": len(pairs), "baseline_pass": baseline_pass, "candidate_pass": candidate_pass,
                "pass_delta": candidate_pass - baseline_pass}}


def _load(path):
    with path.open("rb") as handle:
        raw = handle.read(_MAX_BYTES + 1)
    if len(raw) > _MAX_BYTES:
        raise ValueError("单份报告不能超过 8 MiB")
    return json.loads(raw.decode("utf-8-sig"))


def main(argv=None):
    parser = argparse.ArgumentParser(description="配对比较两次 LianCode 行为评测")
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--json", action="store_true", help="输出用于脚本的 JSON")
    args = parser.parse_args(argv)
    try:
        result = compare_reports(_load(args.baseline), _load(args.candidate))
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
        print("无法读取两份有效的本地 Eval JSON 报告。", file=sys.stderr)
        return 2
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    counts = result["counts"]
    if args.json:
        print(json.dumps(result, ensure_ascii=True, indent=2))
    else:
        print(f"回归 {counts['regression']}｜改善 {counts['improvement']}｜阻塞 {counts['blocked']}")
        headline = result["headline"]
        if headline:
            print(f"通过：基线 {headline['baseline_pass']}/{headline['planned']}，候选 {headline['candidate_pass']}/{headline['planned']}")
        else:
            print("存在不可配对的结果，不输出整体通过率。")
        for row in result["pairs"]:
            if row["outcome"] in ("regression", "improvement", "blocked"):
                print(f"{row['case_id']} #{row['repetition']}: {row['outcome']}" +
                      (f" ({row['reason_code']})" if row["reason_code"] else ""))
    return 2 if counts["blocked"] else 1 if counts["regression"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
