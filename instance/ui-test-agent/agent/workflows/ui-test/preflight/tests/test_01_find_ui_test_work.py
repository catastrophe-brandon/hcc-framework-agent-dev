"""Regression tests for UI-test work selection and Slack retry scheduling."""

import importlib.util
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch


PREFLIGHT_PATH = Path(__file__).parents[1] / "01-find-ui-test-work.py"


class TestNotificationScheduling(unittest.TestCase):
    def setUp(self):
        self.common = types.ModuleType("common")
        self.common.INSTANCE_ID = "test-instance"
        self.common.get_capacity = Mock(return_value=(10, 10))
        self.common.output_result = Mock()

        self.jira = types.ModuleType("jira_mcp")
        self.jira.jira_call = Mock()
        self.jira.jira_cleanup = Mock()

        self.memory = types.ModuleType("memory_mcp")
        self.memory.memory_call = Mock()
        self.memory.memory_cleanup = Mock()

        self.module_patcher = patch.dict(
            sys.modules,
            {
                "common": self.common,
                "jira_mcp": self.jira,
                "memory_mcp": self.memory,
            },
        )
        self.module_patcher.start()
        spec = importlib.util.spec_from_file_location("ui_test_preflight", PREFLIGHT_PATH)
        self.preflight = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.preflight)
        self.preflight.BOT_LABEL = "hcc-ui-test"

    def tearDown(self):
        self.module_patcher.stop()

    @staticmethod
    def pending_task(last_attempt=None, attempts=1):
        metadata = {
            "slack_notification_status": "pending",
            "notification_only_ready": True,
            "last_step": "plan_mr_slack_pending",
            "slack_notification_attempts": attempts,
        }
        if last_attempt:
            metadata["slack_notification_last_attempt_at"] = last_attempt
        return {
            "external_key": "UI-100",
            "source_type": "jira",
            "status": "in_progress",
            "metadata": metadata,
        }

    @staticmethod
    def issue(key):
        return {
            "key": key,
            "fields": {
                "summary": f"UI test request {key}",
                "status": {"name": "Open"},
            },
        }

    def test_pending_notification_does_not_block_a_fresh_ticket(self):
        past_attempt = (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
        tasks = {"UI-100": self.pending_task(past_attempt)}

        work, error = self.preflight._classify_issues(
            [self.issue("UI-100"), self.issue("UI-200")], tasks
        )

        self.assertIsNone(error)
        self.assertEqual(work["active"], [])
        self.assertEqual(len(work["notification"]), 1)
        selected = self.preflight._select_work(work)
        self.assertEqual(selected[0], "new")
        self.assertEqual(selected[1][0]["key"], "UI-200")

    def test_pending_notification_retry_is_not_gated_by_test_capacity(self):
        past_attempt = (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
        task = self.pending_task(past_attempt)
        self.memory.memory_call.return_value = [task]
        self.jira.jira_call.return_value = {
            "issues": [self.issue("UI-100")],
            "next_page_token": None,
        }

        self.preflight.main()

        self.common.output_result.assert_called_once()
        result_type, message = self.common.output_result.call_args.args
        self.assertEqual(result_type, "start")
        self.assertIn("retry pending test-plan MR Slack notification", message)
        self.common.get_capacity.assert_not_called()

    def test_notification_only_task_does_not_consume_fresh_ticket_capacity(self):
        past_attempt = (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()
        self.common.get_capacity.return_value = (1, 1)
        self.memory.memory_call.return_value = [self.pending_task(past_attempt)]
        self.jira.jira_call.return_value = {
            "issues": [self.issue("UI-100"), self.issue("UI-200")],
            "next_page_token": None,
        }

        self.preflight.main()

        result_type, message = self.common.output_result.call_args.args
        self.assertEqual(result_type, "start")
        self.assertIn("Jira issue: UI-200", message)

    def test_backoff_defers_retry_until_delay_has_elapsed(self):
        attempt_time = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
        task = self.pending_task(attempt_time.isoformat(), attempts=2)

        self.assertFalse(
            self.preflight._notification_retry_due(
                task, now=attempt_time + timedelta(minutes=29)
            )
        )
        self.assertTrue(
            self.preflight._notification_retry_due(
                task, now=attempt_time + timedelta(minutes=31)
            )
        )

    def test_backoff_task_is_not_reclassified_as_active_test_work(self):
        attempt_time = datetime.now(timezone.utc).isoformat()
        tasks = {"UI-100": self.pending_task(attempt_time, attempts=2)}

        work, error = self.preflight._classify_issues(
            [self.issue("UI-100")], tasks
        )

        self.assertIsNone(error)
        self.assertEqual(work["active"], [])
        self.assertEqual(work["notification"], [])
        self.assertIsNone(self.preflight._select_work(work))


if __name__ == "__main__":
    unittest.main()
