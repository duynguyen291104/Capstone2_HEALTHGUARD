from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "HealthGuard API"
    environment: Literal["development", "test", "production"] = "development"
    database_url: str = "postgresql+asyncpg://eldercare_app:CHANGE_ME@localhost:5432/eldercare_dev"
    jwt_secret: str = "development-only-change-this-secret"
    jwt_algorithm: str = "HS256"
    access_token_minutes: int = Field(default=480, ge=5, le=10080)
    cookie_name: str = "healthguard_access_token"
    cookie_secure: bool = False
    cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    cors_origins: list[str] | str = ["http://localhost:3000"]
    frontend_base_url: str = "http://localhost:3000"
    default_timezone: str = "Asia/Ho_Chi_Minh"
    worker_poll_seconds: int = Field(default=30, ge=5, le=3600)
    occurrence_horizon_hours: int = Field(default=36, ge=1, le=168)
    telegram_bot_token: str | None = None
    telegram_bot_username: str | None = None
    telegram_webhook_secret: str | None = None
    fallguard_service_key: str | None = Field(default=None, min_length=32)
    fallguard_camera_code: str | None = None
    fallguard_service_host: str = "127.0.0.1"
    fallguard_service_port: int = Field(default=8001, ge=1024, le=65535)
    tesseract_cmd: str | None = None
    tesseract_data_dir: str | None = None
    ocr_timeout_seconds: int = Field(default=30, ge=5, le=120)
    ocr_requests_per_hour: int = Field(default=20, ge=1, le=100)

    @field_validator("cors_origins", mode="before")
    @classmethod
    def parse_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        return value

    @field_validator("jwt_secret")
    @classmethod
    def validate_secret(cls, value: str) -> str:
        if len(value) < 32:
            raise ValueError("JWT_SECRET must contain at least 32 characters")
        return value

    @field_validator("fallguard_service_key", mode="before")
    @classmethod
    def optional_fallguard_key(cls, value: object) -> object:
        return value or None


@lru_cache
def get_settings() -> Settings:
    return Settings()
