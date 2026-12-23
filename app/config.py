"""Settings come from environment variables, or a local .env file. No secrets in code."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = ""
    payments_url: str = "http://localhost:9000"


settings = Settings()
