import json
import subprocess
import sys
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
from zipfile import ZipFile

from contest_agent.agent import ROLE_GUIDANCE, Agent, Settings
from contest_agent.model import BudgetExceeded, Caps, Ledger, ModelError, Qwen
from contest_agent.native import candidates, property_candidates
from contest_agent.pack import Source, Task
from contest_agent.runner import Run, Runner, compare_sources
from contest_agent.shrink import minimize
from contest_agent.strategy import Plan, PlanError


PLAN = {
    "mode": "custom",
    "validator": r"function valid(s) { return /^[1-9][0-9]?\s*$/.test(s); }",
    "checker": r"""function check(s, out, expected) {
        const words = out.trim().split(/\s+/);
        return words.length === 2 && words.every(w => /^\d+$/.test(w))
               && words.map(Number).reduce((a,b) => a+b) === Number(s);
    }""",
    "generator": "function generate(seed, family, size) { return String(size + 1) + '\\n'; }",
    "probes": [{"sample": 0, "output": "1 1", "accept": True},
               {"sample": 0, "output": "1 2", "accept": False}],
}


class LedgerTests(unittest.TestCase):
    def test_rate_limit_defers_queued_calls_without_reserving_tokens(self):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(429)
                self.send_header("Retry-After", "30")
                self.end_headers()

            def log_message(self, *_):
                pass

        with TemporaryDirectory() as directory, ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            ledger = Ledger(Path(directory) / "tokens.db", "one", Caps(1000, 100, 1000, 100))
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            model = Qwen(f"http://127.0.0.1:{server.server_port}/v1", "fake", "fake", ledger, 2, None)
            try:
                with self.assertRaisesRegex(ModelError, "HTTP 429"):
                    model.ask("1", "logic", "system", "prompt", 30)
                with self.assertRaisesRegex(ModelError, "deferred"):
                    model.ask("1", "scale", "system", "prompt", 30)
            finally:
                server.shutdown()
                worker.join()
            self.assertEqual(ledger.report()["requests"], 1)

    def test_parallel_reservation_and_missing_usage(self):
        with TemporaryDirectory() as directory:
            ledger = Ledger(Path(directory) / "tokens.db", "a", Caps(100, 100, 100, 100))

            def reserve(_):
                try:
                    return ledger.reserve("1", "plan", 60, 20)
                except BudgetExceeded:
                    return None

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(reserve, range(2)))
            ids = [request for request in results if request is not None]
            self.assertEqual(len(ids), 1)
            ledger.finish(ids[0], "bad_json", {"prompt_tokens": 30, "completion_tokens": 10})
            request = ledger.reserve("2", "logic", 60, 30)
            ledger.finish(request, "transport_error", None)
            report = ledger.report()
            self.assertEqual((report["actual_input"], report["actual_output"]), (30, 10))
            self.assertEqual((report["unreported_input_reserve"], report["unreported_output_reserve"]), (60, 30))
            next_run = Ledger(Path(directory) / "tokens.db", "b", Caps(100, 100, 100, 100))
            with self.assertRaises(BudgetExceeded):
                next_run.reserve("3", "plan", 11, 1)

    def test_usage_recorded_when_http_response_contains_invalid_model_json(self):
        with TemporaryDirectory() as directory:
            ledger = Ledger(Path(directory) / "tokens.db", "one", Caps(1000, 100, 1000, 100))
            class Handler(BaseHTTPRequestHandler):
                def do_POST(self):
                    self.rfile.read(int(self.headers["Content-Length"]))
                    body = {"choices": [{"message": {"content": "invalid"}}],
                            "usage": {"prompt_tokens": 24, "completion_tokens": 4}}
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(json.dumps(body).encode())

                def log_message(self, *_):
                    pass

            with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    qwen = Qwen(f"http://127.0.0.1:{server.server_port}/v1", "fake", "fake", ledger, 2, None)
                    with self.assertRaises(ModelError):
                        qwen.ask("1", "plan", "system", "prompt", 30)
                finally:
                    server.shutdown()
                    thread.join()
            report = ledger.report()
            self.assertEqual(report["events"][0]["status"], "bad_json")
            self.assertEqual((report["actual_input"], report["actual_output"]), (24, 4))


class SearchTests(unittest.TestCase):
    def test_numeric_properties_preserve_counted_shape(self):
        probes = list(property_candidates("tokens", (("2\n110\n280\n", ""),), 1, []))
        by_property = dict(probes)
        self.assertEqual(by_property["negative"].split()[0], "2")
        self.assertIn("-1", by_property["negative"].split()[1:])
        self.assertTrue(any(len(word) > sys.int_info.default_max_str_digits
                            for word in by_property["decimal_digits"].split()[1:]))

    def test_repairs_only_input_and_still_checks_sample_while_waiting(self):
        broken = {**PLAN, "validator": "function valid(s) { return true; }"}
        model = Mock(url="http://test/v1/chat/completions", model="test")
        model.ask.side_effect = [broken, {"validator": PLAN["validator"], "checker": "", "generator": ""}]
        task = Task("sample", "Print any two non-negative integers whose sum is n.",
                    Source("correct.py", "print(0, int(input()))"),
                    {"sample-1": Source("wrong.py", "print(1, 0)"),
                     "sample-2": Source("alternative.py", "print(int(input()), 0)")},
                    (("2\n", "0 2\n"),))
        with TemporaryDirectory() as folder:
            root = Path(folder)
            agent = Agent(root, Runner(root / "build", "g++", 2),
                          Settings(4, 0, 1000, 1, "iterative", 1, time.monotonic() + 20), model, "test")
            partial = agent.prepare(task)
            self.assertEqual(set(partial.issues), {"input"})
            self.assertEqual(set(agent.search(task, partial)["findings"]), {"sample-1"})
            repaired = agent.prepare(task, partial)
            self.assertFalse(repaired.issues)
            self.assertEqual(repaired.plan.checker, PLAN["checker"])
            self.assertEqual(repaired.plan.generator, PLAN["generator"])
            self.assertEqual(agent.prepare(task).status, "cached")
            self.assertEqual(model.ask.call_count, 2)

    def test_valid_input_plan_can_run_with_a_failed_checker_and_keep_small_timeout(self):
        broken = {**PLAN, "checker": "function check(s, out, expected) { return false; }", "probes": []}
        task = Task("arithmetic", "Choose two numbers with sum n.", Source("correct.py", ""),
                    {key: Source(key + ".py", "") for key in ("failure", "disagreement", "slow")},
                    (("1\n", "1 0\n"),))
        with TemporaryDirectory() as folder:
            root = Path(folder)
            runner = Mock()
            runner.prepare.side_effect = lambda source: source.name

            def execute(command, raw, cwd):
                if raw == "2\n" and command == "failure.py":
                    return Run("re", "", 0.01)
                if raw == "2\n" and command == "slow.py":
                    return Run("timeout", "", 0.01)
                return Run("ok", "0 0" if command == "disagreement.py" else f"{raw.strip()} 0", 0.01)

            runner.run.side_effect = execute
            agent = Agent(root, runner, Settings(1, 0, 1000, 1, "local", 1, time.monotonic() + 20), None, "test")
            partial = agent.assess(task, broken, "test")
            self.assertEqual(set(partial.issues), {"output"})
            result = agent.search(task, partial)
            self.assertEqual(set(result["findings"]), {"failure"})
            self.assertEqual(result["findings"]["failure"]["verdict"], "RE")
            self.assertEqual(result["timing_or_output_candidates"]["slow"]["family"], "small")

    def test_specialists_receive_distinct_targets_when_enough_remain(self):
        task = Task("arithmetic", "Choose two numbers with sum n.", Source("correct.py", ""),
                    {f"variant-{i}": Source(f"variant-{i}.py", "") for i in range(len(ROLE_GUIDANCE))},
                    (("2\n", "0 2\n"),))
        with TemporaryDirectory() as folder:
            runner = Mock()
            runner.run.return_value = Run("ok", "0 2", 0.01)
            model = Mock()
            model.ask.return_value = {"hypothesis": "none", "cases": []}
            agent = Agent(Path(folder), runner, Settings(0, 0, 1000, 1, "iterative", len(ROLE_GUIDANCE),
                                                        time.monotonic() + 20), model, "test")
            feedback = agent.search(task, agent.assess(task, PLAN, "test"))["feedback"][0]
            self.assertEqual({entry["role"] for entry in feedback}, set(ROLE_GUIDANCE))
            self.assertEqual({entry["target"] for entry in feedback}, set(task.targets))

    def test_serial_specialists_see_previous_results_and_stop_after_solving(self):
        task = Task("arithmetic", "Choose two numbers with sum n.", Source("correct.py", ""),
                    {name: Source(f"{name}.py", "") for name in ("first", "second")}, (("2\n", "0 2\n"),))
        with TemporaryDirectory() as folder:
            runner = Mock()
            runner.prepare.side_effect = lambda source: source.name

            def execute(command, raw, cwd):
                n = int(raw)
                if (command, n) in {("first.py", 3), ("second.py", 4)}:
                    return Run("ok", "0 0", 0.01)
                return Run("ok", f"0 {n}", 0.01)

            runner.run.side_effect = execute
            model = Mock()
            model.ask.side_effect = [{"cases": ["3\n"]}, {"cases": ["4\n"]}]
            settings = Settings(0, 0, 1000, 1, "iterative", len(ROLE_GUIDANCE), time.monotonic() + 20,
                                serial_specialists=True)
            agent = Agent(Path(folder), runner, settings, model, "test")
            result = agent.search(task, agent.assess(task, PLAN, "test"))
            self.assertEqual(set(result["findings"]), set(task.targets))
            self.assertEqual(model.ask.call_count, 2)
            second_prompt = model.ask.call_args_list[1].args[3]
            self.assertIn("Still open: second", second_prompt)
            self.assertIn("reference_output", second_prompt)

    def test_diff_limits_textual_comparison_to_related_sources(self):
        correct = Source("base.py", "n = int(input())\nif n <= 10:\n    print(n)\n")
        variant = Source("other.py", "n = int(input())\nif n < 10:\n    print(n)\n")
        self.assertIn("if n < 10", compare_sources(correct, variant)["diff"])
        different_language = Source("other.cpp", "int main() { return 0; }")
        self.assertNotIn("diff", compare_sources(correct, different_language))

    def test_native_candidates_use_sample_layout_and_dependent_length(self):
        layout = [{"fields": [{"name": "n", "min": 1, "max": 3}]},
                  {"repeat": "n", "fields": [{"min": 10, "max": 20}, {"min": 0, "max": 1}]}]
        samples = (("2\n10 0\n11 1\n", ""),)
        plan = Plan.from_json({"mode": "tokens", "layout": layout})
        result = next(candidates(plan.mode, plan.layout, samples))
        self.assertEqual([len(row.split()) for row in result.splitlines()], [1, 2, 2])
        self.assertTrue(plan.valid(result, 1000))

    def test_hypothesis_minimizes_without_losing_failure(self):
        def wrong(text):
            return len(text.split()) == 1 and int(text) > 40

        result, probes = minimize("900000\n", wrong, 12, 1)
        self.assertTrue(wrong(result))
        self.assertLess(len(result), len("900000\n"))
        self.assertLessEqual(probes, 12)

    def test_declarative_layout_rejects_extra_and_out_of_range_tokens(self):
        plan = Plan.from_json({"mode": "tokens", "layout": [
            {"fields": [{"name": "n", "min": 1, "max": 3}]},
            {"repeat": "n", "fields": [{"min": 10, "max": 20}]},
        ]})
        plan.calibrate((("2\n10 20\n", "30\n"),), 100)
        self.assertFalse(plan.valid("2 10 20 0", 100))
        self.assertFalse(plan.valid("2 9 20", 100))

    def test_score_matrix_checks_feasibility_and_accepts_draws(self):
        plan = Plan.from_json({"mode": "score_matrix"})
        self.assertFalse(plan.valid("4 6 6 0 0", 100))
        self.assertFalse(plan.valid("4 3 3 3 3 0", 100))
        self.assertTrue(plan.valid("4 3 3 3 3", 100))
        self.assertTrue(plan.check("4 3 3 3 3", "0 1 1 1\n1 0 1 1\n1 1 0 1\n1 1 1 0", ""))
        self.assertFalse(plan.check("4 3 3 3 3", "0 0 1 1\n1 0 1 1\n1 1 0 1\n1 1 1 0", ""))

    def test_construction_checker_accepts_alternative_and_rejects_weak_validator(self):
        plan = Plan.from_json(PLAN)
        samples = (("2\n", "0 2\n"),)
        plan.calibrate(samples, 100)
        self.assertTrue(plan.check("2\n", "1 1", "0 2"))
        self.assertFalse(plan.check("2\n", "1 2", "0 2"))
        weak = Plan.from_json({**PLAN, "validator": "function valid(s) { return true; }"})
        with self.assertRaises(PlanError):
            weak.calibrate(samples, 100)

    def test_unseen_package_through_cli_and_cache(self):
        followup_prompts = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                answer = PLAN
                if request["messages"][0]["content"].startswith("Find tests"):
                    followup_prompts.append(request["messages"][1]["content"])
                    answer = {"hypothesis": "check a non-sample", "cases": ["4\n"]}
                result = {"choices": [{"message": {"content": json.dumps(answer)}}],
                          "usage": {"prompt_tokens": 370, "completion_tokens": 190}}
                assert request["model"] == "test-model"
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(result).encode())

            def log_message(self, *_):
                pass

        with TemporaryDirectory() as directory, ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            root = Path(directory)
            archive, result_zip, state = root / "tasks.zip", root / "result.zip", root / "state"
            with ZipFile(archive, "w") as pack:
                pack.writestr("77/statement.md", "Print any two non-negative integers whose sum is n.\n"
                              "**Input**\n```\n2\n```\n**Output**\n```\n0 2\n```\n")
                pack.writestr("77/77-correct.py", "print(0, int(input()))")
                pack.writestr("77/77-1.py", "n=int(input()); print(1, 1 if n == 2 else n)")
                pack.writestr("77/77-2.py", "n=int(input()); print(n, 0)")
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            from os import environ
            cmd = [sys.executable, "-m", "contest_agent", "--state", str(state), "run", str(archive),
                   "--cases", "24", "--endpoint", f"http://127.0.0.1:{server.server_port}/v1",
                   "--model", "test-model", "--zip", str(result_zip)]
            try:
                first = subprocess.run(cmd + ["--mode", "one-shot"], env=environ | {"HACK_TOKEN": "test"},
                                       check=True, capture_output=True, timeout=20)
                replay = subprocess.run(cmd + ["--mode", "iterative", "--cases", "0",
                                                 "--feedback-rounds", "2", "--code-diff"],
                                        env=environ | {"HACK_TOKEN": "test"}, check=True, capture_output=True, timeout=20)
            finally:
                server.shutdown()
                thread.join()
            result = json.loads(first.stdout)
            self.assertEqual(result["found"], 1)
            self.assertEqual((result["usage"]["actual_input"], result["usage"]["actual_output"]), (370, 190))
            self.assertEqual(json.loads(replay.stdout)["usage"]["requests"], 2)
            self.assertEqual(len(followup_prompts), 2)
            self.assertIn("Source comparison:", followup_prompts[0])
            self.assertIn("Feedback from executing your previous proposals:", followup_prompts[1])
            self.assertIn("reference_output", followup_prompts[1])
            with ZipFile(result_zip) as pack:
                self.assertEqual(pack.namelist(), ["77-1.in"])
            second = subprocess.run(cmd + ["--mode", "local"], check=True, capture_output=True, timeout=20)
            local = json.loads(second.stdout)
            self.assertEqual(local["tasks"][0]["plan"], "cached")
            self.assertEqual(local["found"], 1)
            self.assertEqual(local["usage"]["requests"], 0)

            judges = root / "judges" / "77"
            judges.mkdir(parents=True)
            (judges / "validator.py").write_text(
                "import sys\np=sys.stdin.read().split()\nsys.exit(0 if len(p)==1 and "
                "p[0].isdigit() and 1<=int(p[0])<=99 else 1)\n", encoding="utf-8")
            (judges / "checker.py").write_text(
                "import sys\nfrom pathlib import Path\n"
                "n=int(Path(sys.argv[1]).read_text())\n"
                "a=Path(sys.argv[2]).read_text().split()\n"
                "sys.exit(0 if len(a)==2 and all(x.isdigit() for x in a) and "
                "sum(map(int,a))==n else 1)\n", encoding="utf-8")
            report = root / "with-false-positive.json"
            false_positive = root / "alternative.in"
            false_positive.write_text("2\n", encoding="utf-8")
            local["tasks"][0]["findings"]["77-2"] = {"verdict": "WA", "input": str(false_positive)}
            report.write_text(json.dumps(local), encoding="utf-8")
            scored = subprocess.run([sys.executable, "-m", "contest_agent", "--state", str(state),
                                     "verify", str(archive), str(report), str(judges.parent)],
                                    check=True, capture_output=True, timeout=20)
            checked = json.loads(scored.stdout)
            self.assertEqual(checked["confirmed"], 1)
            self.assertEqual(checked["counts"], {"confirmed_wa": 1, "valid_alternative": 1})
