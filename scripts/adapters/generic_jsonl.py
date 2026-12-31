#!/usr/bin/env python3
"""Generic JSONL & OpenAI Codex CLI (`codex exec --json`) stdin adapter for watchdog.py.

Stdlib Python 3.10+ only. Fail-open exit 0 by default (exits 2 only when
--fail-on-drift is explicitly passed and drift is detected).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Iterable, TextIO

_SCRIPTS_DIR = str(Path(__file__).resolve().parents[1])
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

import watchdog  # noqa: E402


_CANONICAL_TYPES = frozenset(
    {"tool_call", "tool_result", "assistant_message", "user_message"}
)


def _parse_ts(raw: Any, fallback: float) -> float:
    parsed = watchdog._parse_timestamp(raw)
    return parsed if parsed is not None else fallback


def _extract_codex_command_error(item: dict[str, Any]) -> str | None:
    err = item.get("error")
    if isinstance(err, str) and err.strip():
        return err.strip()
    if isinstance(err, dict):
        msg = err.get("message") or err.get("text")
        if isinstance(msg, str) and msg.strip():
            return msg.strip()
        return json.dumps(err, separators=(",", ":"), ensure_ascii=False)

    exit_code = item.get("exit_code")
    status = str(item.get("status") or "").strip().lower()
    failed = (
        status == "failed"
        or (isinstance(exit_code, int) and not isinstance(exit_code, bool) and exit_code != 0)
    )
    if not failed:
        return None

    for key in ("stderr", "aggregated_output", "output"):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    if isinstance(exit_code, int) and not isinstance(exit_code, bool):
        return f"exit_code={exit_code}"
    return "command_failed"


def _extract_codex_generic_error(item: dict[str, Any]) -> str | None:
    err = item.get("error")
    if isinstance(err, str) and err.strip():
        return err.strip()
    if isinstance(err, dict):
        return json.dumps(err, separators=(",", ":"), ensure_ascii=False)
    status = str(item.get("status") or "").strip().lower()
    if status == "failed":
        for key in ("message", "output", "result"):
            val = item.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return "failed"
    return None


def _normalize_event(
    raw: dict[str, Any],
    *,
    active_session: str,
    fallback_ts: float,
) -> tuple[str, dict[str, Any] | None]:
    """Normalize a canonical or OpenAI Codex CLI `--json` event.

    Returns (updated_active_session, normalized_event_or_None).
    """
    etype = str(raw.get("type") or "").strip()
    ts = _parse_ts(
        raw.get("ts")
        if raw.get("ts") is not None
        else (raw.get("timestamp") if raw.get("timestamp") is not None else raw.get("created_at")),
        fallback_ts,
    )

    # 1. OpenAI Codex CLI `--json` lifecycle events
    if etype == "thread.started":
        tid = str(raw.get("thread_id") or raw.get("session_id") or raw.get("id") or "").strip()
        return (tid or active_session), None

    if etype == "turn.started":
        sid = str(raw.get("thread_id") or raw.get("session_id") or active_session).strip() or "default"
        return sid, {"type": "user_message", "session_id": sid, "ts": ts}

    if etype in {"item.started", "item.completed"}:
        item = raw.get("item")
        if not isinstance(item, dict):
            return active_session, None
        sid = str(raw.get("thread_id") or raw.get("session_id") or active_session).strip() or "default"
        item_type = str(item.get("type") or "").strip()

        if item_type == "command_execution":
            cmd = item.get("command")
            args: dict[str, Any] = {"command": cmd if cmd is not None else ""}
            if etype == "item.started":
                return sid, {
                    "type": "tool_call",
                    "session_id": sid,
                    "tool": "run_command",
                    "args": args,
                    "ts": ts,
                }
            return sid, {
                "type": "tool_result",
                "session_id": sid,
                "tool": "run_command",
                "args": args,
                "error": _extract_codex_command_error(item),
                "ts": ts,
            }

        if item_type == "file_change":
            changes = item.get("changes")
            if isinstance(changes, list):
                args = {"changes": changes}
            elif item.get("path") is not None:
                args = {"path": str(item.get("path"))}
            else:
                args = {}
            if etype == "item.started":
                return sid, {
                    "type": "tool_call",
                    "session_id": sid,
                    "tool": "edit_file",
                    "args": args,
                    "ts": ts,
                }
            return sid, {
                "type": "tool_result",
                "session_id": sid,
                "tool": "edit_file",
                "args": args,
                "error": _extract_codex_generic_error(item),
                "ts": ts,
            }

        if item_type == "mcp_tool_call":
            tool_name = str(item.get("tool") or item.get("name") or "mcp_tool_call").strip()
            raw_args = item.get("arguments")
            if raw_args is None:
                raw_args = item.get("args")
            args = raw_args if isinstance(raw_args, dict) else {}
            if etype == "item.started":
                return sid, {
                    "type": "tool_call",
                    "session_id": sid,
                    "tool": tool_name,
                    "args": args,
                    "ts": ts,
                }
            return sid, {
                "type": "tool_result",
                "session_id": sid,
                "tool": tool_name,
                "args": args,
                "error": _extract_codex_generic_error(item),
                "ts": ts,
            }

        if item_type == "agent_message" and etype == "item.completed":
            text = str(item.get("text") or item.get("content") or "").strip()
            if text or item.get("text") is not None or item.get("content") is not None:
                return sid, {"type": "assistant_message", "session_id": sid, "ts": ts}
            return sid, None

        return sid, None

    # 2. Canonical generic JSONL schema
    if etype in _CANONICAL_TYPES:
        sid = str(raw.get("session_id") or raw.get("conversation_id") or active_session).strip() or "default"
        args_val = raw.get("args")
        args_dict = args_val if isinstance(args_val, dict) else ({} if args_val is None else {"value": args_val})
        return sid, {
            "type": etype,
            "session_id": sid,
            "tool": str(raw.get("tool") or "").strip(),
            "args": args_dict,
            "error": raw.get("error"),
            "ts": ts,
        }

    return active_session, None


def _reset_session_visible(state_dir: str, conv_id: str, now: float) -> None:
    spath = watchdog.session_path(state_dir, conv_id)
    if not os.path.isfile(spath):
        return
    state = watchdog.load_state(spath, now)
    state["tools_since_visible"] = 0
    state["last_visible_ts"] = now
    state["updated_ts"] = now
    watchdog.save_state(spath, state)


def process_stream(
    lines: Iterable[str],
    *,
    state_dir: str,
    mode: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    decisions: list[dict[str, Any]] = []
    sessions_seen: set[str] = set()
    events_processed = 0
    malformed_lines = 0
    soft_trips = 0
    hard_blocks = 0
    active_session = "default"

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped:
            malformed_lines += 1
            continue
        try:
            parsed = json.loads(stripped)
        except Exception:
            malformed_lines += 1
            continue
        if not isinstance(parsed, dict):
            malformed_lines += 1
            continue

        fallback_ts = time.time()
        active_session, event = _normalize_event(
            parsed,
            active_session=active_session,
            fallback_ts=fallback_ts,
        )
        if event is None:
            continue

        conv_id = str(event.get("session_id") or "default")
        sessions_seen.add(conv_id)
        events_processed += 1
        ts = float(event.get("ts") or fallback_ts)
        etype = event["type"]
        spath = watchdog.session_path(state_dir, conv_id)

        if etype == "user_message":
            decision = watchdog.handle_pre_invocation(
                {"conversationId": conv_id, "invocationNum": 0},
                state_dir,
                mode,
                ts,
            )
            decisions.append({"session_id": conv_id, "type": etype, "decision": decision})
        elif etype == "assistant_message":
            _reset_session_visible(state_dir, conv_id, ts)
            decisions.append({"session_id": conv_id, "type": etype, "decision": {}})
        elif etype == "tool_call":
            before = watchdog.load_state(spath, ts) if os.path.isfile(spath) else None
            before_hard = int(before.get("hard_trips", 0)) if before else 0
            decision = watchdog.handle_pre_tool(
                {
                    "conversationId": conv_id,
                    "toolName": event.get("tool", ""),
                    "args": event.get("args", {}),
                },
                state_dir,
                mode,
                ts,
            )
            after = watchdog.load_state(spath, ts) if os.path.isfile(spath) else None
            after_hard = int(after.get("hard_trips", 0)) if after else 0
            if after_hard > before_hard or decision.get("decision") == "deny":
                hard_blocks += 1
            decisions.append(
                {
                    "session_id": conv_id,
                    "type": etype,
                    "tool": event.get("tool", ""),
                    "decision": decision,
                }
            )
        elif etype == "tool_result":
            watchdog.handle_post_tool(
                {
                    "conversationId": conv_id,
                    "toolName": event.get("tool", ""),
                    "args": event.get("args", {}),
                    "error": event.get("error"),
                },
                state_dir,
                mode,
                ts,
            )
            before = watchdog.load_state(spath, ts) if os.path.isfile(spath) else None
            before_soft = int(before.get("soft_trips", 0)) if before else 0
            decision = watchdog.handle_pre_invocation(
                {"conversationId": conv_id, "invocationNum": 1},
                state_dir,
                mode,
                ts,
            )
            after = watchdog.load_state(spath, ts) if os.path.isfile(spath) else None
            after_soft = int(after.get("soft_trips", 0)) if after else 0
            if after_soft > before_soft or bool(decision.get("injectSteps")):
                soft_trips += 1
            decisions.append(
                {
                    "session_id": conv_id,
                    "type": etype,
                    "tool": event.get("tool", ""),
                    "decision": decision,
                }
            )

    verdict = "drift_detected" if (hard_blocks > 0 or soft_trips > 0) else "clean"
    summary: dict[str, Any] = {
        "events_processed": events_processed,
        "malformed_lines": malformed_lines,
        "soft_trips": soft_trips,
        "hard_blocks": hard_blocks,
        "sessions": sorted(sessions_seen),
        "verdict": verdict,
    }
    return decisions, summary


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Stream generic JSONL or OpenAI Codex CLI --json events into watchdog.py."
    )
    parser.add_argument("--input", dest="input_path", help="Read JSONL events from a file path instead of stdin.")
    parser.add_argument("--summary", action="store_true", help="Emit a single JSON summary object.")
    parser.add_argument("--state-dir", dest="state_dir", help="Optional persistent state directory.")
    parser.add_argument("--mode", choices=("enforce", "shadow"), help="Override watchdog mode.")
    parser.add_argument(
        "--fail-on-drift",
        action="store_true",
        help="Exit 2 when hard_blocks > 0 or soft_trips > 0.",
    )
    return parser


def _write_output(
    decisions: list[dict[str, Any]],
    summary: dict[str, Any],
    *,
    emit_summary: bool,
    out: TextIO,
) -> None:
    if emit_summary:
        out.write(json.dumps(summary, separators=(",", ":"), ensure_ascii=False) + "\n")
        return
    for row in decisions:
        out.write(json.dumps(row, separators=(",", ":"), ensure_ascii=False) + "\n")


def main(argv: list[str] | None = None) -> int:
    try:
        parser = build_parser()
        args = parser.parse_args(argv)
        mode = args.mode if args.mode else watchdog.get_mode()

        if args.input_path:
            in_path = Path(args.input_path)
            if not in_path.is_file():
                empty_summary = {
                    "events_processed": 0,
                    "malformed_lines": 0,
                    "soft_trips": 0,
                    "hard_blocks": 0,
                    "sessions": [],
                    "verdict": "clean",
                }
                _write_output([], empty_summary, emit_summary=args.summary, out=sys.stdout)
                return 0
            with in_path.open("r", encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()
        else:
            lines = sys.stdin.readlines()

        if args.state_dir:
            state_dir = os.path.expanduser(args.state_dir)
            decisions, summary = process_stream(lines, state_dir=state_dir, mode=mode)
        else:
            with tempfile.TemporaryDirectory(prefix="agy_generic_jsonl_") as tmp_dir:
                decisions, summary = process_stream(lines, state_dir=tmp_dir, mode=mode)

        _write_output(decisions, summary, emit_summary=args.summary, out=sys.stdout)
        if args.fail_on_drift and summary["verdict"] == "drift_detected":
            return 2
        return 0
    except SystemExit:
        return 0
    except Exception:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
