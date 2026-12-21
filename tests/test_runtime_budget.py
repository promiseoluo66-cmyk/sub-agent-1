import time
import unittest
from runtime_budget import configure_deadline, remaining_seconds, remaining_timeout, RuntimeBudgetExpired


class RuntimeBudgetTests(unittest.TestCase):
    def test_reserves_checkpoint_time_inside_worker_deadline(self):
        end = configure_deadline(600, reserve_seconds=60)
        self.assertLessEqual(end - time.monotonic(), 540)
        self.assertLessEqual(remaining_timeout(120), 120)

    def test_timeout_is_capped_by_remaining_budget(self):
        configure_deadline(600, reserve_seconds=599)
        self.assertLessEqual(remaining_timeout(120), 1)

    def test_expired_budget_prevents_new_operation(self):
        configure_deadline(600, reserve_seconds=599.99)
        time.sleep(0.02)
        with self.assertRaises(RuntimeBudgetExpired):
            remaining_timeout(120)

    def test_invalid_reserve_is_rejected(self):
        with self.assertRaises(ValueError):
            configure_deadline(60, reserve_seconds=60)


if __name__ == "__main__":
    unittest.main()
