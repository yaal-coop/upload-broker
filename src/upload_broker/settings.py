import datetime
import re
from typing import Annotated
from typing import Literal

from pydantic import Field
from pydantic import SecretStr
from pydantic import field_validator
from pydantic_settings import BaseSettings
from pydantic_settings import NoDecode
from pydantic_settings import SettingsConfigDict

MIB = 1024 * 1024
DOMAIN = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")


class Settings(BaseSettings):
    """Service configuration, read from UPLOAD_BROKER_* environment variables."""

    model_config = SettingsConfigDict(env_prefix="UPLOAD_BROKER_")

    s3_endpoint_url: str
    """Public endpoint of the S3 server. The presigned URLs point to it."""

    s3_region: str
    s3_bucket: str
    s3_access_key_id: str
    s3_secret_access_key: SecretStr
    s3_addressing_style: Literal["path", "virtual"] = "path"

    object_prefix: str = ""
    """Prefix of the object keys in the bucket."""

    presign_expiration: datetime.timedelta = Field(
        default=datetime.timedelta(days=7),
        gt=datetime.timedelta(0),
        le=datetime.timedelta(days=7),
    )
    """Lifetime of the tickets and of the presigned URLs. S3 caps it at 7 days."""

    part_size_min: int = Field(default=64 * MIB, ge=5 * MIB)
    max_parts: int = Field(default=1000, ge=1, le=10000)
    """Maximum number of parts of an upload: 1000 on Scaleway, 10000 on AWS."""

    ticket_key: SecretStr = Field(min_length=32)
    """Secret that signs the upload tickets."""

    introspection_url: str
    """Token introspection endpoint of the authorization server (RFC 7662)."""

    client_id: str
    client_secret: SecretStr
    """Credentials of the service at the authorization server."""

    audience: str
    """Audience that the tokens must contain to be accepted."""

    required_scope: str
    """Scope that the tokens must contain to be accepted."""

    introspection_timeout: float = 10
    """Timeout of the introspection requests, in seconds."""

    allowed_email_domains: Annotated[frozenset[str], NoDecode] = frozenset()
    """Comma-separated email domains of the owners that can send files. Empty allows all."""

    tribu_url: str
    """Base URL of the Tribu API."""

    tribu_secret_key: SecretStr
    """Secret key sent to the Tribu migration API."""

    tribu_timeout: float = 10
    """Timeout of the requests to Tribu, in seconds."""

    trusted_proxies: str = "127.0.0.1"
    """Comma-separated addresses or networks whose X-Forwarded-* headers are trusted, or *."""

    @field_validator("allowed_email_domains", mode="before")
    @classmethod
    def split_domains(cls, value: str | frozenset[str]) -> frozenset[str]:
        """Read the domains from a comma-separated list, and refuse invalid ones."""
        if not isinstance(value, str):
            return value
        if not value.strip():
            return frozenset()
        domains = frozenset(domain.strip().lower() for domain in value.split(","))
        if invalid := [domain for domain in domains if not DOMAIN.fullmatch(domain)]:
            raise ValueError(f"invalid domains: {invalid}")
        return domains
