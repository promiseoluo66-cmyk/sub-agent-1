import unittest
from types import SimpleNamespace

from task_budgets import (
    BudgetExceeded,
    prepare_llm_call,
    settle_llm_call,
)


class TaskBudgetTests(unittest.TestCase):
    def state(self, **overrides):
        value = {
            "max_llm_calls": 2,
            "llm_calls_used": 0,
            "token_budget": 1000,
            "reserved_tokens": 0,
            "token_usage": {"input": 0, "output": 0},
        }
        value.update(overrides)
        return value

    def test_counts_call_and_reserves_tokens_before_request(self):
        state = self.state()
        output, reservation = prepare_llm_call(
            state, [{"role": "user", "content": "build a small API"}], 500
        )
        self.assertEqual(state["llm_calls_used"], 1)
        self.assertGreater(reservation, output)
        self.assertEqual(state["reserved_tokens"], reservation)

    def test_call_limit_blocks_before_request(self):
        state = self.state(llm_calls_used=2)
        with self.assertRaises(BudgetExceeded):
            prepare_llm_call(state, [{"role": "user", "content": "x"}], 10)

    def test_token_limit_caps_output_and_blocks_when_no_room(self):
        state = self.state(token_budget=20)
        output, _ = prepare_llm_call(
            state, [{"role": "user", "content": "x"}], 500
        )
        self.assertLess(output, 500)
        state = self.state(token_budget=1)
        with self.assertRaises(BudgetExceeded):
            prepare_llm_call(state, [{"role": "user", "content": "long prompt"}], 10)

    def test_continuation_payload_preserves_task_wide_limits(self):
        from task_budgets import build_continuation_payload

        state = {
            "task_id": "taskforge-25-step-acceptance-001",
            "project_id": "taskforge-25-step-acceptance-001",
            "token_budget": 1_000_000,
            "max_llm_calls": 60,
        }
        payload = build_continuation_payload(state)
        self.assertEqual(payload["max_tokens"], "1000000")
        self.assertEqual(payload["max_llm_calls"], "60")
        self.assertEqual(payload["task_id"], state["task_id"])
        self.assertEqual(payload["project_id"], state["project_id"])

    def test_settlement_uses_actual_provider_usage(self):
        state = self.state()
        _, reservation = prepare_llm_call(
            state, [{"role": "user", "content": "x"}], 100
        )
        settle_llm_call(state, reservation, SimpleNamespace(
            prompt_tokens=12, completion_tokens=34
        ))
        self.assertEqual(state["token_usage"], {"input": 12, "output": 34})
        self.assertEqual(state["reserved_tokens"], 0)

    def test_missing_usage_keeps_reservation_and_flags_uncertainty(self):
        state = self.state()
        _, reservation = prepare_llm_call(
            state, [{"role": "user", "content": "x"}], 100
        )
        settle_llm_call(state, reservation, None)
        self.assertEqual(state["reserved_tokens"], reservation)
        self.assertTrue(state["usage_unavailable"])


if __name__ == "__main__":
    unittest.main()
