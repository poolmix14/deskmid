import pytest

from app.security import InvalidUrl, domain_of, safe_filename, validate_url


def test_validate_accepts_https():
    assert validate_url("https://www.youtube.com/watch?v=abc", resolve_dns=False)


def test_validate_rejects_file_scheme():
    with pytest.raises(InvalidUrl):
        validate_url("file:///etc/passwd", resolve_dns=False)


def test_validate_rejects_javascript():
    with pytest.raises(InvalidUrl):
        validate_url("javascript:alert(1)", resolve_dns=False)


def test_validate_rejects_localhost():
    with pytest.raises(InvalidUrl):
        validate_url("http://localhost:8000/x", resolve_dns=False)


def test_validate_rejects_private_ip_literal():
    with pytest.raises(InvalidUrl):
        validate_url("http://127.0.0.1/x", resolve_dns=False)


def test_safe_filename():
    assert "/" not in safe_filename("../../etc/passwd")
    assert safe_filename("") == "video"


def test_domain_of():
    assert domain_of("https://www.instagram.com/reel/abc") == "instagram.com"