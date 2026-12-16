import pytest
from pydantic import SecretStr
from pydantic import ValidationError

from tests.conftest import make_settings

S3 = {
    "s3_endpoint_url": "http://localhost:3900",
    "s3_region": "garage",
    "s3_bucket": "bucket",
    "s3_access_key_id": "key",
    "s3_secret_access_key": SecretStr("secret"),
}


@pytest.mark.parametrize("missing", ["s3_endpoint_url", "s3_region"])
def test_s3_server_must_be_given(monkeypatch: pytest.MonkeyPatch, missing: str) -> None:
    """The service does not start without the S3 endpoint and region."""
    monkeypatch.delenv(f"UPLOAD_BROKER_{missing.upper()}", raising=False)
    s3 = {name: value for name, value in S3.items() if name != missing}
    with pytest.raises(ValidationError, match=missing):
        make_settings(**s3)


@pytest.mark.parametrize(
    ("value", "domains"),
    [
        ("", set()),
        (" ", set()),
        ("ministry.test", {"ministry.test"}),
        (" Ministry.test, academy.test", {"ministry.test", "academy.test"}),
    ],
)
def test_allowed_email_domains_are_separated_by_commas(
    monkeypatch: pytest.MonkeyPatch, value: str, domains: set[str]
) -> None:
    """The allowed domains are read from a comma-separated variable."""
    monkeypatch.setenv("UPLOAD_BROKER_ALLOWED_EMAIL_DOMAINS", value)
    assert make_settings(**S3).allowed_email_domains == domains


@pytest.mark.parametrize(
    "value",
    [",", "academy.test,", "@academy.test", "academy.test;other.test", "*.test"],
)
def test_invalid_email_domains_are_refused(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """The service does not start with an invalid list of domains."""
    monkeypatch.setenv("UPLOAD_BROKER_ALLOWED_EMAIL_DOMAINS", value)
    with pytest.raises(ValidationError, match="invalid domains"):
        make_settings(**S3)


def test_all_email_domains_are_allowed_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No domain is required when the variable is not set."""
    monkeypatch.delenv("UPLOAD_BROKER_ALLOWED_EMAIL_DOMAINS", raising=False)
    assert make_settings(**S3).allowed_email_domains == frozenset()
