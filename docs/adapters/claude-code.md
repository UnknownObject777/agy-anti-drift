# Claude Code hooks

The adapter uses the same state directory, mode and thresholds as the AGY watchdog. It runs locally with Python 3.10 or newer. No change to the native AGY hooks is needed.

For a POSIX shell with this checkout as the project root, merge these entries into `.claude/settings.json`. If the checkout is elsewhere, change the four script paths to point at it. Keep the adjacent `scripts/watchdog.py` in place.

```json
{
  "hooks": {
    "PreToolUse": [
      { "hooks": [{ "type": "command", "command": "python3 \"$CLAUDE_PROJECT_DIR/scripts/adapters/claude_code.py\"" }] }
    ],
    "PostToolUse": [
      { "hooks": [{ "type": "command", "command": "python3 \"$CLAUDE_PROJECT_DIR/scripts/adapters/claude_code.py\"" }] }
    ],
    "PostToolUseFailure": [
      { "hooks": [{ "type": "command", "command": "python3 \"$CLAUDE_PROJECT_DIR/scripts/adapters/claude_code.py\"" }] }
    ],
    "UserPromptSubmit": [
      { "hooks": [{ "type": "command", "command": "python3 \"$CLAUDE_PROJECT_DIR/scripts/adapters/claude_code.py\"" }] }
    ]
  }
}
```

The adapter reads [Claude Code's hook event](https://code.claude.com/docs/en/hooks) from stdin. A new prompt resets the silence counter. Both completed and failed tool calls feed the same loop history, and a reminder can appear as additional context. A repeated call can be denied before execution. Read, Glob, Grep and AskUserQuestion remain available.

To observe without intervening, set `AGY_ANTI_DRIFT_MODE=shadow` before starting Claude Code. Set `AGY_ANTI_DRIFT_OFF=1` to disable recording and responses.
