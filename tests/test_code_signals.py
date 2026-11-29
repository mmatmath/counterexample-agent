"""Static signals for the randomized and recursion roles."""
import unittest

from hb.code_signals import randomness, recursion


class RandomnessTest(unittest.TestCase):
    def check(self, src, lang, found, seeding):
        sig = randomness(src, lang)
        self.assertEqual((sig.found, sig.seeding), (found, seeding))

    def test_python(self):
        self.check("import random\nx = random.randint(1, 5)\n", "py", True, "time")
        self.check("from random import shuffle, randint as ri\na = [1]\nshuffle(a)\n", "py", True, "time")
        self.check("import random\nrandom.seed(42)\nx = random.random()\n", "py", True, "fixed")

    def test_python_import_without_use_is_not_a_signal(self):
        self.check("import random\nprint(1)\n", "py", False, "none")
        self.check("from random import shuffle\nprint(1)\n", "py", False, "none")

    def test_cpp(self):
        self.check("int main(){ int x = rand() % 5; }", "cpp", True, "default")
        self.check("int main(){ srand(time(0)); int x = rand(); }", "cpp", True, "time")
        self.check("mt19937 rng(chrono::steady_clock::now().time_since_epoch().count());", "cpp", True, "time")
        self.check("mt19937 rng(777);", "cpp", True, "fixed")
        self.check("// rand() would be nice here\nint main(){}", "cpp", False, "none")


class RecursionTest(unittest.TestCase):
    def test_python_branching_and_deep(self):
        sig = recursion("import sys\nsys.setrecursionlimit(10**6)\n"
                        "def fib(n):\n    return 1 if n < 2 else fib(n - 1) + fib(n - 2)\n"
                        "def walk(v):\n    for u in g[v]:\n        walk(u)\n", "py")
        kinds = {f.name: f.kind for f in sig.functions}
        self.assertEqual(kinds, {"fib": "branching", "walk": "deep"})
        self.assertEqual(sig.recursion_limit, 10 ** 6)

    def test_recursion_limit_expressions(self):
        for expr, value in (("10**6", 10 ** 6), ("2 * 10 ** 5 + 7", 200007), ("1 << 20", 1 << 20), ("n", None)):
            src = f"import sys\nsys.setrecursionlimit({expr})\ndef f(x):\n    return f(x - 1)\n"
            self.assertEqual(recursion(src, "py").recursion_limit, value)

    def test_python_memoized_is_not_branching(self):
        sig = recursion("from functools import lru_cache\n@lru_cache(None)\n"
                        "def f(n):\n    return 1 if n < 2 else f(n - 1) + f(n - 2)\n", "py")
        self.assertEqual([f.kind for f in sig.functions], ["deep"])

    def test_cpp(self):
        sig = recursion("int dfs(int v, int p) {\n  int s = 1;\n  for (int u : g[v]) if (u != p) s += dfs(u, v);\n"
                        "  return s;\n}\nint main() { if (n) dfs(0, -1); }\n", "cpp")
        self.assertEqual([(f.name, f.line, f.kind) for f in sig.functions], [("dfs", 1, "deep")])

    def test_no_recursion(self):
        self.assertFalse(recursion("def f(x):\n    return x + 1\n", "py").found)
        self.assertFalse(recursion("int main() { for (;;) {} }", "cpp").found)


if __name__ == "__main__":
    unittest.main()
