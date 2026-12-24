"""Settings come from environment variables, or a local .env file. No secrets in code."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = ""
    payments_url: str = "http://localhost:9000"

    # Who may approve refunds: "name:token:brand,brand[:admin]", several separated by ";".
    approvers: str = ""

    # The models that read messages, tried in this order. One with no key is
    # skipped; with neither, keyword rules are used, which change nothing.
    llm_api_key: str = ""  # Z.ai Standard API Key, never a Coding Plan key
    llm_api_key_fallback: str = ""  # Gemini API key
    llm_model: str = "glm-5.3-flash"
    llm_fallback_model: str = "gemini-3.5-flash-lite"  # its price is in app/llm.py
    llm_url: str = "https://api.z.ai/api/paas/v4"
    llm_fallback_url: str = "https://generativelanguage.googleapis.com/v1beta"
    llm_timeout_seconds: float = 8
    llm_fallback_timeout_seconds: float = 6
    llm_daily_budget_usd: float = 1.0  # once spent, keyword rules until midnight in Bangladesh

    refund_workers: int = 4  # threads that pay approved refunds; 0 turns them off
    refund_poll_seconds: float = 2  # how often an idle worker looks for work
    refund_lease_seconds: float = 60  # must be longer than one attempt (two provider calls)
    refund_retry_base_seconds: float = 1  # waits of 1, 2, 4 ... seconds, at most 60
    payment_timeout_seconds: float = 15


settings = Settings()
