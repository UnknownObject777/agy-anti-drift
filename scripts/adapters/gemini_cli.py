#!/usr/bin/env python3
"""Run the AGY watchdog on Gemini CLI hook events."""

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
    "before-tool": "BeforeTool",
    "after-tool": "AfterTool",
    "before-model": "BeforeModel",
}
TOOLS = {
    "list_directory": "read_file",
    "glob": "read_file",
    "grep_search": "read_file",
    "search_file_content": "read_file",
    "replace": "replace_file_content",
    "edit": "edit_file",
}
FAILURE = re.compile(
    r"^[ \t]*(?:\w*error\b|fatal\b|failed\b|command failed\b|"
    r"(?:(?:command|process) )?exit(?:ed with)? (?:code|status):?\s*[1-9]\d*\b)",
    re.I | re.M,
)


def response_error(response):
    error = response.get("error") or response.get("errorMessage")
    if error:
        return error
    display = response.get("returnDisplay")
    if response.get("status") == "error":
        return display or "tool failed"
    if response.get("status") == "success":
        return None
    if isinstance(display, str) and FAILURE.search(display):
        return display
    return None


def dispatch(data, command=None):
    if watchdog.is_disabled() or not isinstance(data, dict):
        return {}
    session = data.get("session_id")
    if not isinstance(session, str) or not session.strip():
        return {}
    event = EVENTS.get(command) if command else data.get("hook_event_name")
    payload = {"conversationId": session, "transcriptPath": data.get("transcript_path", "")}
    context = (watchdog.get_state_dir(), watchdog.get_mode(), time.time())

    if event in ("BeforeAgent", "BeforeModel"):
        # BeforeAgent marks a fresh prompt. A normal BeforeModel event has
        # no invocation counter, so defaulting it to zero would mute all nudges.
        invocation = data.get("invocation_num", data.get("invocationNum", 1))
        payload["invocationNum"] = 0 if event == "BeforeAgent" else invocation
        result = watchdog.handle_pre_invocation(payload, *context)
        if result.get("injectSteps"):
            return {"systemMessage": result["injectSteps"][0]["systemMessage"]["systemMessage"]}
        return {}

    tool, args = data.get("tool_name"), data.get("tool_input")
    if not isinstance(tool, str) or not tool.strip() or not isinstance(args, dict):
        return {}
    payload["toolCall"] = {"name": TOOLS.get(tool, tool), "args": args}
    if event == "BeforeTool":
        return watchdog.handle_pre_tool(payload, *context)
    if event == "AfterTool" and isinstance(data.get("tool_response"), dict):
        payload["error"] = response_error(data["tool_response"])
        watchdog.handle_post_tool(payload, *context)
    return {}


if __name__ == "__main__":
    try:
        output = dispatch(json.load(sys.stdin), sys.argv[1] if len(sys.argv) > 1 else None)
    except Exception:
        # An invalid event or inaccessible state must not interrupt Gemini CLI.
        output = {}
    print(json.dumps(output))
