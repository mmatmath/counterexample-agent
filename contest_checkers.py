"""Validate the two tasks whose valid answers can differ from the reference."""


def file_manager_costs(data: bytes, output: bytes) -> tuple[int, ...] | None:
    fields = data.split()
    size = int(fields[0])
    names = fields[1 : size + 1]
    targets = [int(field) - 1 for field in fields[size + 2 :]]
    keys = output.split()
    cursor = 0
    offset = 0
    costs = []
    for target in targets:
        if offset == len(keys) or not keys[offset].isdigit():
            return None
        length_text = keys[offset].lstrip(b"0") or b"0"
        if len(length_text) > len(str(len(keys))):
            return None
        length = int(length_text)
        offset += 1
        end = offset + length
        if end > len(keys):
            return None
        while offset < end:
            key = keys[offset]
            offset += 1
            if key == b"up":
                cursor = (cursor - 1) % size
            elif key == b"down":
                cursor = (cursor + 1) % size
            elif key == b"Alt":
                start = offset
                while offset < end and len(keys[offset]) == 1 and keys[offset].islower() and keys[offset].isascii():
                    offset += 1
                if start == offset:
                    return None
                prefix = b"".join(keys[start:offset])
                for step in range(size):
                    candidate = (cursor + step) % size
                    if names[candidate].startswith(prefix):
                        cursor = candidate
                        break
            else:
                return None
        if cursor != target:
            return None
        costs.append(length)
    return tuple(costs) if offset == len(keys) else None


def tournament_valid(data: bytes, output: bytes) -> bool:
    size, *scores = map(int, data.split())
    fields = output.split()
    if len(fields) != size * size or any(value not in (b"0", b"1", b"2") for value in fields):
        return False
    table = [list(map(int, fields[start : start + size])) for start in range(0, len(fields), size)]
    return all(
        row[i] == 0
        and sum(row) == scores[i]
        and all(row[j] + table[j][i] == 2 for j in range(i))
        for i, row in enumerate(table)
    )


def reference_answer(problem: int, data: bytes, output: bytes):
    if problem == 3:
        return file_manager_costs(data, output)
    if problem == 7:
        return True if tournament_valid(data, output) else None
    return output.split() or None


def wrong_answer(problem: int, data: bytes, output: bytes, expected) -> bool:
    if problem == 3:
        costs = file_manager_costs(data, output)
        # A valid shorter path means the reference and candidate disagree about the optimum.
        return costs is None or (
            all(cost >= optimum for cost, optimum in zip(costs, expected)) and costs != expected
        )
    if problem == 7:
        return not tournament_valid(data, output)
    return output.split() != expected
