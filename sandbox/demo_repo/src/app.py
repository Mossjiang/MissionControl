"""Tiny demo service used by the Jira Mission Control local sandbox."""

RETRY_LIMIT = 0


def retry_limit() -> int:
    """Return how many retries the caller may attempt."""
    return RETRY_LIMIT


def should_retry(attempt: int) -> bool:
    """Return True while ``attempt`` is below the retry limit."""
    return attempt < retry_limit()
