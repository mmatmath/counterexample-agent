"""Role names accepted by the command line and configuration."""

DEFAULT_ROLES = ("math_review",)
CPU_ROLES = ("corpus", "cov", "tle")
ALL_ROLES = (*DEFAULT_ROLES, *CPU_ROLES, "static", "smut", "agent", "worst", "probe", "lens", "diverge", "analyst",
             "randomized", "recursion")
