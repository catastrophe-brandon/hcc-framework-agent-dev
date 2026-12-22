#!/usr/bin/env python3
"""Send a verified test-plan MR notification through the Slack MCP helper.

Reads the verified notification payload as JSON from stdin. The installed
slack-notify helper forwards the message to memory-server, which owns webhook
delivery and reports the result.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse


def fail(reason: str) -> int:
    print(json.dumps({"sent": False, "reason": reason}))
    return 1


def redact_webhook_url(value: str) -> str:
    return re.sub(
        r"https?://hooks\.slack(?:-gov)?\.com/[^\s\"'<>]+",
        "[Slack webhook URL redacted]",
        value,
    )


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, OSError):
        return fail("Invalid JSON payload")

    if not isinstance(payload, dict):
        return fail("Payload must be a JSON object")

    required = (
        "mr_title",
        "mr_url",
        "jira_issue_key",
        "jira_issue_url",
        "test_plan_path",
        "app_name",
        "environment",
        "change_reason",
    )
    if any(
        not isinstance(payload.get(key), str) or not payload[key].strip()
        for key in required
    ):
        return fail("Payload is missing required notification fields")

    mr_url = urlparse(payload["mr_url"])
    match = re.fullmatch(
        r"/consoledot/architecture/-/merge_requests/(\d+)/?", mr_url.path
    )
    if (
        mr_url.scheme != "https"
        or mr_url.hostname != "gitlab.cee.redhat.com"
        or not match
    ):
        return fail("MR URL must identify a consoledot/architecture merge request")

    mr_iid = match.group(1)
    jira_key = payload["jira_issue_key"]
    if not re.fullmatch(r"[A-Z][A-Z0-9]+-\d+", jira_key):
        return fail("Invalid Jira issue key")
    jira_url = urlparse(payload["jira_issue_url"])
    if (
        jira_url.scheme != "https"
        or jira_url.hostname != "redhat.atlassian.net"
        or jira_url.path != f"/browse/{jira_key}"
    ):
        return fail("Jira URL must identify the supplied issue")

    message_lines = [
        f"New UI test plan for {payload['app_name']} ({payload['environment']}):",
        f"<{payload['mr_url']}|{payload['mr_title']}>",
        f"Plan: {payload['test_plan_path']}",
        f"Ticket: <{payload['jira_issue_url']}|{jira_key}>",
        payload["change_reason"],
    ]
    if (
        isinstance(payload.get("destination_label"), str)
        and payload["destination_label"].strip()
    ):
        message_lines.append(f"Audience: {payload['destination_label'].strip()}")
    message = "\n".join(message_lines)

    app_root = Path(__file__).resolve().parents[5]
    helper = app_root / ".claude/skills/slack-notify/slack_notify.py"
    if not helper.is_file():
        return fail("Installed slack-notify helper not found")

    # The general helper deduplicates all event types by external_key. Scope
    # this explicit command to one MR so an unrelated Jira notification does
    # not suppress it; repeated delivery of this MR remains deduplicated.
    notification_key = f"{jira_key}:test-plan-mr:{mr_iid}"
    env = os.environ.copy()
    env["SLACK_NOTIFY_MODE"] = "immediate"
    try:
        result = subprocess.run(
            [sys.executable, str(helper), notification_key, "test_plan_mr", message],
            capture_output=True,
            text=True,
            check=False,
            env=env,
            timeout=40,
        )
    except (OSError, subprocess.TimeoutExpired):
        return fail("Slack MCP helper could not be reached")

    output = result.stdout.strip().splitlines()
    try:
        response = json.loads(output[-1]) if output else None
    except json.JSONDecodeError:
        response = None

    if result.returncode != 0 or not isinstance(response, dict):
        detail = redact_webhook_url(
            result.stderr.strip() or "Slack MCP helper returned no result"
        )
        return fail(detail[:400])

    if response.get("sent") is True:
        print(json.dumps({"sent": True, "reason": "ok", "mr_iid": int(mr_iid)}))
        return 0

    reason = response.get("reason")
    if not isinstance(reason, str) or not reason:
        reason = "Slack MCP did not confirm delivery"
    print(json.dumps({"sent": False, "reason": redact_webhook_url(reason)[:400]}))
    return 1


if __name__ == "__main__":
    sys.exit(main())
