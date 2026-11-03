"""LayerSmith's own outbound requests in Strict Air-Gap Mode: internal hosts only, no fallback."""

from __future__ import annotations

from layersmith.airgap import policy as airgap_policy


class ExternalAccessRefused(RuntimeError):
    """An outbound request LayerSmith refused to make; the message is for the user."""


def check_outbound(url: str, purpose: str, policy=None) -> None:
    policy = policy or airgap_policy.current()
    if not policy.strict:
        return
    if not policy.is_internal_url(url):
        from urllib.parse import urlsplit

        host = urlsplit(url).hostname or url
        raise ExternalAccessRefused(
            f"Strict Air-Gap Mode: {purpose} would contact {host}, which is not internal. "
            "Point it at an internal mirror (for Hugging Face: LAYERSMITH_HF_ENDPOINT or "
            "Internal Package Repositories huggingface=...) or turn Strict Air-Gap Mode off.")
