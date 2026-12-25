"""Read-only home-network file server for the "Exclusive/On Demand" source (config/sources.yaml, id: ondemand).

Offers only the Harry Potter series episodes found in FOLDER (directly, or in a "Harry ..." folder inside it) as an
Apache-style listing the crawler understands. Nothing else on the disk can be reached: a request is looked up in that
list by name, never turned into a path. A file still being copied is left out until it has been quiet for a minute and
nothing has it open for writing. Clients outside the home network are refused.

run-scheduled.ps1 starts it when it isn't running. Standard library only.
"""
from __future__ import annotations

import argparse
import ctypes
import html
import ipaddress
import re
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

FOLDER = Path("K:/Series & TV")
SHOW = "Harry Potter (2026)"                                    # folder name the indexer sees (matches TMDB by title + year)
IN_FOLDER = re.compile(r"^harry[ ._-]*po(tt|r?t)er", re.I)      # also the "Harry Porter" spelling of the drop folder
EPISODE = re.compile(r"^harry[ ._-]*potter.*s\d{1,2}[ ._-]?e\d{1,3}.*\.(mkv|mp4|srt)$", re.I)
TYPES = {".mkv": "video/x-matroska", ".mp4": "video/mp4", ".srt": "application/x-subrip"}
QUIET_S = 60
CHUNK = 1 << 20
AWAKE_S = 30 * 60
_last_play = 0.0


def is_complete(p: Path, now: float) -> bool:
    st = p.stat()
    if st.st_size == 0 or now - st.st_mtime < QUIET_S:
        return False
    try:
        with p.open("r+b"):   # refused by Windows while a copy or download holds the file; nothing is written
            return True
    except OSError:
        return False


def episodes(folder: Path = FOLDER, now: float | None = None) -> dict[str, Path]:
    now = now or time.time()
    found: dict[str, Path] = {}
    try:
        # the "Harry ..." folder first: a repaired copy there replaces a loose file of the same name
        places = sorted(d for d in folder.iterdir() if d.is_dir() and IN_FOLDER.match(d.name)) + [folder]
        for place in places:
            for p in sorted(place.iterdir() if place == folder else place.rglob("*")):
                if p.name not in found and EPISODE.match(p.name) and p.is_file() and is_complete(p, now):
                    found[p.name] = p
    except OSError:
        pass   # drive asleep or unplugged: what was readable
    return found


def listing(rows: list[tuple[str, str, str]]) -> bytes:
    body = "".join(f'<tr><td><a href="{html.escape(h)}">{html.escape(unquote(h))}</a></td><td align="right">{m}  </td>'
                   f'<td align="right">{s}</td></tr>\n' for h, m, s in rows)
    return f"<html><body><h1>Index of</h1><table>\n{body}</table></body></html>".encode()


def parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    """(first, last) byte of a single-range header; None = whole file; ValueError = can't be satisfied."""
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", header.strip()) if header else None
    if not m or m.groups() == ("", ""):
        return None
    a, b = m.groups()
    first, last = (max(0, size - int(b)), size - 1) if a == "" else (int(a), min(int(b), size - 1) if b else size - 1)
    if first >= size or first > last:
        raise ValueError(header)
    return first, last


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ondemand"
    sys_version = ""
    timeout = 60

    def do_HEAD(self): self.handle_get(False)
    def do_GET(self): self.handle_get(True)

    def reply(self, code: int, body: bytes = b"", send: bool = True, **headers):
        self.send_response(code)
        for k, v in headers.items():
            self.send_header(k.replace("_", "-"), v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if send:
            self.wfile.write(body)

    def handle_get(self, send: bool):
        global _last_play
        if ipaddress.ip_address(self.client_address[0]) not in self.server.allowed:
            return self.reply(403, send=send)
        parts = [unquote(x) for x in urlsplit(self.path).path.split("/") if x]
        if not parts:
            return self.reply(200, listing([("Shows/", "", "-")]), send, Content_Type="text/html; charset=utf-8")
        files = episodes(self.server.folder)
        if parts == ["Shows"]:
            rows = [(quote(SHOW) + "/", _stamp(max(p.stat().st_mtime for p in files.values())), "-")] if files else []
            return self.reply(200, listing(rows), send, Content_Type="text/html; charset=utf-8")
        if parts == ["Shows", SHOW]:
            rows = [(quote(n), _stamp(p.stat().st_mtime), f"{p.stat().st_size / 1024**2:.0f}M" if p.stat().st_size >= 1024**2
                     else f"{max(1, p.stat().st_size // 1024)}K") for n, p in files.items()]
            return self.reply(200, listing(rows), send, Content_Type="text/html; charset=utf-8")
        p = files.get(parts[2]) if len(parts) == 3 and parts[:2] == ["Shows", SHOW] else None
        if p is None:
            return self.reply(404, send=send)
        size = p.stat().st_size
        try:
            rng = parse_range(self.headers.get("Range"), size)
        except ValueError:
            return self.reply(416, send=send, Content_Range=f"bytes */{size}")
        first, last = rng or (0, size - 1)
        _last_play = time.time()
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", TYPES[p.suffix.lower()])
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(last - first + 1))
        if rng:
            self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
        self.end_headers()
        if not send:
            return
        left = last - first + 1
        with p.open("rb") as f:
            f.seek(first)
            while left > 0:
                data = f.read(min(CHUNK, left))
                if not data:
                    break
                try:
                    self.wfile.write(data)
                except OSError:   # the player closed the connection (seek, stop)
                    self.close_connection = True
                    return
                left -= len(data)
                _last_play = time.time()
        if left:
            self.close_connection = True

    def log_message(self, *_a):
        pass


def _stamp(t: float) -> str:
    return datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M")


def _keep_awake():
    """The PC doesn't go to sleep during an episode or within AWAKE_S of the last one."""
    while True:
        if time.time() - _last_play < AWAKE_S and sys.platform == "win32":
            ctypes.windll.kernel32.SetThreadExecutionState(0x1)   # ES_SYSTEM_REQUIRED: resets the idle timer once
        time.sleep(60)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False   # a second copy must fail to start, not share the port

    def __init__(self, addr, folder: Path = FOLDER, network: str | None = None):
        self.folder = folder
        self.allowed = ipaddress.ip_network(network or f"{addr[0]}/24", strict=False)
        super().__init__(addr, Handler)


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--bind", required=True)
    a.add_argument("--port", type=int, default=8099)
    args = a.parse_args()
    threading.Thread(target=_keep_awake, daemon=True).start()
    Server((args.bind, args.port)).serve_forever()
