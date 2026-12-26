"""Settings come from environment variables, or a local .env file. No secrets in code."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = ""
    payments_url: str = "http://localhost:9000"

    # Who may approve refunds: "name:token:brand,brand[:admin]", several separated by ";".
    approvers: str = ""

    # With this set, /webhook takes only requests signed with it (app/signature.py).
    # Empty, anyone who knows a customer's number can write as that customer.
    webhook_secret: str = ""

    # The models that read messages: GLM first, then Gemini. One with no key is
    # skipped; with neither, keyword rules are used, which change nothing.
    # Prices for these models are in app/llm.py.
    zai_api_key: str = ""  # a Z.ai Standard API Key
    zai_model: str = "glm-5.3-flash"  # needs a paid balance; glm-4.7-flash is free
    zai_url: str = "https://api.z.ai/api/paas/v4"
    zai_timeout_seconds: float = 8
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    gemini_url: str = "https://generativelanguage.googleapis.com/v1beta"
    gemini_timeout_seconds: float = 6
    llm_daily_budget_usd: float = 1.0  # once spent, keyword rules until midnight in Bangladesh
    # Of that, what all numbers with no orders may spend together. Anyone can invent
    # a number, so without this one script could spend the day's budget for everyone.
    llm_no_orders_budget_usd: float = 0.1

    # Voice messages are written down by Gemini (the key above), then ElevenLabs
    # if that fails. Gemini also measures a recording's length before anyone
    # listens, so without its key a voice message goes to a person.
    elevenlabs_api_key: str = ""
    elevenlabs_model: str = "scribe_v3"
    elevenlabs_url: str = "https://api.elevenlabs.io/v1"
    transcribe_timeout_seconds: float = 12  # each; listening takes longer than reading
    # A photo of a damaged item is looked at by the reading models above.
    photo_timeout_seconds: float = 12  # each; looking takes longer than reading

    refund_workers: int = 4  # threads that pay approved refunds; 0 turns them off
    refund_poll_seconds: float = 2  # how often an idle worker looks for work
    refund_lease_seconds: float = 60  # must be longer than one attempt (two provider calls)
    refund_retry_base_seconds: float = 1  # waits of 1, 2, 4 ... seconds, at most 60
    payment_timeout_seconds: float = 15


settings = Settings()
