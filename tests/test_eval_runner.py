"""Offline tests for matrix identity, isolated workspaces, verdicts and CLI."""
import asyncio
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

from liancode.evals.runner import Case, main, run_suite


async def ok(_):
    return {"checked": True}


def cli(argv, cases):
    stdout, stderr = StringIO(), StringIO()
    with redirect_stdout(stdout), redirect_stderr(stderr):
        status = main(argv, cases=cases)
    return status, stdout.getvalue(), stderr.getvalue()


class EvalRunnerTests(unittest.TestCase):
    def test_plan_deduplicates_filters_and_keeps_canonical_case_order(self):
        alpha, beta, gamma = (Case(i, i, ok) for i in ("alpha", "beta", "gamma"))
        r = asyncio.run(run_suite((beta, gamma, alpha), selected=("alpha", "beta", "alpha"), repeat=2))
        self.assertEqual(r["schema_version"], 1)
        self.assertEqual(r["protocol_version"], 1)
        self.assertEqual(r["profile"], "offline-fixture")
        expected = [(i, n) for i in ("beta", "alpha") for n in (1, 2)]
        self.assertEqual([(x["case_id"], x["repetition"]) for x in r["planned"]], expected)
        self.assertEqual([(x["case_id"], x["repetition"]) for x in r["results"]], expected)
        self.assertEqual(r["summary"]["pass_rate"], 1.0)

    def test_fixture_writes_are_erased_and_repeats_start_empty(self):
        seen = []

        async def probe(path):
            self.assertFalse(list(path.iterdir()))
            seen.append(path)
            (path / "fixture.txt").write_text("fixture", encoding="utf-8")
            return {"fresh": True}

        with tempfile.TemporaryDirectory() as tmp:
            r = asyncio.run(run_suite((Case("alpha", "hidden", probe),), repeat=2, temp_root=Path(tmp)))
            self.assertEqual(len(set(seen)), 2)
            self.assertTrue(all(p.parent == Path(tmp) for p in seen))
            self.assertEqual(list(Path(tmp).iterdir()), [])
        self.assertEqual([x["status"] for x in r["results"]], ["pass"] * 2)

    def test_fail_and_blocked_are_distinct_and_private(self):
        sentinel = "secret prompt: /private/path/credential"

        async def failure(path):
            print(sentinel)
            return {"produced_file": False, "used_fixture": True}

        async def broken(path):
            raise RuntimeError(f"{path},{sentinel}")

        with tempfile.TemporaryDirectory() as tmp:
            dst = Path(tmp) / "report.json"
            code, out, err = cli(["--output", str(dst)], (
                Case("fail", sentinel, failure), Case("broken", sentinel, broken), Case("ok", "ok", ok)))
            payload = dst.read_text(encoding="utf-8")
            r = json.loads(payload)
            self.assertNotIn(tmp, payload)
        self.assertNotIn(sentinel, out + err + payload)
        self.assertEqual(code, 2)
        self.assertEqual([x["status"] for x in r["results"]], ["fail", "blocked", "pass"])
        self.assertEqual(r["results"][0]["checks"], {"produced_file": False, "used_fixture": True})
        self.assertEqual(r["results"][1]["checks"], {})
        self.assertIsNone(r["summary"]["pass_rate"])
        self.assertEqual(cli([], (Case("fail", sentinel, failure),))[0], 1)

    def test_timeout_cancels_fixture_and_still_runs_next_case(self):
        observed = []

        async def slow(path):
            try:
                await asyncio.sleep(10)
            finally:
                observed.append(path)
            return {"slept": True}

        r = asyncio.run(run_suite((Case("slow", "", slow), Case("next", "", ok)), timeout_seconds=.03))
        self.assertEqual(r["results"][0]["reason_code"], "timeout")
        self.assertEqual(r["results"][0]["status"], "blocked")
        self.assertEqual(r["results"][1]["status"], "pass")
        self.assertEqual(len(observed), 1)
        self.assertFalse(observed[0].exists())

    def test_fixture_self_cancellation_does_not_cancel_the_suite(self):
        async def cancelled(_):
            asyncio.current_task().cancel()
            await asyncio.sleep(0)
            return {"unreachable": True}

        r = asyncio.run(run_suite((Case("cancelled", "", cancelled), Case("next", "", ok))))
        self.assertEqual(r["results"][0]["reason_code"], "fixture_cancelled")
        self.assertEqual(r["results"][1]["status"], "pass")

    def test_unavailable_workspace_marks_each_planned_run(self):
        with tempfile.TemporaryDirectory() as t:
            r = asyncio.run(run_suite((Case("alpha", "", ok),), repeat=2, temp_root=Path(t) / "absent"))
        self.assertEqual(len(r["results"]), 2)
        self.assertTrue(all(x["reason_code"] == "workspace_error" for x in r["results"]))
        self.assertIsNone(r["summary"]["pass_rate"])

    def test_non_boolean_empty_or_private_check_names_are_blocked(self):
        for checks in ({}, {"a": 1}, {"a": "true"}, {"C:/sensitive/path": False}, {1: True}):
            async def malformed(_, checks=checks):
                return checks
            r = asyncio.run(run_suite((Case("bad", "", malformed),)))
            self.assertEqual((r["results"][0]["status"], r["results"][0]["checks"]), ("blocked", {}))
            self.assertNotIn("sensitive", json.dumps(r))

    def test_cli_list_checks_filters_does_not_execute_and_refuses_bad_inputs(self):
        async def never(_):
            raise AssertionError("list executed a case")

        cases = (Case("alpha", "First scenario", never), Case("beta", "Second scenario", never))
        code, out, _ = cli(["--list", "--case", "alpha"], cases)
        self.assertEqual(code, 0)
        self.assertIn("alpha", out)
        self.assertNotIn("beta", out)
        for args in (["--case", "missing"], ["--repeat", "0"], ["--repeat", "21"]):
            self.assertEqual(cli(args, cases)[0], 2)
        self.assertEqual(cli([], (cases[0], cases[0]))[0], 2)
        self.assertEqual(cli([], ())[0], 2)
        self.assertEqual(cli([], (Case("alpha", "", ok),))[0], 0)

    def test_output_never_replaces_existing_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            existing = Path(tmp) / "keep.json"
            existing.write_text("keep", encoding="utf-8")
            self.assertEqual(cli(["--output", str(existing)], (Case("alpha", "", ok),))[0], 2)
            self.assertEqual(existing.read_text(encoding="utf-8"), "keep")
