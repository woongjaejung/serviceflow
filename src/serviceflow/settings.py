from typing import Literal, Self

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SERVICEFLOW_", env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    environment: Literal["development", "test", "staging", "production"] = "development"
    synthetic_auth: bool = True
    oidc_enabled: bool = False
    oidc_issuer: str = "http://127.0.0.1:8081/realms/serviceflow"
    oidc_client_id: str = "serviceflow-web"
    oidc_authorization_endpoint: str = (
        "http://127.0.0.1:8081/realms/serviceflow/protocol/openid-connect/auth"
    )
    oidc_token_endpoint: str = (
        "http://127.0.0.1:8081/realms/serviceflow/protocol/openid-connect/token"
    )
    oidc_jwks_uri: str = "http://127.0.0.1:8081/realms/serviceflow/protocol/openid-connect/certs"
    oidc_redirect_uri: str = "http://127.0.0.1:5173/api/auth/callback"
    public_origin: str = "http://127.0.0.1:5173"
    session_ttl_seconds: int = Field(default=3600, ge=60, le=86400)
    confirmation_ttl_seconds: int = Field(default=600, ge=1, le=3600)
    llm_mode: Literal["fake", "openai"] = "fake"
    llm_model: Literal["gpt-5.6-luna"] = "gpt-5.6-luna"
    llm_reasoning_effort: Literal["none", "low"] = "none"
    openai_api_key: SecretStr = Field(
        default=SecretStr(""), validation_alias=AliasChoices("OPENAI_API_KEY", "openai_api_key")
    )
    llm_max_calls: int | None = Field(default=20, ge=0, le=100)
    llm_budget_micro_usd: int = Field(default=1_000_000, ge=0, le=1_000_000)
    llm_max_output_tokens: int = Field(default=1024, ge=128, le=2048)
    llm_max_input_bytes: int = Field(default=24000, ge=1000, le=24000)
    llm_timeout_seconds: int = Field(default=20, ge=1, le=20)
    request_max_inflight: int = Field(default=16, ge=1, le=64)
    model_max_inflight: int = Field(default=3, ge=1, le=3)
    request_rate_per_minute: int = Field(default=120, ge=1, le=10000)
    max_request_bytes: int = Field(default=32768, ge=1024, le=131072)
    write_pause_file: str = ".local/WRITE_PAUSED"
    evaluation_directory: str = "evidence/evals"
    multiturn_evaluation_directory: str = "evidence/multiturn"
    telemetry_enabled: bool = True
    telemetry_directory: str = ".local/telemetry"
    shipping_base_url: str = "http://127.0.0.1:8010"
    database_url: SecretStr = SecretStr(
        "postgresql+psycopg://serviceflow:serviceflow_local_only@127.0.0.1:55432/serviceflow"
    )

    @field_validator("shipping_base_url")
    @classmethod
    def require_local_shipping(cls, value: str) -> str:
        from serviceflow.adapters.shipping import validate_base_url

        return validate_base_url(value)

    @field_validator("llm_max_calls", mode="before")
    @classmethod
    def allow_cost_only_call_cap(cls, value: object) -> object:
        return None if isinstance(value, str) and value.strip().lower() == "none" else value

    @field_validator("database_url")
    @classmethod
    def require_postgresql(cls, value: SecretStr) -> SecretStr:
        try:
            url = make_url(value.get_secret_value())
        except Exception:
            raise ValueError("A valid PostgreSQL connection URL is required") from None
        if url.drivername != "postgresql+psycopg" or not url.host or not url.database:
            raise ValueError("Use a postgresql+psycopg URL with host and database")
        return value

    @model_validator(mode="after")
    def reject_nonlocal_synthetic_auth(self) -> Self:
        if self.synthetic_auth and self.environment not in {"development", "test"}:
            raise ValueError("synthetic auth is only allowed in development or test")
        if self.synthetic_auth and self.oidc_enabled:
            raise ValueError("OIDC and synthetic auth cannot be enabled together")
        if self.oidc_enabled and self.environment not in {"development", "test"}:
            urls = (
                self.oidc_issuer,
                self.oidc_authorization_endpoint,
                self.oidc_token_endpoint,
                self.oidc_jwks_uri,
                self.oidc_redirect_uri,
                self.public_origin,
            )
            if any(not value.startswith("https://") for value in urls):
                raise ValueError("OIDC requires HTTPS outside development and test")
        return self
