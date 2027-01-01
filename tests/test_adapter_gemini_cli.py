"""Gemini CLI adapter tests. Only pass synthetic tool results to the watchdog."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts.adapters import gemini_cli


ADAPTER = Path(__file__).resolve().parents[1] / "scripts" / "adapters" / "gemini_cli.py"


def call(name="run_shell_command", command="run tests", **response):
    return {
        "tool_name": name,
        "tool_input": {"command": command},
        "tool_response": response,
    }


class GeminiAdapterTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "sessions" / "gemini-test.json"
        env = {k: v for k, v in os.environ.items() if not k.startswith("AGY_")}
        env["AGY_ANTI_DRIFT_STATE_DIR"] = tmp.name
        patcher = patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def hook(self, event, **data):
        return gemini_cli.dispatch({"hook_event_name": event, "session_id": "gemini-test", **data})

    def cli(self, payload, *args):
        proc = subprocess.run(
            [sys.executable, str(ADAPTER), *args],
            input=payload if isinstance(payload, str) else json.dumps(payload),
            text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_failure_streak_and_explicit_commands(self):
        payload = dict(session_id="gemini-test", **call(error="synthetic build failure"))
        for _ in range(3):
            self.assertEqual(self.cli(payload, "after-tool"), {})
        del payload["tool_response"]
        result = self.cli(payload, "before-tool")
        self.assertEqual(result["decision"], "deny")
        self.assertIn("consecutive identical error", result["reason"])
        self.assertNotIn("synthetic build failure", self.state.read_text())

    def test_error_shapes_and_normal_output(self):
        for response in [
            {"error": {"message": "failure"}}, {"errorMessage": "failed"},
            {"status": "error"}, {"returnDisplay": "Error: missing input"},
            {"returnDisplay": "Process exited with code 2"},
        ]:
            self.assertTrue(gemini_cli.response_error(response), response)
        self.assertFalse(gemini_cli.response_error({"status": "success", "returnDisplay": "Error: example"}))
        for display in ("0 errors", "Exit code: 0", {"result": "ok"}, "read error handling guide"):
            self.assertFalse(gemini_cli.response_error({"returnDisplay": display}))

    def test_repeats_and_alternating_calls(self):
        for _ in range(3):
            self.hook("AfterTool", **call())
        self.assertIn("4x identical", self.hook("BeforeTool", **call())["reason"])
        for arg in ["a", "b", "a", "b", "a"]:
            self.hook("AfterTool", **call(command=arg))
        self.assertIn("ping-pong", self.hook("BeforeTool", **call(command="b"))["reason"])

    def test_read_tools_and_distinct_edits_are_not_blocked(self):
        for name in ("read_file", "list_directory", "glob", "grep_search", "search_file_content"):
            for _ in range(3):
                self.hook("AfterTool", **call(name, error="file missing"))
            self.assertEqual(self.hook("BeforeTool", **call(name)), {})
        for name in ("replace", "edit", "write_file"):
            for n in range(3):
                self.hook("AfterTool", **call(name, str(n)))
                self.assertEqual(self.hook("BeforeTool", **call(command=name)), {})
                self.hook("AfterTool", **call(command=name, error="exit status 1"))

    def test_after_tool_records_and_before_model_debounces(self):
        os.environ["AGY_DRIFT_SOFT_TOOLS"] = "2"
        event = {"session_id": "gemini-test", "hook_event_name": "AfterTool", **call()}
        for _ in range(2):
            self.assertEqual(self.cli(event), {})
        self.assertEqual(json.loads(self.state.read_text())["soft_trips"], 0)
        notice = self.cli({"session_id": "gemini-test"}, "before-model")
        self.assertIn("tools_since_visible", notice["systemMessage"])
        self.assertEqual(self.hook("BeforeModel"), {})

    def test_first_invocation_and_new_prompt_reset_silence(self):
        os.environ["AGY_DRIFT_SOFT_TOOLS"] = "1"
        for event in ({"hook_event_name": "BeforeAgent", "prompt": "continue"},
                      {"hook_event_name": "BeforeModel", "invocation_num": 0}):
            self.hook("AfterTool", **call())
            self.assertEqual(self.cli(dict(session_id="gemini-test", **event)), {})
            self.assertEqual(json.loads(self.state.read_text())["tools_since_visible"], 0)
            self.assertEqual(self.hook("BeforeModel"), {})

    def test_shadow_and_disabled_modes(self):
        os.environ["AGY_ANTI_DRIFT_MODE"] = "shadow"
        for _ in range(3):
            self.hook("AfterTool", **call(status="error"))
        self.assertEqual(self.hook("BeforeTool", **call()), {})
        self.assertEqual(self.hook("BeforeModel"), {})
        saved = self.state.read_text()
        self.assertEqual(json.loads(saved)["hard_trips"], 1)
        self.assertEqual(json.loads(saved)["soft_trips"], 1)
        os.environ["AGY_ANTI_DRIFT_OFF"] = "1"
        self.assertEqual(self.cli(dict(session_id="gemini-test", **call()), "after-tool"), {})
        self.assertEqual(self.state.read_text(), saved)

    def test_fail_open(self):
        for bad in ("", "not JSON", "null", "[]", {}, {"hook_event_name": "AfterTool"},
                    {"session_id": "gemini-test", "hook_event_name": "AfterTool"}):
            self.assertEqual(self.cli(bad), {})
        self.assertFalse(self.state.exists())
        os.environ["AGY_ANTI_DRIFT_STATE_DIR"] = str(ADAPTER)
        self.assertEqual(self.cli(dict(session_id="gemini-test", **call()), "after-tool"), {})
