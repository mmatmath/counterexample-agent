"""Prompts. Qwen3-Coder-Next has no thinking mode, so every prompt asks for explicit
step-by-step analysis BEFORE the final code/JSON block."""

SYSTEM = (
    "You are a world-class competitive programmer and problem setter (Codeforces red, ICPC judge). "
    "You write correct, simple, fast code. You always follow the requested output format exactly. "
    "Keep any reasoning short (a few lines) and always finish with the complete code block."
)

SPEC = """Read the problem statement below and extract machine-readable facts.

=== STATEMENT ===
{statement}
=== END ===

Return ONLY a JSON object in a ```json block with keys:
- "time_limit_sec": number or null (as stated; null if not stated)
- "memory_limit_mb": number or null
- "multiple_answers": true if several different outputs can be correct for one input (any valid answer accepted / special checker / floating output is NOT enough), else false
- "input_format": short precise description of the input format
- "constraints": list of all constraints on input values (strings), including hidden ones from the legend (e.g. "graph is connected", "all a_i distinct", "sum of n over tests <= 2e5")
- "samples": list of {{"input": "...", "output": "..."}} exactly as in the statement (keep newlines)"""

VALIDATOR = """Write a STRICT input validator for this competitive programming problem.

=== STATEMENT ===
{statement}
=== END ===
Extracted constraints (may be incomplete, the statement is the source of truth):
{constraints}
Guarantees and structural conditions found in the statement. EVERY one of them must be checked: an input that
violates any of them is INVALID even if its format is right (use an efficient check, e.g. sorting or a sweep,
if a naive one would be too slow):
{guarantees}

Requirements:
- Python 3, reads the whole input from stdin.
- Exit code 0 if the input satisfies the format and ALL constraints, otherwise print the reason to stderr and exit with code 1.
- Check: token counts, integer ranges, string alphabets/lengths, structural guarantees (tree is a tree, graph connected/no multi-edges if stated, permutation is a permutation, sums over test cases, distinctness, sortedness, etc.).
- Be strict about extra/missing tokens, but tolerant to whitespace differences (spaces vs newlines, trailing newline).
- Must run in < 2 seconds on the maximal input. Use sys.stdin.buffer.read().split().
- Tested checks are importable: `import genlib as G` -> G.is_connected(n, edges), G.is_tree(n, edges), G.is_simple(edges, directed=False), G.is_permutation(a), G.all_distinct(a), G.is_dag(n, edges), G.boxes_disjoint(boxes) (axis-parallel boxes/rectangles as (x1,y1,[z1,]x2,y2,[z2]) do not overlap). Use them for structural guarantees instead of writing your own.
{feedback}
At most 10 short lines of explanation (no restating of the statement), then the code in one ```python block."""

GENERATOR = """Write a random test generator for this competitive programming problem.

=== STATEMENT ===
{statement}
=== END ===
Constraints:
{constraints}

Interface (mandatory): `python3 gen.py SEED MODE` prints ONE valid test to stdout.
SEED is an integer (use random.seed(SEED)). MODE is one of:
- tiny   : the smallest sizes (n = 1..4), tiny values (e.g. 0..3 or 1..3) — maximises equal values and degenerate cases
- small  : n up to 8-10, values up to ~10 (or the full range with probability 1/4)
- edge   : pick randomly among special structures: minimum n, all equal, sorted, reverse sorted, alternating, max values, min values, negative extremes, chain/path, star, complete graph, single character strings, palindromes ... (whatever is meaningful for THIS problem)
- max    : maximal allowed sizes and values (the worst case for slow solutions). Randomly choose among several shapes (random, sorted, all equal, path/bamboo tree, star, dense graph ...). Must be produced in < 3 seconds: build the output with list joins / sys.stdout.write once.
  Known worst-case structures to choose from (use those meaningful for THIS problem): all equal values; sorted / reverse sorted; organ-pipe and sawtooth; many duplicates of few values; values at the bounds (0, 1, max, max-1, -max) and sums that overflow 32 bits; path/bamboo graphs and trees (deep recursion), star (huge degree), complete or dense graphs, long cycles, many components of size 1; a single long string of one letter, 'abab...' periodic strings, Fibonacci / Thue-Morse strings (break polynomial hashing mod 2^64); keys that are multiples of a large prime such as 107897 or 126271 (collide in std::unordered_map / unordered_set); inputs that make the answer extreme (maximal / zero / impossible); the maximal number of test cases with the maximal total size.
If the input has several test cases (t), respect the limit on t and on the sum of sizes; in tiny/small modes use several test cases.
A tested helper library is importable in the generator: `import genlib as G` (all functions take rng = random.Random(SEED), vertices are 1-indexed): G.array(n, lo, hi, rng, kind) with kind in random/sorted/reverse/equal/few/alternating/boundary/organ/sawtooth/distinct; G.distinct_ints(n, lo, hi, rng); G.weights(k, lo, hi, rng, kind="random"); G.permutation(n, rng, kind=random/identity/reverse/cycle); G.split_sum(total, parts, rng, min_part=1); G.tree_edges(n, rng, shape) with shape random/path/star/caterpillar/binary/broom/deep; G.connected_graph(n, m, rng) (simple, connected); G.random_graph(n, m, rng); G.dag_edges(n, m, rng); G.string(n, rng, alphabet, kind) with kind random/same/periodic/palindrome/fibonacci/thue_morse/sorted; G.strings_common_prefix(k, length, rng, alphabet); G.grid(h, w, rng, chars, density); G.special(lo, hi) (boundary and overflow values inside [lo, hi]); G.lines(*rows) and G.edges_text(edges) for formatting. Prefer it for standard structures: shorter code, fewer validity bugs.
EVERY test MUST satisfy ALL constraints (including structural guarantees). Never print anything except the test.
{feedback}
At most 10 short lines on how each mode stays valid, then the code in one ```python block."""

CHECKER = """This problem accepts multiple correct outputs. Write a checker.

=== STATEMENT ===
{statement}
=== END ===

Interface: `python3 checker.py INPUT_FILE CONTESTANT_OUTPUT_FILE JURY_OUTPUT_FILE`
Exit 0 if the contestant output is a correct answer for the input, exit 1 otherwise (print reason to stderr).
Use the jury output only as the reference for the optimal value (if the problem is an optimisation), never require identical output.
Validate the contestant output fully: format, ranges, that the construction really satisfies the statement, and its value vs the jury value.
If the problem asks for an OPTIMAL answer (minimum / maximum / smallest number of ...), you MUST compute the value of the
contestant's answer from the construction itself (count, sum, length ...) and REJECT it if it is worse than the jury's
value: a correct-looking but non-optimal answer is WRONG.
{feedback}
At most 10 short lines on what you check, then the code in one ```python block."""

ANALYST = """You are hacking a WRONG solution of a competitive programming problem, like in the Codeforces hacking phase.
A correct (author) solution is given for reference. The wrong solution fails on some valid input:
wrong answer, runtime error, or time limit exceeded (time limit {tl} s).

=== STATEMENT ===
{statement}
=== END ===

=== AUTHOR (CORRECT) SOLUTION ===
{correct}
=== END ===

=== WRONG SOLUTION ===
{wrong}
=== END ===
{diff}{feedback}
Think step by step:
1. In 2-3 sentences: what is the intended algorithm and its complexity.
2. Compare the wrong solution with it line by line. List concrete suspicious places: off-by-one, wrong bounds, int overflow (values up to the max constraints!), uninitialized/stale data between test cases, wrong special case (n=1, all equal, zero, negative), wrong greedy, missing modulo, precision, wrong loop order, complexity worse than allowed (estimate operations at max constraints), deep recursion, array too small.
3. For the most likely bugs, construct a concrete counterexample and trace BOTH solutions on it to show different outputs (or estimate running time for TLE).

Finally output a ```json block: a list (most likely first, at most 4) of objects:
{{"kind": "WA|RE|TLE", "bug": "<one sentence>", "test": "<a concrete small valid input, exactly as it would appear in the input file, or empty string if the bug needs a big input>", "generator_idea": "<how to generate inputs that trigger the bug, incl. sizes>"}}"""

TARGETED = """Write a generator of inputs that trigger a specific bug in a wrong solution.

=== STATEMENT ===
{statement}
=== END ===
Constraints:
{constraints}

=== WRONG SOLUTION ===
{wrong}
=== END ===

Suspected bug ({kind}): {bug}
Idea: {idea}
{feedback}
Interface (mandatory): `python3 tgen.py SEED` prints ONE valid test to stdout; use random.seed(SEED) and vary the test with the seed
(randomise everything that does not matter for the bug). ALL constraints must hold. For TLE use maximal sizes and build output with one write.
Briefly explain, then give the code in one ```python block."""

FEEDBACK_MISS = """
Previous attempt did NOT break the wrong solution. Facts from actually running the code:
{facts}
Reconsider: the bug may be elsewhere, or the trigger needs a different structure.
"""


CHECKER_VALUE = """This problem accepts multiple correct outputs, and a full checker of the construction could not be written.
Write a VALUE checker: it compares ONLY the parts of the answer that are uniquely determined by the input (for example
YES/NO / possible-impossible, the optimal value, the minimum or maximum count) and IGNORES the parts where several
answers are allowed (which elements, their order, the construction itself).

=== STATEMENT ===
{statement}
=== END ===

Interface: `python3 checker.py INPUT_FILE CONTESTANT_OUTPUT_FILE JURY_OUTPUT_FILE`
Exit 0 if the uniquely determined parts of the contestant output equal the jury output, exit 1 otherwise (reason to
stderr). Reject an empty or malformed contestant output. Read both outputs token by token.
{feedback}
Keep the explanation short, then the code in one ```python block."""


GUARANTEE_VIOLATIONS = """Below are a problem statement and the guarantees it states about the input.
For EACH guarantee write one SMALL input (a few lines) that follows the input FORMAT exactly (the right number of lines
and tokens, every value inside its stated range) but VIOLATES exactly that guarantee. Skip a guarantee that cannot be
violated without breaking the format.

=== STATEMENT ===
{statement}
=== END ===
Guarantees:
{guarantees}

For each input: a line `### violates: <the guarantee>` followed by the input in a ``` block. No other text."""

RNG_REVIEW = """Review the randomized part of this olympiad algorithm. Explain what the random choice changes:
the probability of sampling a rare eligible element, a bounded number of attempts, or the amount of ordinary
algorithmic work under a random traversal order. Check whether the mathematical answer is invariant. A PRNG
call or a fixed seed alone is not evidence of an error. Use the actual seeds and code as written.
Follow the statement and propose up to four complete valid input files. For a scalable mathematical family
you may supply one Python function generate(seed, scale) -> str. That seed controls only the construction of
input data; the harness runs the original solutions in fresh processes with their own seeds. Compare timings
at legal sizes, preserving all guarantees. If previous trials disagree, propose a different input on which
the mathematical discrepancy is more reproducible. If you see no justified hypothesis, return an empty list.
Return JSON with keys hypothesis (brief explanation), inputs (list of strings or lists of literal fragments)
and optionally generator (source of the function)."""
