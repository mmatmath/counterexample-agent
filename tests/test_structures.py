import tempfile
import time
import unittest
from itertools import islice
from pathlib import Path
from unittest.mock import Mock

from contest_agent.agent import Agent, Settings
from contest_agent.native import fixed_vector_candidates, score_properties
from contest_agent.pack import Source, Task
from contest_agent.runner import Run
from contest_agent.strategy import js_call, score_input
from contest_agent.structures import declared_cpu_limit, infer_structure


GRAPH_SAMPLE = "3 2\n1 2\n2 3\n1 3\n"


class StructureTests(unittest.TestCase):
    def test_recipe_selection_and_invalid_input_screening(self):
        statement = "Given a connected undirected graph, answer a query."
        graph = infer_structure(statement, ((GRAPH_SAMPLE, "0\n"),))
        self.assertIsNotNone(graph)
        disconnected = "4 3\n1 2\n1 2\n3 4\n1 4\n"
        self.assertEqual(graph.rejection(disconnected), "graph must be connected")
        self.assertIsNone(infer_structure(statement, (("3 2\n1 2 10\n2 3 20\n1 3\n", "0\n"),)))
        recipes = list(islice(graph.candidates(9), 9))
        self.assertTrue(all(graph.rejection(raw) is None for _, raw in recipes))
        self.assertGreater(max(int(raw.split()[0]) for _, raw in recipes), 10_000)
        self.assertIn("layered_paths", {name for name, _ in recipes})

        task = Task("graph", statement, Source("ref.py", ""), {"graph-1": Source("alt.py", "")},
                    ((GRAPH_SAMPLE, "0\n"),))
        model = Mock()
        model.ask.return_value = {"cases": [disconnected]}
        runner = Mock()
        runner.prepare.side_effect = lambda source: [source.name]
        runner.run.return_value = Run("ok", "0\n", 0.01)
        with tempfile.TemporaryDirectory() as tmp:
            agent = Agent(Path(tmp), runner, Settings(0, 0, 1000, 1, "iterative", 1, time.monotonic() + 20,
                                                       tool_rounds=1, feedback_rounds=0), model, "test")
            plan = {"mode": "tokens", "validator": "function valid(s) { const w=integerWords(s); "
                    "return w && w.length === 2 * Number(w[1]) + 4; }"}
            report = agent.search(task, agent.assess(task, plan, "test"))
        self.assertEqual(report["feedback"][0][0]["observations"][0]["reason"], "graph must be connected")
        self.assertTrue(all(call.args[1] == GRAPH_SAMPLE for call in runner.run.call_args_list))

    def test_query_names_are_distinct_and_recipes_preserve_declared_shapes(self):
        words = infer_structure("All names are distinct.", (("2\na\nb\n1\n2\n", ""),))
        self.assertEqual(words.rejection("2\na\na\n1\n2\n"), "expected distinct lowercase words")
        self.assertTrue(all(words.rejection(raw) is None for _, raw in words.candidates(8)))
        vectors = fixed_vector_candidates((("9\n1 2 3 4 5\n", ""),), 9)
        cases = [raw for _, raw in vectors]
        self.assertEqual(len(set(cases)), 24)
        self.assertTrue(all(len(raw.splitlines()[1].split()) == 5 for raw in cases))
        self.assertTrue(all(score_input(raw.split()) for _, raw in score_properties(8)))

    def test_declared_cpu_limit_and_argument_escaping(self):
        self.assertEqual(declared_cpu_limit("Лимиты этапа: 0,5 секунды CPU, 256 МиБ памяти."), 0.5)
        self.assertEqual(declared_cpu_limit("Time limit: 2 seconds CPU"), 2)
        self.assertIsNone(declared_cpu_limit("Time limit: 2 seconds"))
        text = "a\0b\n'😀"
        self.assertEqual(js_call("function check(s) { return s; }", "check", text), text)

    def test_math_random_uses_the_generator_seed(self):
        generator = "function generate() { return [Math.random(), Math.random()]; }"
        first = js_call(generator, "generate", 3)
        self.assertEqual(js_call(generator, "generate", 3), first)
        self.assertNotEqual(js_call(generator, "generate", 4), first)
