"""Run logs don't pile up on the phone or PC: older than LOG_KEEP_DAYS are deleted at the next run."""
import os
import time

from catalog import settings


def test_old_logs_go_new_ones_and_other_files_stay(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "LOGS", tmp_path)
    now = time.time()
    day = 86400

    def make(name, age_days):
        p = tmp_path / name
        p.write_text("x")
        os.utime(p, (now - age_days * day, now - age_days * day))

    make("phone-run-20261101-010101.log", 40)
    make("run-20261203.log", 15)
    make("run-20261210.log", 8)
    make("scheduled.log", 1)
    make("notes.txt", 90)
    assert settings.prune_old_logs(now) == ["phone-run-20261101-010101.log", "run-20261203.log"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["notes.txt", "run-20261210.log", "scheduled.log"]
