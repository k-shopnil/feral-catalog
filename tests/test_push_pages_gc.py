"""The PC publisher keeps only the current publish in site/.git (old snapshots must not pile up on disk)."""
import subprocess

from catalog import publish


def _run(*a, cwd=None):
    return subprocess.run(list(a), cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def test_push_pages_drops_old_publishes_from_local_git(tmp_path, monkeypatch):
    remote = tmp_path / "remote.git"
    _run("git", "init", "-q", "--bare", str(remote))
    site = tmp_path / "site"
    site.mkdir()
    monkeypatch.setattr(publish, "SITE", site)
    monkeypatch.setattr(publish, "PAGES_REPO", str(remote))
    for k, v in (("user.name", "t"), ("user.email", "t@t")):
        monkeypatch.setenv("GIT_AUTHOR_NAME" if k == "user.name" else "GIT_AUTHOR_EMAIL", v)
        monkeypatch.setenv("GIT_COMMITTER_NAME" if k == "user.name" else "GIT_COMMITTER_EMAIL", v)
    (site / "snapshot").mkdir()
    old = site / "snapshot" / "1.ndjson.gz"
    old.write_bytes(b"old snapshot " * 1000)
    assert publish.push_pages()
    old_blob = _run("git", "hash-object", str(old))
    old.unlink()                                   # pruned before the next publish
    (site / "snapshot" / "2.ndjson.gz").write_bytes(b"new snapshot " * 1000)
    assert publish.push_pages()
    gone = subprocess.run(["git", "-C", str(site), "cat-file", "-e", old_blob], capture_output=True)
    assert gone.returncode != 0, "old publish still stored in site/.git"
    assert _run("git", "-C", str(site), "rev-list", "--all", "--count") == "1"
    assert _run("git", "-C", str(remote), "rev-list", "--count", "gh-pages") == "1"
