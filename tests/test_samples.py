"""Offline examples for the sample parser, reference answers and output checker probes."""
import unittest

from hb.compare import same_answer
from hb.judge import output_shapes, token_shape
from hb.prepare import negative_probes, perturbed_outputs, regex_samples
from run import MULTI_RE, statement_eps


class StatementExamples(unittest.TestCase):
    def test_plain_examples_stop_before_notes(self):
        text = "A sum.\nExamples\nInput\n2\n1 3\nOutput\n4\nInput\n1\n0\nOutput\n0\nNotes\nTrailing note.\n"
        self.assertEqual(regex_samples(text), [
            {"input": "2\n1 3\n", "output": "4\n"},
            {"input": "1\n0\n", "output": "0\n"},
        ])

    def test_markdown_samples_and_whitespace(self):
        fence = chr(96) * 3
        text = f"## Example\nInput\n{fence}\n2\n4 5\n{fence}\nOutput\n{fence}\n9\n{fence}\n"
        samples = regex_samples(text)
        self.assertEqual(samples, [{"input": "2\n4 5\n", "output": "9\n"}])
        self.assertTrue(same_answer(samples[0]["output"].encode(), b" 9 \n"))
        self.assertFalse(same_answer(samples[0]["output"].encode(), b"8\n"))

    def test_probe_variants_and_output_shapes(self):
        sample = b"3\n4 1 2\n"
        negatives = {v for _, v in negative_probes([sample])}
        self.assertEqual(negatives, {b"3\n", b"3\n4 1 2\n1 1 1\n"})
        probes = {v for _, v in perturbed_outputs(b"4 mar 12\n")}
        self.assertIn(b"5 mar 12\n", probes)
        self.assertIn(b"4 mar\n", probes)
        self.assertEqual(output_shapes(["08:30 AE-134", "09:05 1 2"]), {"9:9", "a-9"})
        self.assertIsNone(token_shape("-14"))

    def test_multi_answer_markers_and_numeric_tolerance(self):
        self.assertIsNotNone(MULTI_RE.search("Print any valid permutation."))
        self.assertIsNone(MULTI_RE.search("Print the maximum."))
        self.assertAlmostEqual(statement_eps("Absolute error of at most 1e-5."), 1e-5)
