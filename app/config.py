"""Settings come from environment variables, or a local .env file. No secrets in code."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = ""
    payments_url: str = "http://localhost:9000"

    # Who may approve refunds: "name:token:brand,brand[:admin]", several separated by ";".
    approvers: str = ""

    refund_workers: int = 4  # threads that pay approved refunds; 0 turns them off
    refund_poll_seconds: float = 2  # how often an idle worker looks for work
    refund_lease_seconds: float = 60  # must be longer than one attempt (two provider calls)
    refund_retry_base_seconds: float = 1  # waits of 1, 2, 4 ... seconds, at most 60
    payment_timeout_seconds: float = 15


settings = Settings()
