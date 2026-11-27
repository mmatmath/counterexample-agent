"""Boundary and random values for integer and string fields."""

import re


def resolve(value, names):
    if type(value) is int:
        return value
    if isinstance(value, str) and value in names:
        return names[value]
    raise ValueError("Expected an integer or a previously declared field")


def bounds(field, names):
    key = "int" if "int" in field else "str"
    low, high = (resolve(value, names) for value in field[key])
    if low > high:
        raise ValueError("Inconsistent bounds")
    return low, high


def generate(field, names, rng, mode, size_field=False):
    low, high = bounds(field, names)
    if size_field or "str" in field:
        high = min(high, low + 16)
    if mode == "min":
        value = low
    elif mode == "max":
        value = high
    elif mode == "near":
        value = rng.choice((low, min(low + 1, high), max(low, high - 1), high))
    else:
        value = rng.randint(low, high)
    if "int" in field:
        return str(value)
    if not 1 <= value <= 1024:
        raise ValueError("String length exceeds the local generator limit")
    return "".join(rng.choices(field["alphabet"], k=value))


def read(field, token, names):
    low, high = bounds(field, names)
    if "int" in field:
        if not re.fullmatch(r"[+-]?[0-9]{1,100}", token):
            raise ValueError("Expected an integer")
        value = int(token)
        if not low <= value <= high:
            raise ValueError("Integer out of bounds")
        if "name" in field:
            names[field["name"]] = value
        return value
    if not (low <= len(token) <= high and set(token) <= set(field["alphabet"])):
        raise ValueError("String outside its declared range or alphabet")
    return token
