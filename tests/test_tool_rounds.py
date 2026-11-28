import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile

from contest_agent.agent import MAX_TOOL_FEEDBACK
from contest_agent.model import Caps, Ledger, ModelDeadline, Qwen, QwenFallback
from contest_agent.runner import Run
from contest_agent.strategy import Plan
from contest_agent.timing import TimingProbes


PLAN = {"mode": "tokens", "layout": [{"fields": [{"min": 1, "max": 20}]}]}
FEEDBACK = "\nFeedback from executing your previous proposals: "


@contextmanager
def api(respond):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            code, payload = respond(self.path, request)
            self.send_response(code)
            if code == 429:
                self.send_header("Retry-After", "30")
            self.end_headers()
            if code == 200:
                result = {"choices": [{"message": {"content": json.dumps(payload)}}],
                          "usage": {"prompt_tokens": 80, "completion_tokens": 40}}
                self.wfile.write(json.dumps(result).encode())

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            worker.join()


def package(root, slow=False):
    file = root / "tasks.zip"
    with ZipFile(file, "w") as archive:
        archive.writestr("toy/statement.md", "Given 1 <= n <= 20 print 2*n.\n"
                         "**Input**\n```\n2\n```\n**Output**\n```\n4\n```\n")
        archive.writestr("toy/toy-correct.py", "n = int(input())\nprint(2 * n)\n")
        archive.writestr("toy/toy-1.py", "n = int(input())\nprint(2 * n + (n == 7))\n")
        if slow:
            archive.writestr("toy/toy-2.py", "from time import process_time\n"
                             "n = int(input())\n"
                             "end = process_time() + {6: .09, 8: .20}.get(n, 0)\n"
                             "while process_time() < end:\n    pass\nprint(2 * n)\n")
    return file


class ToolRoundTests(unittest.TestCase):
    def cli(self, state, *args, success=True, extra_env=None):
        env = os.environ | {"PRIMARY_TEST_KEY": "mock-primary", "PYTHONIOENCODING": "utf-8"}
        env.pop("FALLBACK_TEST_KEY", None)
        env.update(extra_env or {})
        command = [sys.executable, "-m", "contest_agent", "--state", str(state), *map(str, args)]
        run = subprocess.run(command, env=env, capture_output=True, encoding="utf-8", timeout=30)
        if success:
            self.assertEqual(run.returncode, 0, run.stderr)
            return json.loads(run.stdout)
        self.assertEqual(run.returncode, 2, run.stderr)
        return run.stderr

    def test_independent_feedback_revises_javascript_and_profiles_outside_zip(self):
        prompts = []

        def respond(path, request):
            system, prompt = [message["content"] for message in request["messages"]]
            if not system.startswith("Find tests"):
                return 200, PLAN
            prompts.append(prompt)
            if "Angle: logic." in prompt:
                history = json.loads(prompt.split(FEEDBACK, 1)[1])["observations"] if FEEDBACK in prompt else []
                if (any(item.get("candidate_output", "").split() == ["6"] for item in history)
                        and any(item["status"] == "generation_error" for item in history)):
                    return 200, {"hypothesis": "logic revised", "generator": "function generate() {return '7';}"}
                return 200, {"hypothesis": "logic-only", "cases": ["3", "500"],
                             "generator": "function generate() { return host.readFile('missing'); }"}
            return 200, {"hypothesis": "scale-only", "cases": ["6", "8"] if FEEDBACK not in prompt else []}

        with tempfile.TemporaryDirectory() as directory, api(respond) as endpoint:
            root = Path(directory)
            archive = package(root, slow=True)
            state = root / "state"
            out = root / "result.zip"
            result = self.cli(state, "run", archive, "--endpoint", endpoint, "--api-key-env", "PRIMARY_TEST_KEY",
                              "--hypotheses", 2, "--cases", 0, "--tool-rounds", 1, "--model-cases", 2,
                              "--timeout", 2, "--wall", 20, "--timing-candidates", 3, "--audit-inputs",
                              "--code-diff", "--zip", out)
            task = result["tasks"][0]
            self.assertEqual(set(task["findings"]), {"toy-1"}, task)
            self.assertEqual(task["findings"]["toy-1"]["family"], "qwen_logic")
            self.assertEqual(task["findings"]["toy-1"]["verdict"], "WA")
            self.assertEqual([entry["turn"] for batch in task["feedback"] for entry in batch], [1, 1, 2, 2])
            first_logic = task["feedback"][0][0]
            self.assertEqual(first_logic["counts"].get("found", 0), 0)
            self.assertEqual({entry["status"] for entry in first_logic["observations"]},
                             {"pass", "invalid", "generation_error"})
            self.assertTrue(any("not defined" in entry.get("reason", "") for entry in first_logic["observations"]))
            self.assertEqual(task["feedback"][1][0]["observations"][0]["first_token_difference"]["token"], 1)
            for prompt in prompts:
                self.assertIn("Reference source:", prompt)
                self.assertIn("Source comparison:", prompt)
                if FEEDBACK in prompt:
                    history = prompt.split(FEEDBACK, 1)[1]
                    self.assertLessEqual(len(history.encode()), MAX_TOOL_FEEDBACK)
                    expected = "logic-only" if "Angle: logic." in prompt else "scale-only"
                    self.assertEqual(json.loads(history)["hypothesis"], expected)
            profile = task["profiling"]["candidates"]["toy-2"]
            self.assertIn(profile["metric"], {"cpu", "wall"})
            self.assertEqual(Path(profile["input"]).read_text().strip(), "8")
            self.assertGreaterEqual(profile["reference_wall_headroom_seconds"], 1.0)
            self.assertEqual(len(profile["target_seconds"]), 3)
            self.assertGreaterEqual(task["profiling"]["screening"]["toy-2"]["reproducible"], 2)
            self.assertFalse(task["timing_or_output_candidates"])
            with ZipFile(out) as witnesses:
                self.assertEqual(witnesses.namelist(), ["toy-1.in"])
            judges = root / "judges" / "toy"
            judges.mkdir(parents=True)
            (judges / "validator.py").write_text("import sys\na=list(map(int,sys.stdin.read().split()))\n"
                                                 "sys.exit(not(len(a)==1 and 1<=a[0]<=20))", encoding="utf-8")
            (judges / "checker.py").write_text("from pathlib import Path\nimport sys\n"
                                               "n=int(Path(sys.argv[1]).read_text())\n"
                                               "sys.exit(Path(sys.argv[2]).read_text().split()!=[str(2*n)])",
                                               encoding="utf-8")
            report = state / "runs" / f"{result['run_id']}.json"
            verified = self.cli(state, "verify", archive, report, judges.parent)
            self.assertEqual((verified["confirmed"], verified["false_positives"], verified["unchecked"]), (1, 0, 0))
            self.assertEqual(verified["input_audit"]["counts"], {"accepted": 5})

    def test_cli_fallback_on_http_429_unavailable_and_provider_quota(self):
        received = []
        primary_status = 429

        def respond(path, request):
            received.append(path)
            return (primary_status, PLAN) if path.startswith("/primary/") else (200, PLAN)

        with tempfile.TemporaryDirectory() as directory, api(respond) as endpoint:
            root = Path(directory)
            archive = package(root)
            command = ("run", archive, "--endpoint", endpoint + "/primary", "--api-key-env", "PRIMARY_TEST_KEY",
                       "--mode", "one-shot", "--cases", 0)
            fallback = ("--fallback-endpoint", endpoint + "/fallback", "--fallback-key-env", "FALLBACK_TEST_KEY")
            keys = {"FALLBACK_TEST_KEY": "mock-fallback"}
            for scenario in ("http_429", "http_503", "provider_budget"):
                with self.subTest(scenario=scenario):
                    received.clear()
                    primary_status = 503 if scenario == "http_503" else 429
                    flags = ("--hourly-input-limit", 0, "--fallback-hourly-input-limit", 100000) if scenario == "provider_budget" else ()
                    result = self.cli(root / scenario, *command, *fallback, *flags, extra_env=keys)
                    self.assertEqual(result["tasks"][0]["plan"], "plan")
                    by_provider = result["usage"]["by_provider"]
                    self.assertEqual(by_provider["primary"]["by_role"]["plan"]["statuses"], {scenario: 1})
                    self.assertEqual(by_provider["fallback"]["by_role"]["plan"]["actual_input"], 80)
                    self.assertEqual(received[-1], "/fallback/chat/completions")
                    self.assertEqual(len(received), 1 if scenario == "provider_budget" else 2)
            received.clear()
            no_key = self.cli(root / "no-key", *command, *fallback, success=False)
            self.assertIn("FALLBACK_TEST_KEY", no_key)
            self.assertFalse(received)
            no_endpoint = self.cli(root / "no-endpoint", *command, extra_env=keys)
            self.assertEqual(set(no_endpoint["usage"]["by_provider"]), {"primary"})
            self.assertEqual(received, ["/primary/chat/completions"])
            received.clear()
            limited = self.cli(root / "run-cap", *command, *fallback, "--input-budget", 1, extra_env=keys)
            self.assertEqual(limited["usage"]["statuses"], {"run_budget": 1})
            self.assertFalse(received)

    def test_cli_repairs_both_invalid_checker_and_generator(self):
        repair_prompts = []
        working = {
            "checker": "function check(raw, actual) { const w=integerWords(actual); "
                       "return !!w && w.length === 2 && w.every(x => Number(x) >= 0) "
                       "&& Number(w[0]) + Number(w[1]) === Number(raw); }",
            "generator": "function generate() { return '3'; }",
        }

        def respond(path, request):
            system, prompt = [message["content"] for message in request["messages"]]
            if system.startswith("Repair"):
                repair_prompts.append(prompt)
                return 200, working
            return 200, {**PLAN, "mode": "custom", "checker": "function check( {",
                         "generator": "function generate() { throw Error('broken generator'); }"}

        with tempfile.TemporaryDirectory() as directory, api(respond) as endpoint:
            root = Path(directory)
            archive = root / "tasks.zip"
            with ZipFile(archive, "w") as z:
                z.writestr("pair/statement.md", "Print two nonnegative integers with sum n (1..20).\n"
                           "**Input**\n```\n2\n```\n**Output**\n```\n0 2\n```\n")
                z.writestr("pair/pair-correct.py", "n=int(input()); print(0,n)\n")
                z.writestr("pair/pair-1.py", "n=int(input()); print(1,n-1 if n==2 else n)\n")
            result = self.cli(root / "state", "run", archive, "--endpoint", endpoint,
                              "--api-key-env", "PRIMARY_TEST_KEY", "--cases", 1)
            report = result["tasks"][0]
            self.assertEqual(len(repair_prompts), 1)
            self.assertIn("broken generator", repair_prompts[0])
            self.assertIn("SyntaxError", repair_prompts[0])
            self.assertIn("Published sample excerpts", repair_prompts[0])
            self.assertEqual(report["calibration_issues"], {})
            self.assertEqual(report["findings"]["pair-1"]["verdict"], "WA")

    def test_total_http_deadline_stops_waiting_and_does_not_trigger_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = Ledger(Path(directory) / "tokens.db", "one", Caps(1000, 100, 1000, 100))
            endpoint = "http://127.0.0.1/v1"
            fallback = Qwen(endpoint, "model", "test", ledger, 2, None, provider="fallback")
            complete = threading.Event()
            opener = Mock()

            def stalled(*args, **kwargs):
                complete.wait(5)
                raise OSError("mock stopped")

            opener.open.side_effect = stalled
            try:
                with patch("contest_agent.model.build_opener", return_value=opener):
                    start = time.monotonic()
                    primary = Qwen(endpoint, "model", "test", ledger, 2, None, deadline=start + 0.3)
                    with self.assertRaises(ModelDeadline):
                        QwenFallback(primary, fallback).ask("1", "logic", "system", "prompt", 20)
                    self.assertLess(time.monotonic() - start, 3)
                self.assertEqual(ledger.report()["statuses"], {"wall_budget": 1})
                self.assertEqual(set(ledger.report()["by_provider"]), {"primary"})
            finally:
                complete.set()


class TimingProbeTests(unittest.TestCase):
    def test_measurement_disagreement_crash_and_timeout_are_screened_out(self):
        raw = "2\n"
        digest = hashlib.sha256(raw.encode()).digest()
        plan = Plan.from_json(PLAN)
        for later in (Run("ok", "5", .2), Run("re", "", .2), Run("timeout", "", 2)):
            with self.subTest(status=later.status), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                probes = TimingProbes(2, root / "work")
                gold = Run("ok", "4", .014)
                probes.observe("toy-2", digest, raw, "qwen_scale", gold, Run("ok", "4", .2), ["ref"], ["target"])
                runner = Mock(timeout=2)
                runner.run.side_effect = [gold, later]
                result = probes.confirm(runner, plan, ["toy-2"], time.monotonic() + 2, root)
                self.assertEqual(result["candidates"], {})
                self.assertEqual(result["screening"]["toy-2"]["incomplete_or_disagreement"], 1)
                self.assertFalse((root / "profiled").exists())

    def test_search_timeout_is_remeasured_above_the_search_cap(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            probes = TimingProbes(1, root / "work")
            raw = "2\n"
            probes.observe("toy-2", hashlib.sha256(raw.encode()).digest(), raw, "stress",
                           Run("ok", "4", .01, cpu_seconds=.01), Run("timeout", "", 1),
                           ["ref"], ["target"])
            runner = Mock(timeout=1)
            runner.run.side_effect = lambda command, *_args, **_kwargs: (
                Run("ok", "4", .01 if command == ["ref"] else 1.2,
                    cpu_seconds=.01 if command == ["ref"] else 1.2))
            result = probes.confirm(runner, Plan.from_json(PLAN), ["toy-2"], time.monotonic() + 10,
                                    root, declared_cpu_limit=2)
            self.assertEqual(result["timeouts"], {})
            self.assertEqual(result["candidates"]["toy-2"]["target_median_fraction_of_cpu_limit"], 0.6)
            cap = [call.kwargs["timeout"] for call in runner.run.call_args_list if call.args[0] == ["target"]]
            self.assertEqual(cap, [4, 4, 4])


if __name__ == "__main__":
    unittest.main()
