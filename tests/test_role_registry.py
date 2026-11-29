"""Registration and uniform dispatch of contest and experimental roles."""
import copy
import os
import tempfile
import unittest
from unittest.mock import Mock, patch

from hb.config import Config
from hb.role_names import ALL_ROLES, CPU_ROLES, DEFAULT_ROLES
from hb.roles import Roles


class RoleRegistryTest(unittest.TestCase):
    def test_default_and_cpu_roles_are_dispatchable(self):
        with patch.dict(os.environ, {"HB_ROLES": ""}):
            self.assertEqual(tuple(Config().roles.split(",")), DEFAULT_ROLES)
        self.assertEqual(set(CPU_ROLES), {"corpus", "cov", "tle"})
        self.assertEqual(len(set(ALL_ROLES)), len(ALL_ROLES))
        self.assertTrue(set(DEFAULT_ROLES) | set(CPU_ROLES) <= set(ALL_ROLES))
        for name in ALL_ROLES:
            with self.subTest(name=name):
                self.assertTrue(callable(getattr(Roles, name)))
        self.assertNotIn("z3", ALL_ROLES)

    def test_analyst_dispatches_to_hunter(self):
        h = Mock()
        with tempfile.TemporaryDirectory() as tmp:
            h.prep.wdir = tmp
            roles = Roles(h)
            role = getattr(roles, "analyst")
            self.assertIs(role("4"), h.llm_hunt.return_value)
            h.llm_hunt.assert_called_once_with("4")

    def test_agent_preserves_conversation_between_steps(self):
        h = Mock()
        h.key.return_value = "1-1"
        h.alive = {"1"}
        h.judge.wrongs = {"1": Mock()}
        h.cfg.sol_tokens = 100
        h.llm.used.return_value = 0
        transcripts = []

        def reply(messages, tools, tag):
            transcripts.append(copy.deepcopy(messages))
            return {"tool_calls": [{"id": "request", "function": {"name": "unknown", "arguments": "{}"}}]}

        h.llm.chat_tools.side_effect = reply
        with tempfile.TemporaryDirectory() as tmp:
            h.prep.wdir = h.prep.build = tmp
            roles = Roles(h)
            with patch.object(roles, "_ctx", return_value="sum"), patch("hb.coverage.instrument"):
                self.assertFalse(roles.agent("1", steps=2))
        self.assertEqual([m["role"] for m in transcripts[0]], ["system", "user"])
        self.assertEqual(transcripts[1][-1], {"role": "tool", "tool_call_id": "request",
                                              "content": "unknown tool unknown"})
        self.assertEqual(h.log.event.call_args.kwargs["tools"], ["unknown", "unknown"])

    def test_coverage_seed_order_and_filter(self):
        h = Mock()
        h.cfg.seed = 2
        h.prep.sample_inputs.return_value = [b"2 2", b"  "]
        h.corpus = [b"5 7", b"a" * 20000]
        generated = [Mock(ok=True, out=b"8 0"), Mock(ok=True, out=b"2 2")]
        generated.extend(Mock(ok=False) for _ in range(14))
        with tempfile.TemporaryDirectory() as tmp:
            h.prep.wdir = tmp
            roles = Roles(h)
            with patch("hb.roles.run", side_effect=generated) as run:
                self.assertEqual(roles._coverage_seeds(), [b"2 2", b"5 7", b"8 0", b"2 2"])
        calls = [c.kwargs["args"] for c in run.call_args_list]
        self.assertEqual(calls, [(str(702000 + i), ("tiny", "small", "edge")[i % 3]) for i in range(16)])
