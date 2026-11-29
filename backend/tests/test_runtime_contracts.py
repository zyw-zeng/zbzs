import unittest
from datetime import UTC, datetime

from app.runtime_contracts import allows_receipt, report_window


class RuntimeContractsTest(unittest.TestCase):
    def test_receipt_must_progress_and_cannot_overwrite_terminal_state(self):
        self.assertTrue(allows_receipt("dispatched", "accepted"))
        self.assertTrue(allows_receipt("playing", "completed"))
        self.assertFalse(allows_receipt("dispatched", "completed"))
        self.assertFalse(allows_receipt("completed", "failed"))
        self.assertFalse(allows_receipt("playing", "accepted"))

    def test_report_dates_use_half_open_shanghai_days(self):
        now = datetime(2026, 11, 29, 16, 0, tzinfo=UTC)
        start, end = report_window(now, 7)
        self.assertEqual(start, datetime(2026, 11, 23, 16, 0, tzinfo=UTC))
        self.assertEqual(end, datetime(2026, 11, 30, 16, 0, tzinfo=UTC))
