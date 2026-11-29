"""Offline integration test for the Qwen proposal / peer review loop."""
import json
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hb.math_review import expand, math_review


class ReviewTest(unittest.TestCase):
    def test_constructions(self):
        parts = ["4\n", {"text": "5 ", "repeat": 2}, {"start": -1, "step": 3, "count": 2}]
        self.assertEqual(expand(parts, 11), b"4\n5 5 -1 2\n")
        for spec in ({"choices": [3, 7]}, {"low": 3, "high": 7}):
            parts = [dict(spec, seed=123, count=12)]
            vals = list(map(int, expand(parts, 256).split()))
            self.assertEqual(len(vals), 12)
            self.assertTrue(all(3 <= x <= 7 for x in vals))
            self.assertEqual(expand(parts, 256), expand(parts, 256))
        for recipe in ([{"text": "xx", "repeat": 100000000}], [{"count": 2}], ["abcde"], []):
            with self.assertRaises(ValueError):
                expand(recipe, 5)

    def test_peer_receives_measured_result(self):
        barrier = threading.Barrier(3, timeout=3)
        first = []
        reviews = []
        hits = []
        def chat(messages, *, tag, **kw):
            prompt = messages[-1]["content"]
            if tag.endswith(":propose"):
                first.append(prompt)
                barrier.wait()
                parts = ["2 2"]
            else:
                reviews.append(prompt)
                parts = ["1 2"]
            return json.dumps({"reason": "compare x+y with 2*x", "inputs": [parts]})

        def verdict(sol, data, *, observations):
            self.assertTrue(observations)
            x, y = map(int, data.split())
            return ("WA", "sum differs") if x + y != 2*x else (None, "passes")

        alive = {"1"}
        def record(sol, data, result, strategy, message):
            hits.append((strategy, data))
            alive.remove(sol)

        h = SimpleNamespace(key=lambda s: "toy-" + s, alive=alive, record=record,
                            llm=SimpleNamespace(chat=chat), task=SimpleNamespace(id="toy"),
                            log=SimpleNamespace(event=lambda *a, **kw: None),
                            cfg=SimpleNamespace(llm_parallel=3, llm_rounds=1, seed=0),
                            judge=SimpleNamespace(max_input_bytes=256, confirm=verdict,
                                                  validate=lambda data: (True, "")))
        roles = SimpleNamespace(h=h, _ctx=lambda *a, **kw: "Toy integer sum")
        self.assertTrue(math_review(roles, "1"))
        self.assertEqual(len(set(first)), 3)
        self.assertTrue(any("no confirmed difference" in prompt for prompt in reviews))
        self.assertEqual(hits, [("math_review", b"1 2\n")])


if __name__ == "__main__":
    unittest.main()
