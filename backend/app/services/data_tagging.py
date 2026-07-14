"""Regex-based data_type auto-tagging for discovered links.

The rules mirror the data_type comment block in docs/schema.sql — the only
allowed suggestions are the types documented there. Patterns run against the
normalized URL (host + path, lowercase, no query params) so tracking params
like ?ref=fees can never influence the tag. No match means None: the chunk is
left untagged for manual classification, never guessed.

Rule order is precedence: the specific categories (tuition_fees,
accommodation) are checked before the generic admission_criteria, so a URL
like /admissions/accommodation tags as accommodation.
"""

import re

from app.services.urls import normalize_url

DATA_TYPE_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("tuition_fees", re.compile(r"\b(tuition|fees?|costs?)\b")),
    ("accommodation", re.compile(r"\b(accommodation|housing|residences?|halls?)\b")),
    ("admission_criteria", re.compile(r"\b(admissions?|criteria|ielts|entry[-_]requirements?)\b")),
)


def suggest_data_type(url: str) -> str | None:
    normalized = normalize_url(url)
    for data_type, pattern in DATA_TYPE_RULES:
        if pattern.search(normalized):
            return data_type
    return None
