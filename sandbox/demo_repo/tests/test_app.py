from src.app import retry_limit, should_retry


def test_retry_limit_is_three() -> None:
    assert retry_limit() == 3


def test_should_retry_boundary() -> None:
    assert should_retry(0) is True
    assert should_retry(1) is True
    assert should_retry(2) is True
    assert should_retry(3) is False
    assert should_retry(4) is False
