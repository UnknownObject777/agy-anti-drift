"""Exercise Claude Code's stdin/stdout contract with isolated watchdog state."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts.adapters import claude_code


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "adapters" / "claude_code.py"


def event(kind="PostToolUse", tool="Bash", command="run tests", **extra):
    return {
        "hook_event_name": kind,
        "session_id": "fixture",
        "tool_name": tool,
        "tool_input": {"command": command},
        "tool_response": {},
        **extra,
    }


class TestClaudeCode(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "sessions" / "fixture.json"
        env = {k: v for k, v in os.environ.items() if not k.startswith("AGY_")}
        env["AGY_ANTI_DRIFT_STATE_DIR"] = tmp.name
        override = patch.dict(os.environ, env, clear=True)
        override.start()
        self.addCleanup(override.stop)

    def invoke(self, payload, *args):
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            input=payload if isinstance(payload, str) else json.dumps(payload),
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def assert_denied(self, result, reason):
        self.assertEqual(set(result), {"hookSpecificOutput"})
        output = result["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "PreToolUse")
        self.assertEqual(output["permissionDecision"], "deny")
        self.assertIn(reason, output["permissionDecisionReason"])

    def test_failed_commands_and_escape_hatches(self):
        for _ in range(3):
            self.invoke(event(tool_response={"is_error": True, "error": "fixture failure"}))
        self.assert_denied(self.invoke(event("PreToolUse")), "consecutive identical error")
        self.assertNotIn("fixture failure", self.state.read_text())
        for tool in ("Read", "Glob", "Grep", "AskUserQuestion"):
            for _ in range(3):
                claude_code.dispatch(event(tool=tool))
            self.assertEqual(claude_code.dispatch(event("PreToolUse", tool)), {})

    def test_native_failure_and_response_errors(self):
        for response in ({"exit_code": 1}, {"exitCode": 2}, {"stderr": "Error: missing"},
                         {"error": "missing"}, {"is_error": True}):
            self.assertTrue(claude_code.response_error(response))
        self.assertFalse(claude_code.response_error({"stderr": "warning: slow"}))
        self.assertFalse(claude_code.response_error({"exit_code": 0, "stderr": "0 errors"}))
        payload = event("PostToolUseFailure", error="exit 2")
        del payload["tool_response"]
        self.assertEqual(self.invoke(payload), {})
        second = self.invoke(payload)["hookSpecificOutput"]
        self.assertEqual(second["hookEventName"], "PostToolUseFailure")
        self.assertIn("consecutive_errors", second["additionalContext"])
        self.invoke(payload)
        self.assert_denied(self.invoke(event("PreToolUse")), "consecutive identical error")

    def test_repeat_and_ping_pong(self):
        for _ in range(3):
            self.assertEqual(claude_code.dispatch(event(command="a")), {})
        self.assert_denied(self.invoke(event(command="a"), "pre-tool"), "4x identical")
        for command in ["a", "b", "a", "b", "a"]:
            claude_code.dispatch(event(command=command, session_id="alternating"))
        self.assert_denied(
            self.invoke(event("PreToolUse", command="b", session_id="alternating")), "ping-pong"
        )

    def test_distinct_edits_preserve_tdd_progress(self):
        for tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
            for n in range(3):
                claude_code.dispatch(event(
                    tool=tool, session_id=tool, tool_input={"content": str(n)}
                ))
                self.assertEqual(claude_code.dispatch(event("PreToolUse", session_id=tool)), {})
                claude_code.dispatch(event(session_id=tool, tool_response={"exit_code": 1}))

    def test_silence_debounce_and_turn_reset(self):
        os.environ["AGY_DRIFT_SOFT_TOOLS"] = "2"
        payload = event()
        del payload["hook_event_name"]
        self.assertEqual(self.invoke(payload, "post-tool"), {})
        output = self.invoke(event())["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "PostToolUse")
        self.assertIn("tools_since_visible", output["additionalContext"])
        self.assertEqual(self.invoke(event()), {})
        self.assertEqual(self.invoke({"session_id": "fixture"}, "user-prompt"), {})
        self.assertEqual(json.loads(self.state.read_text())["tools_since_visible"], 0)

    def test_shadow_records_but_off_does_nothing(self):
        os.environ["AGY_ANTI_DRIFT_MODE"] = "shadow"
        os.environ["AGY_DRIFT_SOFT_TOOLS"] = "2"
        for _ in range(3):
            self.assertEqual(self.invoke(event()), {})
        self.assertEqual(self.invoke(event("PreToolUse")), {})
        saved = self.state.read_text()
        self.assertEqual(json.loads(saved)["hard_trips"], 1)
        self.assertEqual(json.loads(saved)["soft_trips"], 1)
        os.environ["AGY_ANTI_DRIFT_OFF"] = "1"
        self.assertEqual(self.invoke(event()), {})
        self.assertEqual(self.state.read_text(), saved)

    def test_fail_open(self):
        for bad in ("", "{", "[]", {}, event("Other"), event(session_id=""), event(tool_input=None)):
            self.assertEqual(self.invoke(bad), {})
        self.assertEqual(self.invoke(event("PostToolUseFailure")), {})
        self.assertEqual(self.invoke(event("PostToolUseFailure", error="cancelled", is_interrupt=True)), {})
        self.assertFalse(self.state.exists())
        os.environ["AGY_ANTI_DRIFT_STATE_DIR"] = str(SCRIPT)
        self.assertEqual(self.invoke(event()), {})
