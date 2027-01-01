# Gemini CLI hooks

Use this example in `.gemini/settings.json` for a project that has this checkout at its root. Merge with any existing hooks. The commands assume a POSIX shell and Python 3.10 or newer. For a separate installation, point each command at the adapter in that checkout.

```json
{
  "hooks": {
    "BeforeAgent": [
      { "hooks": [{ "type": "command", "command": "python3 \"$GEMINI_PROJECT_DIR/scripts/adapters/gemini_cli.py\"" }] }
    ],
    "BeforeTool": [
      { "hooks": [{ "type": "command", "command": "python3 \"$GEMINI_PROJECT_DIR/scripts/adapters/gemini_cli.py\"" }] }
    ],
    "AfterTool": [
      { "hooks": [{ "type": "command", "command": "python3 \"$GEMINI_PROJECT_DIR/scripts/adapters/gemini_cli.py\"" }] }
    ],
    "BeforeModel": [
      { "hooks": [{ "type": "command", "command": "python3 \"$GEMINI_PROJECT_DIR/scripts/adapters/gemini_cli.py\"" }] }
    ]
  }
}
```

Each command reads one [Gemini CLI hook event](https://geminicli.com/docs/hooks/reference/) from stdin.

- `BeforeAgent` resets the silence timer at the start of a user turn. Register it even if you only want model reminders, since `BeforeModel` alone has no standard turn counter.
- `AfterTool` records a call. `BeforeTool` can deny a repeated call while leaving read and search tools available.
- `BeforeModel` displays a debounced reminder via `systemMessage`. It leaves the model request unchanged.

The adapter shares the watchdog's mode, thresholds and state directory. Set `AGY_ANTI_DRIFT_MODE=shadow` to record decisions silently or `AGY_ANTI_DRIFT_OFF=1` to stop recording.
