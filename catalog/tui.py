"""Terminal status bar, live run_status.json heartbeat, and `watch`/`status` monitor for feral-catalog."""
from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import shutil
import sys
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from . import settings

STAGES = ("handoff", "sync", "crawl", "process", "match", "enrich", "publish", "push", "upload")

_PROGRESS_PATTERNS = (
    (re.compile(r"^listed (\d+) dirs \((\d+) pending\)"), "crawl", "dirs",
     lambda a, b: (a, a + b, f"listed {a}/{a + b} dirs")),
    (re.compile(r"^matched (\d+)/(\d+)"), "match", "works",
     lambda a, b: (a, b, f"matched {a}/{b}")),
    (re.compile(r"^details (\d+)/(\d+)"), "enrich", "titles",
     lambda a, b: (a, b, f"details {a}/{b}")),
    (re.compile(r"^seasons (\d+)/(\d+)"), "enrich", "seasons",
     lambda a, b: (a, b, f"seasons {a}/{b}")),
    (re.compile(r"^drive: downloaded (\d+)/(\d+) KB"), "handoff", "KB",
     lambda a, b: (a, b, f"downloaded {a}/{b} KB")),
    (re.compile(r"^drive: uploaded (\d+)/(\d+) KB"), "upload", "KB",
     lambda a, b: (a, b, f"uploaded {a}/{b} KB")),
)

_STAGE_HINTS = (
    (re.compile(r"^drive: (?:lock taken|pulling|local state|no state|removing abandoned)"), "handoff"),
    (re.compile(r"^sync:"), "sync"),
    (re.compile(r"^crawl [^:]+:"), "crawl"),
    (re.compile(r"^process:"), "process"),
    (re.compile(r"^match:"), "match"),
    (re.compile(r"^enrich:"), "enrich"),
    (re.compile(r"^publish:"), "publish"),
    (re.compile(r"^pushed site"), "push"),
    (re.compile(r"^drive: state generation"), "upload"),
)

_LOG_LINE_RX = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+\s+\w+\s+([^:]+):\s*(.*)$")


def status_path() -> Path:
    return settings.DATA / "run_status.json"


def _init_ansi() -> bool:
    try:
        import colorama
        colorama.just_fix_windows_console()
        return True
    except Exception:
        return sys.platform != "win32" or bool(os.environ.get("WT_SESSION") or os.environ.get("TERM"))


def _pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        k32 = ctypes.windll.kernel32
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if k32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == STILL_ACTIVE
            return True
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def fmt_duration(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "--:--"
    s = int(round(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"


def render_bar(done: int, total: int, width: int = 24, pulse_idx: int = 0) -> str:
    if total > 0:
        frac = max(0.0, min(1.0, done / total))
        fill = int(round(frac * width))
        return f"[{'#' * fill}{'-' * (width - fill)}]" if not _supports_utf8() else (
            f"[{'█' * fill}{'░' * (width - fill)}]"
        )
    # indeterminate pulse
    pos = pulse_idx % max(1, width - 3)
    chars = ["░" if _supports_utf8() else "-"] * width
    for i in range(pos, min(width, pos + 3)):
        chars[i] = "█" if _supports_utf8() else "#"
    return "[" + "".join(chars) + "]"


def _supports_utf8() -> bool:
    enc = (getattr(sys.stdout, "encoding", None) or getattr(sys.stderr, "encoding", None) or "").lower()
    return "utf" in enc


def parse_progress_line(msg: str) -> tuple[str, int | None, int | None, str, str] | None:
    """Return (stage, done, total, unit, detail) for known log messages, else None."""
    for rx, stage, unit, conv in _PROGRESS_PATTERNS:
        m = rx.match(msg)
        if m:
            done, total, detail = conv(int(m.group(1)), int(m.group(2)))
            return stage, done, total, unit, detail
    for rx, stage in _STAGE_HINTS:
        if rx.match(msg):
            return stage, None, None, "", msg[:80]
    return None


class _TuiStreamHandler(logging.Handler):
    """Wraps terminal logging so log lines print cleanly above a sticky status footer."""

    def __init__(self, tracker: StatusTracker, stream=None):
        super().__init__()
        self.tracker = tracker
        self.stream = stream or sys.stderr

    def emit(self, record):
        try:
            msg = self.format(record)
            self.tracker.write_log_line(msg, self.stream)
        except Exception:  # noqa: BLE001
            self.handleError(record)


class StatusTracker(logging.Handler):
    """Tracks pipeline stages & progress, writes data/run_status.json, and renders an optional TTY footer."""

    def __init__(self, command: str, budget_end: float | None = None, tty: bool | None = None):
        super().__init__(logging.INFO)
        self.command = command
        self.pid = os.getpid()
        self.started_at = time.time()
        self.budget_end = budget_end
        self.tty = sys.stderr.isatty() if tty is None else tty
        self.ansi = _init_ansi() if self.tty else False
        self.stage = STAGES[0]
        self.stages: dict[str, str] = {s: "pending" for s in STAGES}
        self.done = 0
        self.total = 0
        self.unit = ""
        self.detail = f"starting {command}"
        self.stage_started_at = self.started_at
        self.progress_started_at = self.started_at
        self.progress_start_done = 0
        self.recent_logs: deque[str] = deque(maxlen=8)
        self.finished_at: float | None = None
        self.ok: bool | None = None
        self._last_write = 0.0
        self._last_draw = 0.0
        self._footer_lines = 0
        self._pulse = 0
        self._wrapped_handler: logging.Handler | None = None
        self._root_logger: logging.Logger | None = None

    def attach(self) -> StatusTracker:
        root = logging.getLogger()
        self._root_logger = root
        root.addHandler(self)
        if self.tty:
            for h in list(root.handlers):
                if type(h) is logging.StreamHandler:
                    tui_h = _TuiStreamHandler(self, h.stream)
                    tui_h.setLevel(h.level)
                    tui_h.setFormatter(h.formatter)
                    root.removeHandler(h)
                    root.addHandler(tui_h)
                    self._wrapped_handler = h
                    self._tui_handler = tui_h
                    break
        self._flush_status(force=True)
        self._draw_footer(force=True)
        return self

    def detach(self, ok: bool = True) -> None:
        self.finished_at = time.time()
        self.ok = ok
        self._clear_footer()
        self._flush_status(force=True)
        if self._root_logger is not None:
            self._root_logger.removeHandler(self)
            if self._wrapped_handler is not None:
                tui_h = getattr(self, "_tui_handler", None)
                if tui_h is not None:
                    self._root_logger.removeHandler(tui_h)
                self._root_logger.addHandler(self._wrapped_handler)
                self._wrapped_handler = None

    def on_stage(self, stage: str, state: str, detail: dict | None = None) -> None:
        now = time.time()
        if stage in self.stages:
            if state == "start":
                for s in STAGES:
                    if s == stage:
                        break
                    if self.stages[s] == "running":
                        self.stages[s] = "done"
                self.stages[stage] = "running"
                self.stage = stage
                self.stage_started_at = now
                self.done = 0
                self.total = 0
                self.unit = ""
                self.detail = f"{stage}..."
            elif state in ("done", "failed", "skipped"):
                self.stages[stage] = state
                if detail:
                    self.detail = _compact_detail(stage, detail)
        self._flush_status(force=True)
        self._draw_footer(force=True)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = record.getMessage()
            ts = time.strftime("%H:%M:%S")
            self.recent_logs.append(f"{ts} {record.levelname} {record.name}: {msg}"[:160])
            parsed = parse_progress_line(msg)
            if parsed is not None:
                stage, done, total, unit, detail = parsed
                now = time.time()
                if stage != self.stage and stage in self.stages:
                    for s in STAGES:
                        if s == stage:
                            break
                        if self.stages[s] in ("pending", "running"):
                            self.stages[s] = "done"
                    self.stages[stage] = "running"
                    self.stage = stage
                    self.stage_started_at = now
                    self.done = 0
                    self.total = 0
                if done is not None and total is not None:
                    if total != self.total or unit != self.unit or done < self.done:
                        self.progress_started_at = now
                        self.progress_start_done = done
                    self.done, self.total, self.unit = done, total, unit
                self.detail = detail
                self._flush_status(force=done is not None and (done == total or self.progress_start_done == done))
            else:
                self._flush_status(force=False)
            self._draw_footer(force=False)
        except Exception:  # noqa: BLE001
            pass

    def snapshot(self) -> dict:
        return {
            "pid": self.pid,
            "command": self.command,
            "started_at": self.started_at,
            "updated_at": time.time(),
            "finished_at": self.finished_at,
            "ok": self.ok,
            "budget_end": self.budget_end,
            "stage": self.stage,
            "stage_started_at": self.stage_started_at,
            "progress_started_at": self.progress_started_at,
            "progress_start_done": self.progress_start_done,
            "stages": dict(self.stages),
            "done": self.done,
            "total": self.total,
            "unit": self.unit,
            "detail": self.detail,
            "recent_logs": list(self.recent_logs),
        }

    def _flush_status(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._last_write < 0.25:
            return
        self._last_write = now
        p = status_path()
        tmp = p.with_suffix(".tmp")
        try:
            tmp.write_text(json.dumps(self.snapshot(), ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, p)
        except OSError:
            pass

    def _footer_text(self) -> list[str]:
        cols = max(50, shutil.get_terminal_size((100, 24)).columns - 1)
        now = time.time()
        elapsed = fmt_duration(now - self.started_at)
        eta = _eta_seconds(self.done, self.total, self.progress_start_done, self.progress_started_at, now)
        pct = f"{(100.0 * self.done / self.total):5.1f}%" if self.total > 0 else "  ... "
        bar = render_bar(self.done, self.total, width=22, pulse_idx=self._pulse)
        self._pulse += 1
        eta_str = f" | ETA {fmt_duration(eta)}" if eta is not None else ""
        budget_str = f" | budget {fmt_duration(max(0.0, self.budget_end - now))}" if self.budget_end else ""
        line1 = f"{bar} {pct} | {self.stage}: {self.detail} | {elapsed}{eta_str}{budget_str}"
        line2 = _stage_pills(self.stages)
        return [line1[:cols], line2[:cols]]

    def _clear_footer(self, stream=None) -> None:
        if not self.tty or not self.ansi or self._footer_lines == 0:
            return
        s = stream or sys.stderr
        if self._footer_lines > 1:
            s.write(f"\x1b[{self._footer_lines - 1}A")
        for i in range(self._footer_lines):
            s.write("\r\x1b[2K")
            if i < self._footer_lines - 1:
                s.write("\x1b[1B")
        if self._footer_lines > 1:
            s.write(f"\x1b[{self._footer_lines - 1}A")
        s.write("\r")
        s.flush()
        self._footer_lines = 0

    def _draw_footer(self, force: bool = False, stream=None) -> None:
        if not self.tty or not self.ansi:
            return
        now = time.time()
        if not force and now - self._last_draw < 0.2:
            return
        self._last_draw = now
        s = stream or sys.stderr
        self._clear_footer(s)
        lines = self._footer_text()
        s.write("\n".join(lines))
        s.flush()
        self._footer_lines = len(lines)

    def write_log_line(self, line: str, stream=None) -> None:
        s = stream or sys.stderr
        self._clear_footer(s)
        s.write(line + "\n")
        s.flush()
        self._draw_footer(force=True, stream=s)


def _compact_detail(stage: str, detail: dict) -> str:
    if "error" in detail:
        return str(detail["error"])[:80]
    if stage == "sync":
        return f"v{detail.get('published_version') or '?'}"
    if stage == "crawl":
        return f"listed {detail.get('listed', 0)} dirs (+{detail.get('new_files', 0)} files)"
    if stage == "process":
        return f"parsed {detail.get('files', 0)} videos"
    if stage == "match":
        return f"matched {detail.get('works', 0)} works"
    if stage == "enrich":
        return f"titles {detail.get('titles', 0)}, seasons {detail.get('seasons', 0)}"
    if stage == "publish":
        return f"v{detail.get('version', '?')} ({detail.get('changes', 0)} changes)"
    if stage == "upload":
        return f"gen {detail.get('generation', '?')} (v{detail.get('catalog_version', '?')})"
    return ", ".join(f"{k}={v}" for k, v in list(detail.items())[:3])


def _stage_pills(stages: dict[str, str]) -> str:
    marks = {"done": "+", "running": ">", "failed": "!", "skipped": "-", "pending": "."}
    if _supports_utf8():
        marks = {"done": "✓", "running": "▶", "failed": "✗", "skipped": "–", "pending": "·"}
    return "  ".join(f"{marks.get(stages.get(s, 'pending'), '·')} {s}" for s in STAGES)


def _eta_seconds(done: int, total: int, start_done: int, start_at: float, now: float) -> float | None:
    if total <= 0 or done <= start_done or done >= total:
        return None
    elapsed = now - start_at
    if elapsed < 2.0:
        return None
    rate = (done - start_done) / elapsed
    if rate <= 0:
        return None
    return (total - done) / rate


# ------------------------------------------------------------------------------------------------ watcher / log fallback

def parse_scheduled_log_tail(lines: list[str], running: bool = True, now: float | None = None) -> dict:
    """Reconstruct a status dict from scheduled.log when a background run predates run_status.json."""
    now = now or time.time()
    # Find start of latest run block
    start_idx = 0
    for i, raw in enumerate(lines):
        if "run done in " in raw and i + 1 < len(lines):
            start_idx = i + 1
        elif "drive: lock taken by" in raw:
            start_idx = i - 1 if i > 0 and "abandoned" in lines[i - 1] else i
    block = lines[start_idx:]

    stages = {s: "pending" for s in STAGES}
    cur_stage = "handoff"
    done = 0
    total = 0
    unit = ""
    detail = "running..."
    started_at: float | None = None
    updated_at = now
    finished_at: float | None = None
    progress_started_at = now
    progress_start_done = 0
    recent: list[str] = []

    for raw in block:
        s = raw.strip()
        if not s:
            continue
        m_ts = _LOG_LINE_RX.match(s)
        ts_epoch = now
        msg = s
        if m_ts:
            try:
                ts_epoch = datetime.strptime(m_ts.group(1), "%Y-%m-%d %H:%M:%S").timestamp()
            except ValueError:
                pass
            if started_at is None:
                started_at = ts_epoch
            updated_at = ts_epoch
            msg = m_ts.group(3)
            recent.append(f"{m_ts.group(1)[11:]} {m_ts.group(2)}: {msg}"[:160])
        elif s.startswith(("2026-", "2027-")):
            recent.append(s[:160])

        parsed = parse_progress_line(msg)
        if parsed is not None:
            st, d, t, u, det = parsed
            if st != cur_stage:
                for name in STAGES:
                    if name == st:
                        break
                    if stages[name] in ("pending", "running"):
                        stages[name] = "done"
                stages[st] = "running"
                cur_stage = st
                done, total, unit = 0, 0, ""
            if d is not None and t is not None:
                if t != total or u != unit or d < done:
                    progress_started_at = ts_epoch
                    progress_start_done = d
                done, total, unit = d, t, u
            detail = det
        if msg.startswith("run done in "):
            for name in STAGES:
                if stages[name] in ("pending", "running"):
                    stages[name] = "done"
            finished_at = ts_epoch
            detail = msg

    if started_at is None:
        started_at = now
    if running and finished_at is None:
        stages[cur_stage] = "running"
    elif finished_at is not None:
        for name in STAGES:
            if stages[name] in ("pending", "running"):
                stages[name] = "done"

    return {
        "pid": None,
        "command": "scheduled run",
        "started_at": started_at,
        "updated_at": updated_at,
        "finished_at": finished_at,
        "ok": True if finished_at else None,
        "budget_end": started_at + 20 * 60,
        "stage": cur_stage,
        "progress_started_at": progress_started_at,
        "progress_start_done": progress_start_done,
        "stages": stages,
        "done": done,
        "total": total,
        "unit": unit,
        "detail": detail,
        "recent_logs": recent[-8:],
        "source": "scheduled.log",
    }


def _tail_lines(path: Path, max_bytes: int = 128_000) -> list[str]:
    if not path.exists():
        return []
    size = path.stat().st_size
    with open(path, "rb") as f:
        if size > max_bytes:
            seek_pos = size - max_bytes
            seek_pos -= seek_pos % 2  # keep UTF-16LE code-unit alignment when tailing scheduled.log
            f.seek(seek_pos)
            raw = f.read()
        else:
            raw = f.read()
    # PowerShell *>> appends UTF-16LE with null high bytes; direct Python FileHandler writes UTF-8.
    is_utf16 = raw.startswith((b"\xff\xfe", b"\xfe\xff")) or raw[:200].count(b"\x00") > 10
    enc = "utf-16-le" if is_utf16 else "utf-8"
    text = raw.decode(enc, errors="replace").lstrip("\ufeff")
    lines = text.splitlines()
    return lines[1:] if size > max_bytes and len(lines) > 1 else lines


def read_live_status() -> tuple[dict | None, bool]:
    """Return (status_dict, is_active_now) from run_status.json or live scheduled.log fallback."""
    p = status_path()
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            alive = data.get("finished_at") is None and _pid_alive(data.get("pid"))
            if alive:
                data["source"] = "run_status.json"
                return data, True
        except Exception:  # noqa: BLE001
            pass

    # Fallback: check run.lock / scheduled.log (covers scheduled runs started before run_status.json existed)
    lock = settings.DATA / "run.lock"
    sched = settings.LOGS / "scheduled.log"
    lock_recent = lock.exists() and (time.time() - lock.stat().st_mtime) < 3600
    lines = _tail_lines(sched)
    if lines:
        parsed = parse_scheduled_log_tail(lines, running=lock_recent)
        is_active = lock_recent and parsed.get("finished_at") is None
        if is_active:
            lock_ctime = lock.stat().st_ctime
            if lock_ctime < (parsed.get("started_at") or lock_ctime):
                parsed["started_at"] = lock_ctime
                parsed["budget_end"] = lock_ctime + 20 * 60
            return parsed, True
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                data["source"] = "run_status.json"
                return data, False
            except Exception:  # noqa: BLE001
                pass
        return parsed, False

    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            data["source"] = "run_status.json"
            return data, False
        except Exception:  # noqa: BLE001
            pass
    return None, False


def format_status_screen(data: dict | None, active: bool, pulse_idx: int = 0) -> str:
    cols = max(60, shutil.get_terminal_size((96, 24)).columns - 1)
    sep = ("─" if _supports_utf8() else "-") * min(cols, 88)
    if data is None:
        return f"FERAL CATALOG MONITOR\n{sep}\nNo catalog runs recorded yet."

    now = time.time()
    end_t = now if active else (data.get("finished_at") or data.get("updated_at") or now)
    elapsed = fmt_duration(end_t - (data.get("started_at") or end_t))
    done = int(data.get("done") or 0)
    total = int(data.get("total") or 0)
    eta = _eta_seconds(done, total, int(data.get("progress_start_done") or 0),
                       float(data.get("progress_started_at") or now), now) if active else None
    rate_str = ""
    if active and total > 0 and done > int(data.get("progress_start_done") or 0):
        dt = max(1.0, now - float(data.get("progress_started_at") or now))
        rate = (done - int(data.get("progress_start_done") or 0)) / dt
        rate_str = f"  ({rate:.1f} {data.get('unit') or 'items'}/s)"

    state_tag = "RUNNING" if active else ("DONE" if data.get("ok") is not False else "FAILED")
    pid_str = f"PID {data['pid']}" if data.get("pid") else (data.get("source") or "log")
    budget_end = data.get("budget_end")
    budget_str = ""
    if active and budget_end:
        rem = budget_end - now
        budget_str = f" | budget {fmt_duration(rem)} left" if rem > 0 else f" | past budget +{fmt_duration(-rem)}"

    bar = render_bar(done, total, width=28, pulse_idx=pulse_idx)
    pct = f"{(100.0 * done / total):5.1f}%" if total > 0 else "  ... "
    count_str = f"  {done}/{total} {data.get('unit', '')}".rstrip() if total > 0 else ""
    eta_str = f"  |  ETA {fmt_duration(eta)}" if eta is not None else ""

    lines = [
        f"FERAL CATALOG MONITOR   [{state_tag}]   {data.get('command', 'run')} ({pid_str})",
        sep,
        f"Stages : {_stage_pills(data.get('stages') or {})}",
        f"Progress: {bar} {pct}{count_str}{rate_str}{eta_str}",
        f"Status : {data.get('stage', '?')} — {data.get('detail', '')}  (elapsed {elapsed}{budget_str})",
        sep,
        "Recent log lines:",
    ]
    for l in (data.get("recent_logs") or [])[-8:]:
        lines.append(f"  {l[:cols - 2]}")
    return "\n".join(lines)


def cmd_status() -> int:
    _init_ansi()
    data, active = read_live_status()
    print(format_status_screen(data, active))
    return 0


def cmd_watch(interval: float = 0.5) -> int:
    ansi = _init_ansi()
    pulse = 0
    try:
        while True:
            data, active = read_live_status()
            screen = format_status_screen(data, active, pulse_idx=pulse)
            pulse += 1
            if ansi:
                sys.stdout.write("\x1b[2J\x1b[H" + screen + "\n\n[Ctrl+C to exit]\n")
            else:
                os.system("cls" if os.name == "nt" else "clear")
                sys.stdout.write(screen + "\n\n[Ctrl+C to exit]\n")
            sys.stdout.flush()
            time.sleep(interval)
    except KeyboardInterrupt:
        print()
        return 0
