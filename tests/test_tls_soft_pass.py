"""Storage servers with a failed certificate check are crawled anyway, logged, and trusted less (catalog/tls.py)."""
import logging
import ssl

import httpx
import pytest

from catalog import crawler as crawler_mod
from catalog import tls
from catalog.crawler import Crawler
from test_multisource import _apache, _conn, _src

M = "2020-01-01 10:00"
NOW = 1_800_000_000
ROOT = "https://ftp/English/"


def cert_error(message="certificate has expired", code=10):
    cause = ssl.SSLCertVerificationError(1, message)
    cause.verify_message, cause.verify_code = message, code
    e = httpx.ConnectError(f"[SSL: CERTIFICATE_VERIFY_FAILED] {message}")
    e.__cause__ = cause
    return e


@pytest.fixture
def crawl(monkeypatch):
    monkeypatch.setattr(crawler_mod.time, "sleep", lambda *_: None)
    clients = []

    def run(conn, soft, strict=None):
        """soft / strict: request -> Response, without / with the certificate check."""
        def refuse(_req):
            raise cert_error()

        def client(self, verify=True):
            clients.append(verify)
            return httpx.Client(transport=httpx.MockTransport((strict or refuse) if verify else soft), follow_redirects=True)
        monkeypatch.setattr(Crawler, "_client", client)
        c = Crawler(conn, _src("ftp", "https://ftp/", "ftp:", [("English/", "movie")]))
        c.now = NOW
        return c.run()
    run.clients = clients
    return run


def page(*names):
    return lambda _req: httpx.Response(200, text=_apache([(n, M, "1G") for n in names]))


def missing(conn):
    return conn.execute("SELECT COUNT(*) FROM file WHERE missing_since IS NOT NULL").fetchone()[0]


def test_expired_certificate_is_crawled_and_logged(crawl, caplog):
    conn = _conn()
    with caplog.at_level(logging.WARNING):
        stats = crawl(conn, page("A.mkv"))
    assert (stats["listed"], stats["failed"], stats["soft_pass"], stats["new_files"]) == (1, 0, 1, 1)
    assert conn.execute("SELECT url FROM file").fetchone()["url"] == ROOT + "A.mkv"
    lines = [r.getMessage() for r in caplog.records if "SOFT PASS" in r.getMessage()]
    assert len(lines) == 1 and "certificate has expired" in lines[0]


def test_valid_certificate_never_uses_the_soft_client(crawl):
    stats = crawl(_conn(), page("B.mkv"), strict=page("A.mkv"))
    assert stats["soft_pass"] == 0 and crawl.clients == [True]


def test_network_failure_is_not_let_through(crawl, caplog):
    def down(_req):
        raise httpx.ConnectTimeout("timed out")
    stats = crawl(_conn(), page("A.mkv"), strict=down)
    assert (stats["failed"], stats["soft_pass"]) == (1, 0) and crawl.clients == [True]
    assert "ConnectTimeout: timed out" in caplog.text  # the reason reaches the normal log


def test_wrong_identity_is_logged_louder(caplog):
    tls.log_soft_pass("ftp", "https://ftp/", tls.cert_problem(cert_error("Hostname mismatch", 62)))
    assert "NOT a plain expiry" in caplog.text


def test_page_that_is_not_a_listing_removes_nothing(crawl):
    conn = _conn()
    crawl(conn, page("A.mkv", "B.mkv"))
    stats = crawl(conn, lambda _req: httpx.Response(200, text="<html>Please log in</html>"))
    assert stats["failed"] == 1 and missing(conn) == 0


def test_redirect_to_another_host_is_ignored(crawl):
    def away(req):
        if req.url.host == "ftp":
            return httpx.Response(302, headers={"location": "https://elsewhere/English/"})
        return page("Evil.mkv")(req)
    conn = _conn()
    assert crawl(conn, away)["failed"] == 1
    assert conn.execute("SELECT COUNT(*) FROM file").fetchone()[0] == 0


def test_mass_removal_is_held_back_but_normal_removals_apply(crawl):
    conn = _conn()
    names = [f"F{i}.mkv" for i in range(10)]
    crawl(conn, page(*names))
    stats = crawl(conn, page(*names[:3]))
    assert (stats["kept_missing"], missing(conn)) == (7, 0)
    assert crawl(conn, page(*names[:8]))["missing"] == 2
    # a verified server is believed
    assert crawl(conn, page(), strict=page("F0.mkv"))["missing"] == 7
