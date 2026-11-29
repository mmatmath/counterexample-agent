"""Small schemas construct candidate inputs independently of the primary input validator."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from hb.config import Config
from hb.prepare import Prep
from hb.schema import check, enumerate_inputs


def integer(name, low, high):
    return {"name": name, "type": "int", "min": low, "max": high}


class EnumerationTests(unittest.TestCase):
    def test_exhaustive_small_array_and_input_format(self):
        layout = {"blocks": [{"fields": [integer("n", 1, 2)]},
                             {"repeat": "n", "fields": [integer("a", 0, 1)]}]}
        expected = {b"1\n0\n", b"1\n1\n", b"2\n0 0\n", b"2\n0 1\n", b"2\n1 0\n", b"2\n1 1\n"}
        found = list(enumerate_inputs(layout))
        self.assertEqual(set(found), expected)
        self.assertEqual(found, list(enumerate_inputs(layout)))
        self.assertEqual(len(found), len(set(found)))
        self.assertTrue(all(check(layout, item.decode()) is None for item in found))

    def test_nested_repeats_strings_and_sum_constraints(self):
        layout = {"blocks": [
            {"fields": [integer("t", 2, 2)]},
            {"repeat": "t", "fields": [integer("n", 1, 2)],
             "blocks": [{"fields": [{"name": "s", "type": "str", "min_len": "n", "max_len": "n", "alphabet": "ab"}]},
                        {"repeat": "s_len-1", "fields": [integer("z", 4, 4)]}]}],
            "sums": [{"field": "n", "max": 3}]}
        inputs = list(enumerate_inputs(layout))
        self.assertIn(b"2\n2\nab\n4\n1\nb\n", inputs)
        self.assertNotIn(b"2\n2\naa\n4\n2\naa\n4\n", inputs)
        self.assertTrue(all(check(layout, value.decode()) is None for value in inputs))

    def test_size_work_and_candidate_limits(self):
        matrix = {"blocks": [{"repeat": 4, "fields": [integer("x", 0, 10), integer("y", 0, 10)]}]}
        self.assertEqual(len(list(enumerate_inputs(matrix, max_inputs=2))), 2)
        self.assertFalse(list(enumerate_inputs(matrix, max_steps=4)))
        self.assertFalse(list(enumerate_inputs(matrix, max_bytes=2, max_steps=500)))
        self.assertFalse(list(enumerate_inputs({"blocks": [{"fields": [{"type": "real"}]}]})))
        self.assertFalse(list(enumerate_inputs({"blocks": [{"fields": [{"type": "int", "min": -1}]}]})))
        self.assertFalse(list(enumerate_inputs({"blocks": [{"repeat": 500000, "fields": [integer("x", 0, 1)]}]})))
        self.assertFalse(list(enumerate_inputs({"blocks": [{"fields": [integer("x", 0, 1)] * 200}]})))

    def test_optional_generation_never_blocks_regular_inputs(self):
        with tempfile.TemporaryDirectory() as folder:
            prep = Prep(Config(), None, Mock(), SimpleNamespace(id="1", dir=folder), "", folder)
            with patch.dict(os.environ, {"HB_SCHEMA": "0"}), patch.object(prep, "get_schema") as extract:
                self.assertEqual(list(prep.tiny_inputs()), [])
                extract.assert_not_called()
            with patch.dict(os.environ, {"HB_SCHEMA": "1"}):
                with patch.object(prep, "get_schema", side_effect=ConnectionError("model unavailable")):
                    self.assertEqual(list(prep.tiny_inputs()), [])
                (Path(folder) / "schema.json").write_text(json.dumps({"blocks": [{"fields": [integer("x", 7, 8)]}]}))
                self.assertEqual(list(prep.tiny_inputs()), [b"7\n", b"8\n"])


if __name__ == "__main__":
    unittest.main()
