"""Tests for catalog/tui.py progress parsing, status tracking, and scheduled.log fallback."""
import json
import logging
import time

from catalog import settings, tui


def test_parse_progress_line_stages():
    assert tui.parse_progress_line("listed 200 dirs (1387 pending)") == (
        "crawl", 200, 1587, "dirs", "listed 200/1587 dirs"
    )
    assert tui.parse_progress_line("matched 40/120") == (
        "match", 40, 120, "works", "matched 40/120"
    )
    assert tui.parse_progress_line("details 800/4542") == (
        "enrich", 800, 4542, "titles", "details 800/4542"
    )
    assert tui.parse_progress_line("seasons 100/350") == (
        "enrich", 100, 350, "seasons", "seasons 100/350"
    )
    assert tui.parse_progress_line("drive: uploaded 8192/93173 KB") == (
        "upload", 8192, 93173, "KB", "uploaded 8192/93173 KB"
    )
    assert tui.parse_progress_line("publish: {'version': 159}")[0] == "publish"


def test_parse_scheduled_log_tail_extracts_active_enrich_progress():
    lines = [
        "2026-12-10 23:52:31,497 INFO catalog: run done in 2445.5s",
        "2026-12-11 00:11:48,000 INFO drive: drive: lock taken by HLMT-101",
        "2026-12-11 00:11:51,000 INFO catalog: sync: {'published_version': 159}",
        "2026-12-11 00:22:45,000 INFO catalog: crawl media: {'listed': 714}",
        "2026-12-11 00:22:56,000 INFO catalog: process: {'files': 1}",
        "2026-12-11 00:23:00,000 INFO catalog: match: {'works': 0}",
        "2026-12-11 00:23:29,000 INFO enrich: details 100/4542",
        "2026-12-11 00:24:49,000 INFO enrich: details 800/4542",
    ]
    st = tui.parse_scheduled_log_tail(lines, running=True, now=time.time())
    assert st["finished_at"] is None
    assert st["stage"] == "enrich"
    assert st["done"] == 800
    assert st["total"] == 4542
    assert st["stages"]["crawl"] == "done"
    assert st["stages"]["match"] == "done"
    assert st["stages"]["enrich"] == "running"
    assert st["stages"]["publish"] == "pending"


def test_status_tracker_writes_and_finishes_status_json(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DATA", tmp_path)
    tracker = tui.StatusTracker("run", tty=False).attach()
    try:
        tracker.on_stage("crawl", "start")
        record = logging.LogRecord(
            name="crawl", level=logging.INFO, pathname=__file__, lineno=1,
            msg="listed %d dirs (%d pending)", args=(200, 300), exc_info=None,
        )
        tracker.emit(record)
        snap = json.loads((tmp_path / "run_status.json").read_text(encoding="utf-8"))
        assert snap["stage"] == "crawl"
        assert snap["done"] == 200
        assert snap["total"] == 500
        assert snap["finished_at"] is None
    finally:
        tracker.detach(ok=True)

    done_snap = json.loads((tmp_path / "run_status.json").read_text(encoding="utf-8"))
    assert done_snap["finished_at"] is not None
    assert done_snap["ok"] is True


def test_format_status_screen_renders_bar_and_eta():
    now = time.time()
    screen = tui.format_status_screen(
        {
            "pid": 1234,
            "command": "run",
            "started_at": now - 120,
            "progress_started_at": now - 60,
            "progress_start_done": 100,
            "budget_end": now + 1080,
            "stage": "enrich",
            "stages": {"handoff": "done", "crawl": "done", "enrich": "running"},
            "done": 700,
            "total": 1300,
            "unit": "titles",
            "detail": "details 700/1300",
            "recent_logs": ["00:24:49 enrich: details 700/1300"],
        },
        active=True,
    )
    assert "RUNNING" in screen
    assert "53.8%" in screen
    assert "700/1300 titles" in screen
    assert "ETA" in screen
    assert "details 700/1300" in screen


def test_tail_lines_reads_utf16le_scheduled_log(tmp_path):
    log = tmp_path / "scheduled.log"
    content = "2026-12-11 00:24:49,450 INFO enrich: details 800/4542\n"
    log.write_bytes(b"\xff\xfe" + content.encode("utf-16-le"))
    lines = tui._tail_lines(log)
    assert lines == ["2026-12-11 00:24:49,450 INFO enrich: details 800/4542"]

