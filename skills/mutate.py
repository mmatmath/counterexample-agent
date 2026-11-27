"""Mutate samples only through a caller-supplied input validator."""


def generate(samples, rng):
    for sample in samples:
        lines = [line.split() for line in sample.splitlines()]
        for row, tokens in enumerate(lines[:6]):
            for col, token in enumerate(tokens[:8]):
                if not token.lstrip(b"+-").isdigit() or len(token) > 18:
                    continue
                value = int(token)
                for replacement in (value - 1, value + 1, 0, 1):
                    updated = lines.copy()
                    updated[row] = tokens.copy()
                    updated[row][col] = str(replacement).encode("ascii")
                    yield b"\n".join(b" ".join(line) for line in updated) + b"\n"
        if len(lines) > 2:
            tail = lines[1:]
            for _ in range(min(len(tail), 8)):
                rng.shuffle(tail)
                yield b"\n".join(b" ".join(line) for line in lines[:1] + tail) + b"\n"
