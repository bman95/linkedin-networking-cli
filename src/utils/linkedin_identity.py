"""Canonical LinkedIn identity helpers shared by scraping and persistence."""

from __future__ import annotations

import re
from urllib.parse import urlsplit, urlunsplit

_LINKEDIN_HOST = "www.linkedin.com"


def canonicalize_profile_url(value: str | None) -> str:
    """Return one stable URL for a LinkedIn public profile."""
    raw = str(value or "").strip()
    if not raw:
        return ""
    if raw.startswith("/"):
        raw = f"https://{_LINKEDIN_HOST}{raw}"
    elif "://" not in raw:
        raw = f"https://{raw.lstrip('/')}"

    parsed = urlsplit(raw)
    hostname = (parsed.hostname or "").lower()
    if hostname == "linkedin.com" or hostname.endswith(".linkedin.com"):
        scheme = "https"
        netloc = _LINKEDIN_HOST
    else:
        scheme = parsed.scheme.lower() or "https"
        netloc = parsed.netloc.lower()

    path = re.sub(r"/{2,}", "/", parsed.path or "/")
    parts = [part for part in path.split("/") if part]
    if len(parts) >= 2 and parts[0].lower() == "in":
        path = f"/in/{parts[1]}/"
    elif not path.endswith("/"):
        path += "/"

    return urlunsplit((scheme, netloc, path, "", ""))
