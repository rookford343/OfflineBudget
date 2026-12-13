"""Scrub secrets out of text before it is stored, logged, emailed or returned.

A SimpleFIN access URL carries its bank-data credential as URL userinfo
(`https://USER:PASS@host/path`), and httpx puts the full request URL in its
exception text. Anything that formats an exception into `last_error`, a log
line, an email or an HTTP error detail must go through `redact_secrets`.
"""
import re

# The lookbehind stops a match starting mid-word, so a long run of scheme
# characters is tried once at its start rather than from every offset
# (quadratic backtracking on input like 1 MB of letters).
_URL = re.compile(r"(?<![A-Za-z0-9+.\-])[A-Za-z][A-Za-z0-9+.\-]*://[^\s'\"<>]+")
_MAX_INPUT = 4000
_DANGLING_USERINFO = re.compile(r"(://)[^/\s@'\"<>]*@")
# 32+ chars of hex / base64 / base64url: API keys, access tokens, setup tokens.
_TOKEN = re.compile(r"(?<![A-Za-z0-9+/_=\-])[A-Za-z0-9+/_\-]{32,}={0,2}")


def _scrub_url(match: re.Match) -> str:
    url = match.group(0)
    authority = url.split("://", 1)[1].split("/", 1)[0]
    if "@" in authority or "simplefin" in authority.lower():
        return "[redacted URL]"
    return url


def redact_secrets(text: str) -> str:
    """Return `text` with credentialed/SimpleFIN URLs and long tokens removed."""
    if not text:
        return text
    if len(text) > _MAX_INPUT:
        text = text[:_MAX_INPUT] + "…"
    text = _URL.sub(_scrub_url, text)
    text = _DANGLING_USERINFO.sub(r"\1[redacted]@", text)
    return _TOKEN.sub("[redacted token]", text)
