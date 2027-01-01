#!/usr/bin/env python3
"""Translate Claude Code hook events into the native watchdog protocol."""

import json
from pathlib import Path
import re
import sys
import time

if __package__:
    from .. import watchdog
else:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import watchdog


EVENTS = {
    "pre-tool": "PreToolUse",
    "post-tool": "PostToolUse",
    "user-prompt": "UserPromptSubmit",
}
TOOLS = {
    "Read": "read_file",
    "Glob": "read_file",
    "Grep": "read_file",
    "AskUserQuestion": "ask_question",
    "Edit": "edit_file",
    "Write": "write_file",
    "MultiEdit": "multi_replace_file_content",
    "NotebookEdit": "replace_file_content",
}


def response_error(response):
    if not isinstance(response, dict):
        return None
    if response.get("error"):
        return response["error"]
    stderr = response.get("stderr") or ""
    if response.get("is_error"):
        return stderr or "tool failed"
    code = response.get("exit_code", response.get("exitCode", response.get("returncode")))
    if code is not None:
        if code not in (0, "0"):
            return stderr or f"exit status {code}"
    elif isinstance(stderr, str) and re.search(r"\b(?:fatal|failed|traceback|\w*error)\b", stderr, re.I):
        return stderr
    return None


def dispatch(data, command=None):
    if watchdog.is_disabled() or not isinstance(data, dict):
        return {}
    session = data.get("session_id")
    if not isinstance(session, str) or not session.strip():
        return {}
    event = data.get("hook_event_name")
    if command is not None and not (command == "post-tool" and event == "PostToolUseFailure"):
        event = EVENTS.get(command)
    payload = {"conversationId": session, "transcriptPath": data.get("transcript_path", "")}
    context = (watchdog.get_state_dir(), watchdog.get_mode(), time.time())
    if event == "UserPromptSubmit":
        watchdog.handle_pre_invocation({**payload, "invocationNum": 0}, *context)
        return {}

    tool, args = data.get("tool_name"), data.get("tool_input")
    if not isinstance(tool, str) or not tool.strip() or not isinstance(args, dict):
        return {}
    payload["toolCall"] = {"name": TOOLS.get(tool, tool), "args": args}
    if event == "PreToolUse":
        result = watchdog.handle_pre_tool(payload, *context)
        if result.get("decision") == "deny":
            return {"hookSpecificOutput": {
                "hookEventName": event,
                "permissionDecision": "deny",
                "permissionDecisionReason": result["reason"],
            }}
    elif event in ("PostToolUse", "PostToolUseFailure"):
        if event == "PostToolUseFailure":
            if not data.get("error") or data.get("is_interrupt"):
                return {}
            payload["error"] = data["error"]
        elif "tool_response" in data:
            payload["error"] = response_error(data["tool_response"])
        else:
            return {}
        watchdog.handle_post_tool(payload, *context)
        # Claude Code has no PreInvocation event. Check for a reminder after
        # recording a tool call, leaving native AGY PostToolUse unchanged.
        result = watchdog.handle_pre_invocation({**payload, "invocationNum": 1}, *context)
        if result.get("injectSteps"):
            return {"hookSpecificOutput": {
                "hookEventName": event,
                "additionalContext": result["injectSteps"][0]["systemMessage"]["systemMessage"],
            }}
    return {}


if __name__ == "__main__":
    try:
        output = dispatch(json.load(sys.stdin), sys.argv[1] if len(sys.argv) > 1 else None)
    except Exception:
        # Bad input or unavailable state must never block the host.
        output = {}
    print(json.dumps(output))
