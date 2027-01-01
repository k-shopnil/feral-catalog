"""Soft pass for storage servers whose HTTPS certificate fails its check (owner 2027-01-01).

ftp.ctgfun.com's certificate expired on 2026-12-30 and its operator gave no renewal date, so every listing failed and
new uploads stopped. Indexing only reads public folder listings, so it goes on without a valid certificate; whether a
TV then plays the files is the viewer's choice (feral: Settings → Additional settings → Enforce Secure Mode).

- Every server is checked strictly first. Only a *certificate* failure is let through; timeouts and refused
  connections fail as before. A renewed certificate is therefore used normally from the next run, with no change here.
- Storage servers only. TMDB, GitHub, Drive and Fanart carry credentials and never come through this module.
- Every soft pass is logged as a warning with the reason. feral plays from a server whose certificate is merely
  expired; any other failure (wrong name, unknown issuer) is indexed too but logged louder, as TVs refuse it.
- With the server's identity unproven, the crawler is more careful with what it is told: see Crawler.fetch (redirects to
  another host, pages that aren't listings) and Crawler.apply_listing (mass removals).
"""
from __future__ import annotations

import logging
import ssl

import httpx

log = logging.getLogger("tls")

_EXPIRED = 10  # OpenSSL X509_V_ERR_CERT_HAS_EXPIRED


def cert_problem(e: BaseException | None) -> tuple[str, bool] | None:
    """(reason, merely expired) when [e] was caused by a failed certificate check, else None."""
    seen: set[int] = set()
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        if isinstance(e, ssl.SSLCertVerificationError):
            return e.verify_message or str(e), e.verify_code == _EXPIRED
        e = e.__cause__ or e.__context__
    return None


def log_soft_pass(source_id: str, base_url: str, problem: tuple[str, bool]) -> None:
    reason, expired = problem
    if expired:
        log.warning("SOFT PASS %s: %s failed its certificate check (%s); indexing it anyway. TVs with Enforce Secure "
                    "Mode on will not play its files.", source_id, base_url, reason)
    else:
        log.warning("SOFT PASS %s: %s failed its certificate check (%s). This is NOT a plain expiry: check that it is "
                    "still the right server. Indexing it anyway, but TVs refuse to play from it.",
                    source_id, base_url, reason)


def get(url: str, **kw) -> tuple[httpx.Response, str | None]:
    """httpx.get for a storage server's connection check: (response, certificate problem that was let through)."""
    try:
        return httpx.get(url, **kw), None
    except httpx.ConnectError as e:
        problem = cert_problem(e)
        if problem is None:
            raise
        return httpx.get(url, verify=False, **kw), problem[0]
