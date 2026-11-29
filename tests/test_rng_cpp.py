"""No inspected C++ is compiled or executed."""
import unittest

from hb.rng_cpp import scan_cpp


def sites(source):
    return [(e["line"], e["kind"], e["function"], e["seed"]) for e in scan_cpp(source)]


class CppRngTest(unittest.TestCase):
    def test_default_seed_draw_and_reseed(self):
        source = ("#include <random>\n"
                  "std::mt19937 engine;\n"
                  "int main() {\n"
                  "  engine();\n"
                  "  engine.seed(0x1234u);\n"
                  "  std::shuffle(a.begin(), a.end(), engine);\n"
                  "  engine.seed(maybe_seed);\n"
                  "  engine();\n}")
        self.assertEqual(sites(source), [(2, "constructor", "mt19937", "fixed"),
                                        (4, "draw", "engine", "fixed"), (5, "seed", "engine.seed", "fixed"),
                                        (6, "draw", "shuffle", "fixed"), (7, "seed", "engine.seed", "unknown"),
                                        (8, "draw", "engine", "unknown")])
        self.assertEqual(scan_cpp(source)[1]["snippet"], "  engine();")

    def test_entropy_and_aliases(self):
        source = ("std::random_device rd;\n"
                  "std::mt19937_64 g(rd());\n"
                  "auto alias = g;\n"
                  "int main(){ return alias(); }")
        self.assertEqual(sites(source), [(1, "constructor", "random_device", "environment"),
                                        (2, "constructor", "mt19937_64", "environment"),
                                        (2, "draw", "rd", "environment"), (4, "draw", "alias", "environment")])
        self.assertEqual([x[1:] for x in sites("auto eng = std::mt19937{42}; auto x = eng();")],
                         [("constructor", "mt19937", "fixed"), ("draw", "eng", "fixed")])
        self.assertEqual([x[1:] for x in sites("auto s = std::random_device{}(); std::mt19937 e{s};")],
                         [("constructor", "random_device", "environment"), ("draw", "random_device", "environment"),
                          ("constructor", "mt19937", "environment")])

    def test_calls_comments_literals_and_declarations(self):
        source = ('#include <random>\n#define unused(x) rand()\n'
                  '/* std::mt19937 fake(32); fake(); */\n'
                  'const auto str = R"tag(text\nstd::shuffle(a,b,c); rand())tag";\n'
                  'const char* s = "rand() and \\"srand(9)\\""; // rand()\n'
                  'extern "C" int rand(void);\nvoid srand(unsigned int);\n'
                  'std::mt19937 make_rng();\nstd::mt19937 other(unsigned int);\n'
                  'void process(std::mt19937 generator);\n'
                  'namespace other { int rand(); }\n'
                  'struct S { int rnd(); }; int rnd(){return 17;}\n'
                  'int main(){ S s; s.rnd(); other::rand(); return rnd(); }')
        self.assertEqual(scan_cpp(source), [])

    def test_c_seed_at_wrapper_call_and_transitive_wrappers(self):
        source = ("int outer(){return rnd();}\n"
                  "int rnd(){return std::rand()%11;}\n"
                  "int main(){\n"
                  "  ::srand(time(nullptr));\n"
                  "  outer();\n"
                  "  std::srand(42);\n"
                  "  rnd();\n}")
        self.assertIn((5, "wrapper", "outer", "environment"), sites(source))
        self.assertIn((7, "wrapper", "rnd", "fixed"), sites(source))
        self.assertIn((4, "seed", "srand", "environment"), sites(source))

    def test_named_constant_unknown_and_time_seed(self):
        source = ("constexpr unsigned BASE = 40;\n"
                  "std::mt19937 fixed(BASE + 2);\n"
                  "unsigned read_seed();\n"
                  "auto seed = read_seed();\n"
                  "std::mt19937 unknown(seed);\n"
                  "auto tick = std::chrono::steady_clock::now().time_since_epoch().count();\n"
                  "std::mt19937 timed(tick);\n")
        self.assertEqual(sites(source), [(2, "constructor", "mt19937", "fixed"),
                                        (5, "constructor", "mt19937", "unknown"),
                                        (7, "constructor", "mt19937", "environment")])

    def test_wrappers_and_engine_parameter(self):
        source = ("std::mt19937 e{9};\n"
                  "int rnd(){return e();}\n"
                  "int sample(std::mt19937& other){return other();}\n"
                  "int main(){\n"
                  "  auto local = [&] { return e(); };\n"
                  "  e.seed(time(0));\n"
                  "  local(); rnd();\n}")
        self.assertIn((3, "draw", "other", "unknown"), sites(source))
        self.assertIn((7, "wrapper", "local", "environment"), sites(source))
        self.assertIn((7, "wrapper", "rnd", "environment"), sites(source))

    def test_macro_is_a_site_only_if_used(self):
        source = "#define next_draw() std::rand()\n#define UNUSED 33\nint f(){srand(UNUSED); return next_draw();}"
        self.assertEqual(sites(source), [(3, "seed", "srand", "fixed"), (3, "wrapper", "next_draw", "fixed")])

    def test_external_variables_aliases_and_unevaluated_calls(self):
        source = ("extern std::mt19937 global;\n"
                  "typedef std::mt19937 Engine; using Other = std::mt19937_64;\n"
                  "Engine prototype(); Other create(unsigned int);\n"
                  "using T = decltype(rand()); static_assert(sizeof(rand()) > 0);\n"
                  "Engine actual(123);\n"
                  "int use(){ return actual() ^ global(); }")
        self.assertEqual(sites(source), [(5, "constructor", "mt19937", "fixed"),
                                        (6, "draw", "actual", "fixed"), (6, "draw", "global", "unknown")])

    def test_constructors_and_expressions_in_declarations(self):
        source = ("std::mt19937 create(std::seed_seq& seed);\n"
                  "int a(rand());\n"
                  "std::mt19937 e(5); int x(e());\n"
                  "void f(){if (ready) go(); else rand();}")
        self.assertEqual(sites(source), [(2, "draw", "rand", "fixed"), (3, "constructor", "mt19937", "fixed"),
                                        (3, "draw", "e", "fixed"), (4, "draw", "rand", "fixed")])

    def test_disabled_preprocessor_branch(self):
        source = ("#if 0\nint x=rand();\n#if OTHER\nint y=rand();\n#endif\n"
                  "#else\nint sample(){return rand();}\n#endif")
        self.assertEqual(sites(source), [(7, "draw", "rand", "fixed")])
