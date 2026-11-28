"""Frozen search plans and scripted model replies for the authored tasks."""


def plan(validator, generator, **fields):
    return {"mode": "tokens", "validator": validator, "generator": generator, **fields}


PLANS = {
    "grid": plan(
        r"""function valid(raw) {
          const [header, ...rows] = raw.trimEnd().split(/\r?\n/);
          const dims = integerWords(header);
          if (!dims || dims.length !== 2) return false;
          const [h,w] = dims.map(Number);
          return h >= 1 && h <= 8 && w >= 1 && w <= 8 && rows.length === h &&
            rows.every(row => row.length === w && /^[.#]+$/.test(row)) &&
            rows[0][0] === "." && rows[h-1][w-1] === ".";
        }""",
        r"""function generate(seed, family, size) {
          const w = rng(seed)(1,8);
          return "1 "+w+"\n"+".".repeat(w)+"\n";
        }"""),
    "interval": plan(
        """function valid(raw) {
          const words = integerWords(raw);
          if (!words) return false;
          const [n,...bounds] = words.map(Number);
          return n >= 1 && n <= 12 && bounds.length === n*2 &&
            bounds.every((x,i) => i % 2 ? x > bounds[i-1] && x <= 30 : x >= 0);
        }""",
        r"""function generate(seed, family, size) {
          const shift = rng(seed)(0,8);
          return "2\n"+shift+" "+(shift+1)+"\n"+(shift+2)+" "+(shift+3)+"\n";
        }""",
        mode="custom",
        checker=r"""function check(raw,out,expected) {
          const words = integerWords(out);
          if (!words) return false;
          const [k,...ids] = words.map(Number);
          const [n,...bounds] = integerWords(raw).map(Number);
          if (k !== ids.length || new Set(ids).size !== k ||
              ids.some(i => i < 1 || i > n) || k !== Number(expected.trim().split(/\s+/)[0])) return false;
          const sorted = ids.map(i => [bounds[2*i-2], bounds[2*i-1]]).sort((a,b) => a[0]-b[0]);
          return sorted.every(([l,r],i) => !i || l >= sorted[i-1][1]);
        }""",
        probes=[{"sample": 0, "output": "2 1 3", "accept": True},
                {"sample": 0, "output": "2 3 2", "accept": True},
                {"sample": 0, "output": "2 1 2", "accept": False},
                {"sample": 0, "output": "1 2", "accept": False}]),
    "paths": plan(
        """function valid(raw) {
          const words = integerWords(raw);
          if (!words) return false;
          const [n,m,...edges] = words.map(Number);
          return n >= 2 && n <= 8 && m >= 0 && m <= 20 && edges.length === 3*m &&
            edges.every((x,i) => i%3===2 ? x>=1 && x<=99 :
              x>=1 && x<=n && (i%3===0 || x!==edges[i-1]));
        }""",
        r"""function generate(seed,family,size) {
          const pick = rng(seed);
          return "3 2\n1 2 "+pick(1,9)+"\n2 3 "+pick(1,9)+"\n";
        }""", input_tokens="integers"),
    "ranges": plan(
        """function valid(raw) {
          const words = integerWords(raw);
          if (!words) return false;
          const [n,q,...values] = words.map(Number);
          if (!(n>=1 && n<=12 && q>=1 && q<=12 && values.length===n+2*q)) return false;
          return values.slice(0,n).every(x => Math.abs(x)<=3000000000) &&
            values.slice(n).every((x,i) => x>=1 && x<=n && (!(i%2) || x>=values[n+i-1]));
        }""",
        r"""function generate(seed,family,size) {
          return "1 1\n"+rng(seed)(-4,4)+"\n1 1\n";
        }""", input_tokens="integers"),
}

FIRST = {
    "grid": ["1 2\n..", "2 2\n.#\n##"],
    "interval": ["1\n0 1", "2\n0 1"],
    "paths": ["2 0", "2 1\n1 3 3"],
    "ranges": ["1 1\n18\n1 1", "1 1\n18\n1 2"],
}

REVISED = {
    "grid": ["2 2\n.#\n#."],
    "interval": ["2\n0 3\n3 5", "4\n0 1\n2 10\n3 4\n4 5"],
    "paths": ["3 3\n1 3 50\n1 2 1\n2 3 1", "2 2\n1 2 1\n1 2 9"],
    "ranges": ["2 1\n2000000000 2000000000\n1 2", "2 1\n0 21\n2 2"],
}
