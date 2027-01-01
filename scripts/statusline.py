#!/usr/bin/env python3
"""AGY CLI statusLine renderer for agy-anti-drift.

Reads AGY statusLine JSON from stdin, inspects the active session's watchdog
state plus the tail (last 64 KB) of the latest ~/.gemini/antigravity-cli/log/cli-*.log
for streamGenerateContent EOF / retry attempts / DEADLINE_EXCEEDED within the
last 120s, and emits a compact 1-line terminal status.

Always exits 0 so AGY CLI never disables the statusLine on transient errors.
"""

import json
import os
import re
import sys
import time

DEFAULT_STATE_DIR = os.path.join(
    os.path.expanduser("~"), ".gemini", "config", "plugins", "agy-anti-drift", "data"
)
DEFAULT_LOG_DIR = os.path.join(os.path.expanduser("~"), ".gemini", "antigravity-cli", "log")
LOG_TAIL_BYTES = 65536
DEFAULT_LOG_WINDOW_SEC = 120.0

SAFE_ID_RE = re.compile(r"[^A-Za-z0-9._-]+")
GLOG_TS_RE = re.compile(r"^[IWEF](\d{2})(\d{2})\s+(\d{2}):(\d{2}):(\d{2})")
GO_STD_TS_RE = re.compile(r"^(\d{4})/(\d{2})/(\d{2})\s+(\d{2}):(\d{2}):(\d{2})")
ISO_TS_RE = re.compile(r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)")

ATTEMPT_RE = re.compile(r"\battempt\s+([2-9]|[1-9]\d+)\b", re.IGNORECASE)
STREAM_EOF_RE = re.compile(
    r"(?:streamGenerateContent[^\n]*\bEOF\b|stream reading error:[^\n]*EOF)",
    re.IGNORECASE,
)
DEADLINE_RE = re.compile(
    r"(?:\bDEADLINE_EXCEEDED\b|context deadline exceeded|stream idle timeout)",
    re.IGNORECASE,
)


def _env_float(name, default):
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(1.0, float(raw))
    except ValueError:
        return default


def _env_int(name, default):
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


def get_state_dir():
    override = os.environ.get("AGY_ANTI_DRIFT_STATE_DIR", "").strip()
    if override:
        return os.path.expanduser(override)
    plugin_data = os.environ.get("PLUGIN_DATA", "").strip()
    if plugin_data:
        return os.path.expanduser(plugin_data)
    return DEFAULT_STATE_DIR


def get_log_dir():
    override = os.environ.get("AGY_ANTI_DRIFT_LOG_DIR", "").strip()
    if override:
        return os.path.expanduser(override)
    return DEFAULT_LOG_DIR


def sanitize_conv_id(conv_id):
    text = str(conv_id or "").strip()
    if not text:
        return ""
    cleaned = SAFE_ID_RE.sub("_", text).strip("._")
    return cleaned[:128]


def format_duration(seconds):
    secs = max(0, int(round(seconds)))
    if secs < 60:
        return f"{secs}s"
    mins, rem = divmod(secs, 60)
    if mins < 60:
        return f"{mins}m{rem:02d}s"
    hours, rem_m = divmod(mins, 60)
    return f"{hours}h{rem_m:02d}m"


def load_session_state(state_dir, conv_id):
    if not conv_id:
        return {}
    spath = os.path.join(state_dir, "sessions", f"{sanitize_conv_id(conv_id)}.json")
    if not os.path.isfile(spath):
        return {}
    try:
        with open(spath, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _parse_log_line_ts(line, now_lt):
    m = GLOG_TS_RE.match(line)
    if m:
        month, day, hour, minute, second = (int(x) for x in m.groups())
        year = now_lt.tm_year
        try:
            ts = time.mktime((year, month, day, hour, minute, second, 0, 0, -1))
        except (OverflowError, ValueError):
            return None
        now_ts = time.mktime(now_lt)
        delta = ts - now_ts
        if delta > 86400:
            try:
                ts = time.mktime((year - 1, month, day, hour, minute, second, 0, 0, -1))
            except (OverflowError, ValueError):
                return None
        elif delta < -31000000:
            try:
                ts = time.mktime((year + 1, month, day, hour, minute, second, 0, 0, -1))
            except (OverflowError, ValueError):
                return None
        return ts

    m = GO_STD_TS_RE.match(line)
    if m:
        year, month, day, hour, minute, second = (int(x) for x in m.groups())
        try:
            return time.mktime((year, month, day, hour, minute, second, 0, 0, -1))
        except (OverflowError, ValueError):
            return None

    m = ISO_TS_RE.search(line)
    if m:
        import datetime

        s = m.group(1)
        try:
            iso = s[:-1] + "+00:00" if s.endswith("Z") else s
            return datetime.datetime.fromisoformat(iso).timestamp()
        except ValueError:
            return None

    return None


def inspect_latest_cli_log(log_dir, now, window_sec):
    """Scan tail (64 KB) of latest cli-*.log for recent SSE EOF / retry / deadline errors."""
    stats = {"eof_count": 0, "max_attempt": 0, "deadline_count": 0}
    if not os.path.isdir(log_dir):
        return stats

    latest = None
    latest_mtime = -1.0
    try:
        for name in os.listdir(log_dir):
            if not (name.startswith("cli-") and name.endswith(".log")):
                continue
            fp = os.path.join(log_dir, name)
            try:
                st = os.stat(fp)
            except OSError:
                continue
            if st.st_mtime > latest_mtime:
                latest_mtime = st.st_mtime
                latest = fp
    except OSError:
        return stats

    if latest is None or (now - latest_mtime) > max(window_sec * 3, 600.0):
        return stats

    try:
        size = os.stat(latest).st_size
        with open(latest, "rb") as fh:
            if size > LOG_TAIL_BYTES:
                fh.seek(size - LOG_TAIL_BYTES)
                chunk = fh.read().decode("utf-8", errors="ignore")
                nl = chunk.find("\n")
                if nl != -1:
                    chunk = chunk[nl + 1 :]
            else:
                chunk = fh.read().decode("utf-8", errors="ignore")
    except OSError:
        return stats

    now_lt = time.localtime(now)
    file_is_recent = (now - latest_mtime) <= window_sec

    for line in chunk.splitlines():
        if not line:
            continue
        is_eof = bool(STREAM_EOF_RE.search(line))
        m_att = ATTEMPT_RE.search(line)
        is_deadline = bool(DEADLINE_RE.search(line))
        if not (is_eof or m_att or is_deadline):
            continue

        line_ts = _parse_log_line_ts(line, now_lt)
        if line_ts is not None:
            age = now - line_ts
            if age < -5.0 or age > window_sec:
                continue
        elif not file_is_recent:
            continue

        if is_eof:
            stats["eof_count"] += 1
        if m_att:
            att_num = int(m_att.group(1))
            if att_num > stats["max_attempt"]:
                stats["max_attempt"] = att_num
        if is_deadline:
            stats["deadline_count"] += 1

    return stats


def _silent_warning(tools, silent_sec, soft_silent_sec, soft_tools):
    return tools >= 2 and (silent_sec >= min(60.0, soft_silent_sec) or tools >= soft_tools)


def format_osc94(state, progress=0):
    return f"\x1b]9;4;{state};{progress}\x07"


def select_osc94_state(log_stats, session, silent_sec, soft_silent_sec, soft_tools):
    blocked = int(session.get("hard_trips", 0)) > 0 and int(session.get("consecutive_err_count", 0)) > 0
    if blocked or log_stats["deadline_count"] or max(log_stats["max_attempt"], log_stats["eof_count"]) >= 2:
        return 2, 100
    tools = int(session.get("tools_since_visible", 0))
    if log_stats["eof_count"] or _silent_warning(tools, silent_sec, soft_silent_sec, soft_tools):
        return 3, 0
    return 0, 0


def _emit_osc94(sequence):
    target = os.environ.get("AGY_ANTI_DRIFT_OSC94_TARGET", "stderr").strip().lower()
    if target == "tty":
        fd = os.open("/dev/tty", os.O_WRONLY | os.O_NONBLOCK)
        with os.fdopen(fd, "w", encoding="ascii") as tty:
            tty.write(sequence)
    elif target == "stdout":
        sys.stdout.write(sequence)
    else:
        sys.stderr.write(sequence)


def _notifier_command():
    import shlex
    import shutil

    override = os.environ.get("AGY_ANTI_DRIFT_NOTIFY_CMD", "").strip()
    if override:
        return shlex.split(override)

    # Keep session IDs, paths and raw log text out of notifications.
    message = "Repeated retries or a deadline exceeded. Check the status line."
    if sys.platform == "darwin" and shutil.which("osascript"):
        return ["osascript", "-e", f'display notification "{message}" with title "AGY anti-drift"']
    if sys.platform.startswith("linux") and shutil.which("notify-send"):
        return ["notify-send", "AGY anti-drift", message]
    return []


def _maybe_notify(log_stats, state_dir, now):
    threshold = _env_int("AGY_ANTI_DRIFT_NOTIFY_EOF_ATTEMPT", 3)
    if not log_stats["deadline_count"] and max(log_stats["max_attempt"], log_stats["eof_count"]) < threshold:
        return

    import subprocess
    import tempfile

    cooldown = _env_float("AGY_ANTI_DRIFT_NOTIFY_COOLDOWN_SEC", 300.0)
    os.makedirs(state_dir, mode=0o700, exist_ok=True)
    path = os.path.join(state_dir, "statusline_notify.json")
    # Lock a stable file, not the timestamp file that atomic replacement swaps out.
    with open(path + ".lock", "ab") as lock:
        if os.name == "posix":
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        elif os.name == "nt":
            import msvcrt

            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)

        try:
            with open(path, encoding="utf-8") as fh:
                last = float(json.load(fh)["last_notified"])
            if 0 <= now - last < cooldown:
                return
        except (FileNotFoundError, KeyError, TypeError, ValueError):
            pass

        command = _notifier_command()
        if not command:
            return
        subprocess.run(
            command, check=True, timeout=2, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        fd, tmp = tempfile.mkstemp(dir=state_dir, prefix=".notify-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"last_notified": now}, fh)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)


def render_statusline(payload, now):
    if os.environ.get("AGY_ANTI_DRIFT_OFF", "").strip().lower() in {"1", "true", "yes"}:
        return "anti-drift: off"

    mode = os.environ.get("AGY_ANTI_DRIFT_MODE", "enforce").strip().lower()
    state_dir = get_state_dir()
    log_dir = get_log_dir()
    log_window = _env_float("AGY_DRIFT_LOG_WINDOW_SEC", DEFAULT_LOG_WINDOW_SEC)
    soft_tools = _env_int("AGY_DRIFT_SOFT_TOOLS", 8)
    soft_silent_sec = _env_float("AGY_DRIFT_SOFT_SILENT_SEC", 150.0)

    conv_id = str(payload.get("conversation_id") or payload.get("session_id") or "")
    session = load_session_state(state_dir, conv_id)
    log_stats = inspect_latest_cli_log(log_dir, now, log_window)

    tool_count = int(session.get("tool_count", 0))
    tools_since_visible = int(session.get("tools_since_visible", 0))
    last_visible_ts = float(session.get("last_visible_ts") or 0.0)
    silent_sec = max(0.0, now - last_visible_ts) if (last_visible_ts > 0 and tools_since_visible > 0) else 0.0
    consec_errs = int(session.get("consecutive_err_count", 0))
    hard_trips = int(session.get("hard_trips", 0))

    alerts = []

    if log_stats["max_attempt"] >= 2 and log_stats["eof_count"] > 0:
        alerts.append(f"EOF retry #{log_stats['max_attempt']}")
    elif log_stats["eof_count"] > 0:
        alerts.append(f"EOF×{log_stats['eof_count']}" if log_stats["eof_count"] > 1 else "EOF")
    elif log_stats["max_attempt"] >= 2:
        alerts.append(f"retry #{log_stats['max_attempt']}")

    if log_stats["deadline_count"] > 0:
        alerts.append(
            f"DEADLINE×{log_stats['deadline_count']}"
            if log_stats["deadline_count"] > 1
            else "DEADLINE_EXCEEDED"
        )

    if hard_trips > 0 and (tools_since_visible > 0 or consec_errs > 0):
        alerts.append(f"blocked:{hard_trips}")
    if consec_errs >= 2:
        alerts.append(f"errs:{consec_errs}")

    if _silent_warning(tools_since_visible, silent_sec, soft_silent_sec, soft_tools):
        alerts.append(f"silent {format_duration(silent_sec)}")

    ctx = payload.get("context_window")
    used_pct = ctx.get("used_percentage") if isinstance(ctx, dict) else None
    if payload.get("exceeds_200k_tokens") or (isinstance(used_pct, (int, float)) and used_pct >= 80.0):
        if isinstance(used_pct, (int, float)):
            alerts.append(f"ctx:{used_pct:.0f}%")
        else:
            alerts.append("ctx:>200k")

    info = []
    subagents = payload.get("subagents")
    if isinstance(subagents, list):
        running_subs = sum(
            1 for item in subagents if isinstance(item, dict) and str(item.get("status", "running")).lower() == "running"
        )
        if running_subs > 0:
            info.append(f"subagents:{running_subs}")

    task_count = payload.get("task_count")
    if isinstance(task_count, int) and task_count > 0:
        info.append(f"tasks:{task_count}")

    if mode == "shadow":
        info.append("shadow")

    if alerts:
        line = "anti-drift: ⚠ " + " | ".join(alerts + info)
    else:
        line = f"anti-drift: ok ({tool_count} tools)"
        if info:
            line += " | " + " | ".join(info)

    term_width = payload.get("terminal_width")
    if isinstance(term_width, int) and term_width > 20 and len(line) > term_width:
        line = line[: term_width - 1] + "…"

    # Each optional output can fail independently of the normal status text.
    if os.environ.get("AGY_ANTI_DRIFT_OSC94") == "1":
        try:
            state = select_osc94_state(log_stats, session, silent_sec, soft_silent_sec, soft_tools)
            _emit_osc94(format_osc94(*state))
        except Exception:
            pass
    if os.environ.get("AGY_ANTI_DRIFT_NOTIFY") == "1":
        try:
            _maybe_notify(log_stats, state_dir, now)
        except Exception:
            pass
    return line


def main():
    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw and raw.strip() else {}
        if not isinstance(payload, dict):
            payload = {}
        line = render_statusline(payload, time.time())
        line = " ".join(line.splitlines()).strip()
        sys.stdout.write(line + "\n")
    except Exception:
        sys.stdout.write("anti-drift: ok\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
