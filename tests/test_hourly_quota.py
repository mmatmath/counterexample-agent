"""Local quota, configuration and client discovery regressions (no external API)."""
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hb.config import Config, setting
from hb.llm import BudgetExceeded, LLM, _read_stream
from hb.quota import HourlyQuota
from hb.server import _client, client_path


class RuntimeConfigTest(unittest.TestCase):
    def test_reads_environment_after_import(self):
        with patch.dict(os.environ, {"HB_WORKERS": "3", "HB_SCHEMA": "0", "HB_HOURLY_TOKENS": ""}):
            self.assertEqual(Config().workers, 3)
            self.assertIs(setting("HB_SCHEMA"), False)
            self.assertEqual(setting("HB_HOURLY_TOKENS"), 95_000)
        with patch.dict(os.environ, {"HB_WORKERS": "9", "HB_SCHEMA": "1"}):
            self.assertEqual(Config().workers, 9)
            self.assertIs(setting("HB_SCHEMA"), True)

    def test_explicit_client_wins_and_bad_output_is_reported(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"HB_CLIENT": "missing.py"}):
            bad = Path(folder) / "dummy.py"
            bad.write_text("print('invalid')", encoding="utf-8")
            self.assertEqual(client_path(bad), bad)
            self.assertEqual(_client("progress", client=bad)["error"]["code"], "BAD_CLIENT_OUTPUT")


class HourlyAccountingTest(unittest.TestCase):
    def test_shared_across_clients_and_only_counts_prompt(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {
                "HB_HOURLY_TOKENS": "10", "HB_QUOTA_WAIT": "0", "HB_DEADLINE": "0", "HB_STREAM": "0"}):
            cfg = Config(work_dir=folder, roles="math_review", api_key="fixture", token_budget=0, sol_tokens=0)
            left, right = LLM(cfg), LLM(cfg)
            response = io.BytesIO(json.dumps({"choices": [{"message": {"content": "answer"}}],
                                              "usage": {"prompt_tokens": 10, "completion_tokens": 100}}).encode())
            response.headers = {}
            with patch("hb.llm.urllib.request.urlopen", return_value=response) as network:
                self.assertEqual(left.chat([]), "answer")
                self.assertEqual(left.tokens, 110)
                self.assertEqual(right.last_hour(), 10)
                self.assertTrue(right.quota_blocked())
                # Cached completions are usable without a new reservation.
                self.assertEqual(right.chat([]), "answer")
                with self.assertRaises(BudgetExceeded):
                    right.chat_tools([], [])
                network.assert_called_once()

    def test_concurrent_reservations_and_expiry(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "quota.db"
            one, two = HourlyQuota(db, "team", 100), HourlyQuota(db, "team", 100)
            start = threading.Barrier(2)
            def reserve(quota):
                start.wait(2)
                return quota.reserve(70)
            with ThreadPoolExecutor(2) as pool:
                claims = list(pool.map(reserve, [one, two]))
            self.assertEqual(sum(key is not None for key, _ in claims), 1)
            self.assertEqual(two.used(), 70)
            # Another independent process sees the same reservation.
            script = "from hb.quota import HourlyQuota; import sys; print(HourlyQuota(sys.argv[1], 'team', 100).used())"
            output = subprocess.check_output([sys.executable, "-c", script, str(db)],
                                             cwd=Path(__file__).resolve().parents[1], text=True)
            self.assertEqual(output.strip(), "70")
            with patch("hb.quota.time.time", return_value=time.time() + 3601):
                self.assertEqual(one.used(), 0)
                self.assertIsNotNone(one.reserve(100)[0])

    def test_stream_can_recover_completed_code_on_interruption(self):
        def stream():
            event = {"choices": [{"delta": {"content": "```py\n1\n```"}}]}
            yield ("data: " + json.dumps(event)).encode()
            raise ConnectionResetError("fixture")
        content, usage = _read_stream(stream())
        self.assertIn("1", content)
        self.assertEqual(usage, {})


if __name__ == "__main__":
    unittest.main()
