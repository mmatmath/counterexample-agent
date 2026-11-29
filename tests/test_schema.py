"""Unit tests of the deterministic schema checker (no model)."""
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hb.schema import check, well_formed

multi = {"blocks": [{"fields": [{"name": "t", "type": "int", "min": 1, "max": 10000}]},
                    {"repeat": "t", "fields": [{"name": "n", "type": "int", "min": 1, "max": 200000}],
                     "blocks": [{"repeat": "n", "fields": [{"type": "int", "min": 1, "max": 1000000000}]}]}],
         "sums": [{"field": "n", "max": 5}]}
graph = {"blocks": [{"fields": [{"name": "n", "type": "int", "min": 2, "max": 100}, {"name": "m", "type": "int", "min": 1, "max": 1000}]},
                    {"repeat": "m", "fields": [{"type": "int", "min": 1, "max": "n"}, {"type": "int", "min": 1, "max": "n"}]}]}
pairs = {"blocks": [{"fields": [{"name": "n", "type": "int", "min": 1, "max": 2000}]},
                    {"repeat": "n", "fields": [{"type": "int", "min": 1, "max": 2000}, {"type": "int", "min": 1, "max": 10**9}]}]}
strs = {"blocks": [{"fields": [{"name": "n", "type": "int", "min": 1, "max": 10}]},
                   {"repeat": "n", "fields": [{"type": "str", "min_len": 1, "max_len": 5, "alphabet": "a-z"}]}]}
cases = [
    (multi, "2\n3\n1 2 3\n2\n5 6\n", None),
    (multi, "2\n3\n1 2 3\n3\n5 6\n", "ended too early"),           # count mismatch
    (multi, "2\n3\n1 2 3\n2\n5 6 7\n", "extra tokens"),
    (multi, "2\n3\n1 0 3\n2\n5 6\n", "outside"),                   # value 0 < 1
    (multi, "1\n6\n1 1 1 1 1 1\n", "sum of n"),                     # sum constraint
    (graph, "3 2\n1 2\n2 3\n", None),
    (graph, "3 2\n1 2\n2 4\n", "outside [1, 3]"),                   # bound refers to n
    (pairs, "2\n1 210886233\n0 70189682\n", "outside [1, 2000]"),   # the bench200 #63 failure: t_i = 0
    (strs, "2\nab\ncde\n", None),
    (strs, "2\nab\ncDe\n", "characters outside"),
    (strs, "2\nab\nabcdef\n", "length"),
]
class SchemaTests(unittest.TestCase):
    def test_token_layout_and_constraints(self):
        for schema, data, expected_error in cases:
            with self.subTest(data=data):
                error = check(schema, data)
                if expected_error is None:
                    self.assertIsNone(error)
                else:
                    self.assertIn(expected_error, error or "")

    def test_schema_structure(self):
        self.assertTrue(well_formed(multi))
        self.assertFalse(well_formed({"blocks": []}))
        self.assertFalse(well_formed({"x": 1}))


if __name__ == "__main__":
    unittest.main()
