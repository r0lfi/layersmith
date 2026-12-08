"""LayerSmith's own outbound requests: http(s) only, and internal hosts only in Strict Air-Gap Mode."""

from __future__ import annotations

import urllib.request
from urllib.parse import urlsplit

from layersmith.airgap import policy as airgap_policy


class ExternalAccessRefused(RuntimeError):
    """An outbound request LayerSmith refused to make; the message is for the user."""


def check_outbound(url: str, purpose: str, policy=None) -> None:
    # urllib also opens file: and ftp: URLs; an endpoint setting must never turn into a local file read.
    if urlsplit(url).scheme not in ("http", "https"):
        raise ExternalAccessRefused(f"{purpose} needs an http(s) URL, not {url!r}")
    policy = policy or airgap_policy.current()
    if policy.strict and not policy.is_internal_url(url):
        host = urlsplit(url).hostname or url
        raise ExternalAccessRefused(
            f"Strict Air-Gap Mode: {purpose} would contact {host}, which is not internal. "
            "Point it at an internal mirror (for Hugging Face: LAYERSMITH_HF_ENDPOINT or "
            "Internal Package Repositories huggingface=...) or turn Strict Air-Gap Mode off.")


class _GuardedRedirects(urllib.request.HTTPRedirectHandler):
    """Every redirect target passes the same check as the first URL.

    Without this, urllib follows a 30x to any host, and an allowed internal
    mirror or registry could hand a request on to the internet in Strict
    Air-Gap Mode (or to a file: URL, which urllib refuses anyway).
    """

    def __init__(self, purpose: str):
        self.purpose = purpose

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_outbound(newurl, self.purpose)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def opener(purpose: str) -> urllib.request.OpenerDirector:
    """A urllib opener whose redirects are checked like the first request."""
    return urllib.request.build_opener(_GuardedRedirects(purpose))
