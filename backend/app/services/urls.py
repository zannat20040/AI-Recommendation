"""URL normalization for whitelist dedup.

The normalized form is what `university_whitelist_urls.normalized_url` stores:
lowercase host + path, no scheme, no default port, no query, no fragment,
no trailing slash — so protocol/tracking variants of one page collapse to
a single whitelist entry.
"""

from urllib.parse import urlsplit


def normalize_url(url: str) -> str:
    candidate = url.strip()
    if "://" not in candidate:
        candidate = "https://" + candidate
    parts = urlsplit(candidate)
    host = parts.netloc.lower().removesuffix(":80").removesuffix(":443")
    path = parts.path.lower().rstrip("/")
    return f"{host}{path}"
