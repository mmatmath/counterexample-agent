"""AST-only recognition of standard random APIs, seed origin and proven wrapper calls."""
import tempfile
import textwrap
import unittest
from pathlib import Path

from hb.rng_python import scan_python


def scan(program):
    return scan_python(textwrap.dedent(program).lstrip("\n"))


class RandomScanTests(unittest.TestCase):
    def test_module_aliases_and_seed_origins(self):
        rows = scan("""
            import random as rnd
            from random import choice as take
            import time as tm
            take("ab")
            rnd.seed(-13)
            rnd.shuffle([1, 2])
            stamp = int(tm.time())
            rnd.seed(stamp)
            rnd.randint(0, 3)
            rnd.seed(user_input)
            take("ab")
        """)
        self.assertEqual([(r["line"], r["kind"], r["seed"]) for r in rows], [
            (4, "draw", "environment"), (5, "seed", "fixed"), (6, "draw", "fixed"),
            (8, "seed", "environment"), (9, "draw", "environment"),
            (10, "seed", "unknown"), (11, "draw", "unknown")])
        self.assertEqual(rows[2]["snippet"], "rnd.shuffle([1, 2])")

    def test_instances_are_independent_and_reseeding_follows_aliases(self):
        rows = scan("""
            from random import Random as R, SystemRandom
            from os import urandom as noise
            first = R(x=42)
            second = R()
            choose = first.choice
            first_alias = first
            first_alias.seed(noise(8))
            choose([1, 2])
            second.seed(5)
            second.uniform(1, 2)
            SystemRandom(1).choice([1, 2])
        """)
        self.assertEqual([r["seed"] for r in rows], [
            "fixed", "environment", "environment", "environment", "fixed", "fixed", "environment", "environment"])
        self.assertEqual(sum(r["kind"] == "constructor" for r in rows), 3)

    def test_wrappers_and_argument_shadowing(self):
        rows = scan("""
            import random as rnd
            def pick(engine, seq):
                return engine.choice(seq)
            def twice(seq):
                return pick(rnd, seq)
            rnd.seed(17)
            twice([1, 8])
            pick(non_rng, [])
        """)
        self.assertEqual([(r["line"], r["kind"], r["seed"]) for r in rows],
                         [(3, "draw", "fixed"), (5, "wrapper", "fixed"),
                          (6, "seed", "fixed"), (7, "wrapper", "fixed")])

    def test_uncertain_control_flow_is_unknown_and_ordinary_attributes_are_ignored(self):
        rows = scan('''
            import random
            if flag:
                random.seed(3)
            random.random()
            description = "random.choice(values)"
            # random.shuffle(values)
            def shadow(random):
                return random.randrange(4)
            def local():
                random.random()
                random = helper()
            [random.choice(x) for random in objects]
            with stream as random:
                random.shuffle(x)
            unrelated.random()
        ''')
        self.assertEqual([(r["line"], r["seed"]) for r in rows], [(3, "fixed"), (4, "unknown")])
        self.assertEqual(scan_python("def broken("), [])

    def test_constructor_wrapper_returns_separate_instances(self):
        rows = scan("""
            from random import Random
            def make(seed): return Random(seed)
            left = make(10)
            right = make(10)
            left.seed(user_input)
            right.random()
            if False:
                right.choice([3])
        """)
        self.assertEqual([(r["line"], r["seed"]) for r in rows],
                         [(2, "fixed"), (3, "fixed"), (4, "fixed"), (5, "unknown"), (6, "fixed")])

    def test_scan_never_executes_source(self):
        with tempfile.TemporaryDirectory() as folder:
            marker = Path(folder) / "marker"
            source = f"from pathlib import Path\nPath({str(marker)!r}).touch()\nimport random\nrandom.random()"
            self.assertFalse(marker.exists())
            self.assertEqual(scan_python(source), [
                {"line": 4, "snippet": "random.random()", "kind": "draw", "seed": "environment"}])
            self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
