"""Regression tests for mathematical review budgets and concurrent completion cache writes."""
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hb.config import Config
from hb.llm import BudgetExceeded, LLM


class ModelClientTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.llm = LLM(Config(work_dir=folder.name, api_key="fixture", roles="math_review",
                              token_budget=0, sol_tokens=0, llm_parallel=2))
        self.dir = Path(self.llm.cache_dir)
        self.requests = []
        env = patch.dict(os.environ, {"HB_STREAM": "0", "HB_DEADLINE": "0"})
        env.start()
        self.addCleanup(env.stop)
        fake = patch("hb.llm.urllib.request.urlopen", side_effect=self.reply)
        fake.start()
        self.addCleanup(fake.stop)

    def reply(self, request, timeout):
        self.requests.append(json.loads(request.data))
        response = io.BytesIO(json.dumps({"choices": [{"message": {"content": "5"}}],
                                          "usage": {"prompt_tokens": 3, "completion_tokens": 1}}).encode())
        response.headers = {}
        return response

    def test_zero_caps_still_count_usage_and_limit_one_response(self):
        self.llm.tokens_in = 5_000_000
        self.llm.by_key["2-1"] = 100_000
        tag = "2-1:math_review:review"
        self.assertEqual(self.llm.chat([], tag=tag, max_tokens=15), "5")
        self.assertEqual(self.llm.chat_tools([], [], tag=tag, max_tokens=7)["content"], "5")
        self.assertEqual(self.llm.tokens, 5_000_008)
        self.assertEqual(self.llm.used("2-1"), 100_008)
        self.assertEqual([r["max_tokens"] for r in self.requests], [15, 7])

    def test_positive_caps_apply_to_either_request_type(self):
        self.llm.cfg.sol_tokens = 4
        self.llm.chat([], tag="2-1:math_review:propose")
        with self.assertRaises(BudgetExceeded):
            self.llm.chat_tools([], [], tag="2-1:math_review:review")
        self.llm.chat_tools([], [], tag="2-2:math_review")
        self.llm.cfg.token_budget = 8
        with self.assertRaises(BudgetExceeded):
            self.llm.chat([], sample=1, tag="3-1:math_review")
        self.assertEqual(len(self.requests), 2)

    def test_deadline_still_applies_without_token_caps(self):
        with patch.dict(os.environ, {"HB_DEADLINE": str(time.time() + 5)}):
            with self.assertRaises(BudgetExceeded):
                self.llm.chat([])
            with self.assertRaises(BudgetExceeded):
                self.llm.chat_tools([], [])
        self.assertEqual(self.requests, [])

    def test_server_429_still_retries_without_local_token_caps(self):
        first = True
        self.llm.log = Mock()

        def throttled(request, timeout):
            nonlocal first
            if first:
                first = False
                raise urllib.error.HTTPError(request.full_url, 429, "busy", None, io.BytesIO(b"concurrency"))
            return self.reply(request, timeout)

        with patch("hb.llm.urllib.request.urlopen", side_effect=throttled) as request, patch("hb.llm.time.sleep") as sleep:
            self.assertEqual(self.llm.chat([], tag="2-1:math_review"), "5")
        self.assertEqual(request.call_count, 2)
        sleep.assert_called_once()
        self.llm.log.event.assert_any_call("llm_concurrency_wait", tag="2-1:math_review",
                                           backoff_seconds=round(sleep.call_args.args[0], 3))
        self.assertEqual(self.llm.tokens, 4)

    def test_old_partial_cache_is_repaired(self):
        self.llm.chat([])
        cached, = self.dir.glob("*.json")
        cached.write_text("{")
        self.assertEqual(self.llm.chat([]), "5")
        self.assertEqual(self.llm.chat([]), "5")
        self.assertEqual(len(self.requests), 2)

    def test_overlapping_writers_only_publish_complete_entries(self):
        cache = self.dir / "same-key.json"
        self.llm._save_cache(cache, {"text": "old"})
        partial, resume = threading.Event(), threading.Event()
        original_dump = json.dump

        def pause_first_writer(entry, file, **kwargs):
            if entry["text"] == "first":
                file.write('{"text":')
                file.flush()
                partial.set()
                if not resume.wait(5):
                    raise TimeoutError("test writer did not resume")
                file.write('"first"}')
            else:
                original_dump(entry, file, **kwargs)

        with patch("hb.llm.json.dump", side_effect=pause_first_writer), ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.llm._save_cache, cache, {"text": "first"})
            try:
                self.assertTrue(partial.wait(5))
                self.assertEqual(json.loads(cache.read_text())["text"], "old")
                second = pool.submit(self.llm._save_cache, cache, {"text": "second"})
                second.result(5)
                self.assertEqual(json.loads(cache.read_text())["text"], "second")
            finally:
                resume.set()
            first.result(5)
        self.assertEqual(json.loads(cache.read_text())["text"], "first")
        self.assertEqual(list(self.dir.iterdir()), [cache])


if __name__ == "__main__":
    unittest.main()
