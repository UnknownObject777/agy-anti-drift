#!/usr/bin/env python3
"""Unit tests for scripts/adapters/generic_jsonl.py."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
ADAPTER = str(REPO_ROOT / "scripts" / "adapters" / "generic_jsonl.py")


def _run_adapter(raw: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, ADAPTER, *args],
        input=raw,
        text=True,
        capture_output=True,
        check=False,
    )


def _jsonl(events: list[object]) -> str:
    return "\n".join(e if isinstance(e, str) else json.dumps(e) for e in events) + "\n"


class TestGenericJsonlAdapter(unittest.TestCase):
    def test_canonical_drift_stream_detects_hard_block(self) -> None:
        raw = _jsonl(
            [
                {
                    "type": "tool_result",
                    "session_id": "s1",
                    "tool": "run_command",
                    "args": {"cmd": "pytest"},
                    "error": "ImportError: missing",
                    "ts": 1000,
                },
                {
                    "type": "tool_result",
                    "session_id": "s1",
                    "tool": "run_command",
                    "args": {"cmd": "pytest"},
                    "error": "ImportError: missing",
                    "ts": 1010,
                },
                {
                    "type": "tool_result",
                    "session_id": "s1",
                    "tool": "run_command",
                    "args": {"cmd": "pytest"},
                    "error": "ImportError: missing",
                    "ts": 1020,
                },
                {
                    "type": "tool_call",
                    "session_id": "s1",
                    "tool": "run_command",
                    "args": {"cmd": "pytest"},
                    "ts": 1030,
                },
            ]
        )
        proc = _run_adapter(raw, "--summary")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out["events_processed"], 4)
        self.assertEqual(out["malformed_lines"], 0)
        self.assertGreaterEqual(out["hard_blocks"], 1)
        self.assertEqual(out["sessions"], ["s1"])
        self.assertEqual(out["verdict"], "drift_detected")

    def test_canonical_healthy_stream_has_zero_false_positives(self) -> None:
        raw = _jsonl(
            [
                {
                    "type": "user_message",
                    "session_id": "healthy-1",
                    "ts": 2000,
                },
                {
                    "type": "tool_result",
                    "session_id": "healthy-1",
                    "tool": "edit_file",
                    "args": {"path": "app.py", "patch": "v1"},
                    "error": None,
                    "ts": 2010,
                },
                {
                    "type": "tool_result",
                    "session_id": "healthy-1",
                    "tool": "run_command",
                    "args": {"cmd": "pytest"},
                    "error": "AssertionError: expected 1 got 0",
                    "ts": 2020,
                },
                {
                    "type": "assistant_message",
                    "session_id": "healthy-1",
                    "ts": 2030,
                },
                {
                    "type": "tool_result",
                    "session_id": "healthy-1",
                    "tool": "edit_file",
                    "args": {"path": "app.py", "patch": "v2"},
                    "error": None,
                    "ts": 2040,
                },
                {
                    "type": "tool_result",
                    "session_id": "healthy-1",
                    "tool": "run_command",
                    "args": {"cmd": "pytest"},
                    "error": "KeyError: 'id'",
                    "ts": 2050,
                },
                {
                    "type": "assistant_message",
                    "session_id": "healthy-1",
                    "ts": 2060,
                },
                {
                    "type": "tool_result",
                    "session_id": "healthy-1",
                    "tool": "edit_file",
                    "args": {"path": "app.py", "patch": "v3"},
                    "error": None,
                    "ts": 2070,
                },
                {
                    "type": "tool_result",
                    "session_id": "healthy-1",
                    "tool": "run_command",
                    "args": {"cmd": "pytest"},
                    "error": None,
                    "ts": 2080,
                },
            ]
        )
        proc = _run_adapter(raw, "--summary")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out["soft_trips"], 0)
        self.assertEqual(out["hard_blocks"], 0)
        self.assertEqual(out["verdict"], "clean")

    def test_codex_cli_jsonl_stream_error_loop_and_agent_message_reset(self) -> None:
        raw = _jsonl(
            [
                {"type": "thread.started", "thread_id": "codex-t1", "ts": 3000},
                {"type": "turn.started", "ts": 3005},
                {
                    "type": "item.completed",
                    "item": {
                        "type": "command_execution",
                        "command": "pytest tests/test_app.py",
                        "exit_code": 1,
                        "aggregated_output": "ModuleNotFoundError: foo",
                    },
                    "ts": 3010,
                },
                {
                    "type": "item.completed",
                    "item": {
                        "type": "agent_message",
                        "text": "Investigating missing module.",
                    },
                    "ts": 3015,
                },
                {
                    "type": "item.completed",
                    "item": {
                        "type": "command_execution",
                        "command": "pytest tests/test_app.py",
                        "exit_code": 1,
                        "aggregated_output": "ModuleNotFoundError: foo",
                    },
                    "ts": 3020,
                },
                {
                    "type": "item.completed",
                    "item": {
                        "type": "command_execution",
                        "command": "pytest tests/test_app.py",
                        "exit_code": 1,
                        "aggregated_output": "ModuleNotFoundError: foo",
                    },
                    "ts": 3030,
                },
                {
                    "type": "item.started",
                    "item": {
                        "type": "command_execution",
                        "command": "pytest tests/test_app.py",
                    },
                    "ts": 3040,
                },
                {
                    "type": "item.completed",
                    "item": {
                        "type": "file_change",
                        "changes": [{"path": "foo.py", "kind": "add"}],
                        "status": "completed",
                    },
                    "ts": 3050,
                },
                {
                    "type": "item.completed",
                    "item": {
                        "type": "mcp_tool_call",
                        "tool": "lookup_docs",
                        "arguments": {"q": "foo"},
                        "status": "completed",
                    },
                    "ts": 3060,
                },
            ]
        )
        proc = _run_adapter(raw, "--summary")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out["sessions"], ["codex-t1"])
        self.assertGreaterEqual(out["hard_blocks"], 1)
        self.assertEqual(out["verdict"], "drift_detected")

    def test_malformed_and_blank_lines_are_counted_and_skipped(self) -> None:
        raw = _jsonl(
            [
                "",
                "not-valid-json",
                "[1, 2, 3]",
                {"type": "unknown_event", "session_id": "s2", "ts": 4000},
                {"type": "assistant_message", "session_id": "s2", "ts": 4010},
            ]
        )
        proc = _run_adapter(raw, "--summary")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertEqual(out["malformed_lines"], 3)
        self.assertEqual(out["events_processed"], 1)
        self.assertEqual(out["verdict"], "clean")

    def test_fail_on_drift_exit_codes_and_shadow_mode(self) -> None:
        drift_raw = _jsonl(
            [
                {
                    "type": "tool_result",
                    "session_id": "s3",
                    "tool": "run_command",
                    "args": {"cmd": "pytest"},
                    "error": "RuntimeError: boom",
                    "ts": 5000,
                },
                {
                    "type": "tool_result",
                    "session_id": "s3",
                    "tool": "run_command",
                    "args": {"cmd": "pytest"},
                    "error": "RuntimeError: boom",
                    "ts": 5010,
                },
                {
                    "type": "tool_result",
                    "session_id": "s3",
                    "tool": "run_command",
                    "args": {"cmd": "pytest"},
                    "error": "RuntimeError: boom",
                    "ts": 5020,
                },
                {
                    "type": "tool_call",
                    "session_id": "s3",
                    "tool": "run_command",
                    "args": {"cmd": "pytest"},
                    "ts": 5030,
                },
            ]
        )
        proc_fail = _run_adapter(drift_raw, "--summary", "--fail-on-drift")
        self.assertEqual(proc_fail.returncode, 2, proc_fail.stderr)

        proc_shadow = _run_adapter(drift_raw, "--mode", "shadow")
        self.assertEqual(proc_shadow.returncode, 0, proc_shadow.stderr)
        rows = [json.loads(line) for line in proc_shadow.stdout.splitlines() if line.strip()]
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(row["decision"] == {} for row in rows))

        proc_clean = _run_adapter("", "--summary", "--fail-on-drift")
        self.assertEqual(proc_clean.returncode, 0, proc_clean.stderr)
        clean_out = json.loads(proc_clean.stdout)
        self.assertEqual(clean_out["verdict"], "clean")

    def test_input_file_and_persistent_state_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            input_file = Path(tmp) / "events.jsonl"
            state_dir = Path(tmp) / "state"
            input_file.write_text(
                _jsonl(
                    [
                        {
                            "type": "tool_result",
                            "session_id": "s4",
                            "tool": "edit_file",
                            "args": {"path": "a.py"},
                            "error": None,
                            "ts": 6000,
                        }
                    ]
                ),
                encoding="utf-8",
            )
            proc = _run_adapter(
                "",
                "--input",
                str(input_file),
                "--state-dir",
                str(state_dir),
                "--summary",
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            out = json.loads(proc.stdout)
            self.assertEqual(out["events_processed"], 1)
            self.assertTrue((state_dir / "sessions" / "s4.json").is_file())


if __name__ == "__main__":
    unittest.main()
