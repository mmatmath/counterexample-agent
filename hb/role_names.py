"""Role names accepted by the command line and configuration."""

DEFAULT_ROLES = ("math_review",)
CPU_ROLES = ("corpus", "cov", "tle")
MATH_ROLES = frozenset((*DEFAULT_ROLES, "rng"))
ALL_ROLES = (*DEFAULT_ROLES, "rng", *CPU_ROLES, "static", "smut", "agent", "worst", "probe", "lens", "diverge", "analyst")


def math_profile(roles):
    selected = {name.strip() for name in roles.split(",") if name.strip()}
    return bool(selected) and selected <= MATH_ROLES
