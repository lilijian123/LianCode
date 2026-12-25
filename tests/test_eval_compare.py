import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from liancode.evals.compare import compare_reports


def run(case_id, repetition, status, key="artifact_ok"):
    return {"case_id": case_id, "repetition": repetition, "status": status,
            "checks": {} if status == "blocked" else {key: status == "pass"}}


def report(*rows):
    return {"schema_version": 1, "protocol_version": 1, "profile": "offline-fixture",
            "planned": [{"case_id": r["case_id"], "repetition": r["repetition"]} for r in rows],
            "results": list(rows)}


class EvalComparisonTests(unittest.TestCase):
    def test_programming_pairs_require_same_profile_and_model(self):
        offline = report(run("render-points", 1, "pass"))
        live = dict(offline, profile="live-programming", model="fixture")
        self.assertEqual(compare_reports(live, live)["profile"], "live-programming")
        for other in (offline, dict(live, model="another")):
            with self.assertRaises(ValueError):
                compare_reports(live, other)

    def test_exact_pairs_ignore_report_order(self):
        a = report(run("file-write", 1, "pass"), run("file-write", 2, "fail"), run("reload", 1, "pass"))
        b = report(run("reload", 1, "pass"), run("file-write", 2, "pass"), run("file-write", 1, "fail"))
        result = compare_reports(a, b)
        self.assertEqual(result["counts"], {"stable_pass": 1, "stable_fail": 0, "regression": 1,
                                             "improvement": 1, "blocked": 0})
        self.assertEqual(result["headline"]["pass_delta"], 0)
        self.assertEqual(result["headline"]["baseline_pass"], 2)
        self.assertEqual([(x["case_id"], x["repetition"]) for x in result["pairs"]],
                         [("file-write", 1), ("file-write", 2), ("reload", 1)])

    def test_missing_duplicate_and_unscored_block_headline(self):
        a = report(run("file-write", 1, "pass"), run("reload", 1, "pass"), run("notes", 1, "pass"))
        b = report(run("file-write", 1, "pass"), run("reload", 1, "pass"), run("notes", 1, "blocked"))
        b["results"] = [b["results"][0], b["results"][0], b["results"][2]]
        result = compare_reports(a, b)
        self.assertEqual(result["counts"]["blocked"], 3)
        self.assertIsNone(result["headline"])
        self.assertEqual({r["reason_code"] for r in result["pairs"]}, {"candidate_cardinality", "candidate_blocked"})

    def test_same_plan_with_inconsistent_checks_does_not_claim_regression(self):
        a = report(run("read", 1, "pass"))
        b = report(run("read", 1, "fail", "different-check"))
        self.assertEqual(compare_reports(a, b)["pairs"][0]["reason_code"], "checks_changed")
        b["results"][0]["checks"] = {"artifact_ok": True}
        self.assertEqual(compare_reports(a, b)["pairs"][0]["reason_code"], "candidate_invalid_result")

    def test_untrusted_check_labels_are_not_counted_or_echoed(self):
        first = report(run("read", 1, "pass", "SYNTHETIC PRIVATE LABEL"))
        second = report(run("read", 1, "pass", "SYNTHETIC PRIVATE LABEL"))
        result = compare_reports(first, second)
        self.assertIsNone(result["headline"])
        self.assertNotIn("SYNTHETIC PRIVATE LABEL", json.dumps(result))

    def test_incompatible_or_duplicate_plan_is_not_a_comparison(self):
        a = report(run("read", 1, "pass"))
        for b in (report(run("different", 1, "pass")), {**a, "protocol_version": 2},
                  {**a, "planned": a["planned"] * 2}):
            with self.assertRaises(ValueError):
                compare_reports(a, b)

    def test_cli_reports_regression_without_leaking_input_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            a, b = p / "a.json", p / "b.json"
            first = report(run("read", 1, "pass"))
            second = report(run("read", 1, "fail"))
            second["results"][0]["internal_prompt"] = "SYNTHETIC_PRIVATE_VALUE"
            a.write_text(json.dumps(first), encoding="utf-8")
            b.write_text(json.dumps(second), encoding="utf-8")
            result = subprocess.run([sys.executable, "-m", "liancode.evals.compare", str(a), str(b), "--json"],
                                    capture_output=True, text=True, encoding="utf-8", check=False)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertNotIn("SYNTHETIC_PRIVATE_VALUE", result.stdout)
            self.assertEqual(json.loads(result.stdout)["counts"]["regression"], 1)
