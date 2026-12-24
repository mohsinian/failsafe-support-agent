"""The language models that read a message, tried one after the other.

GLM first, then Gemini. A model's only job is to say what the customer wants, and
its answer is checked. Too slow, an error, cut short, blocked or not the shape we
asked for: the next model is tried. Each gets one try, except that the last one
is tried again if it says it is overloaded. When none is left, or the day's
budget is spent, the caller falls back to keyword rules, which change nothing.

Plain HTTP rather than the two SDKs: it is one request each, with no hidden
retries to lengthen the wait.
"""

import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime
from datetime import time as clock
from decimal import Decimal

import httpx2

from app import db
from app.config import settings
from app.decisions import order_numbers_in
from app.policies import DHAKA, today_in_dhaka
from app.prompt import SYSTEM, user_prompt
from app.understanding import BANGLA, Language, Understanding

log = logging.getLogger(__name__)

# Room for the answer and for the thinking that both providers count as output.
MAX_OUTPUT_TOKENS = 2000


class ModelFailed(Exception):
    """No usable answer. The message says why, and never quotes the customer."""


@dataclass(frozen=True)
class ModelCall:
    """One request to a model, as recorded in llm_calls."""

    provider: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal
    latency_ms: int
    result: str  # "ok", or why the answer was not used


@dataclass(frozen=True)
class Provider:
    """What differs between the two APIs."""

    key: str
    model: str
    url: str
    timeout: float


class Zai(Provider):
    """GLM, on Z.ai's general API. Never its coding endpoint, which is for coding tools only."""

    name = "zai"
    # USD per million tokens: input, cached input, output (docs.z.ai, 24 December 2026).
    prices = (Decimal("0.15"), Decimal("0.03"), Decimal("0.50"))

    def request(self, system: str, user: str) -> tuple[str, dict, dict]:
        """Where to post, the headers and the body."""
        return (
            f"{self.url}/chat/completions",
            {"Authorization": f"Bearer {self.key}"},
            {
                "model": self.model,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "response_format": {"type": "json_object"},
                # This model cannot stop thinking, and by default thinks as much as it can.
                "reasoning_effort": "low",
                "max_tokens": MAX_OUTPUT_TOKENS,
            },
        )

    def tokens(self, data: dict) -> tuple[int, int, int]:
        """Input, of which cached, and output (which includes the thinking)."""
        usage = data.get("usage") or {}
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        return usage.get("prompt_tokens") or 0, cached, usage.get("completion_tokens") or 0

    def text(self, data: dict) -> str:
        choice = data["choices"][0]
        if choice.get("finish_reason") != "stop":
            raise ModelFailed(f"stopped early: {choice.get('finish_reason')}")
        return choice["message"]["content"]


class Gemini(Provider):
    name = "google"
    # USD per million tokens (ai.google.dev, 24 December 2026). The free tier
    # costs nothing, but the paid price is recorded so the figures stay true.
    prices = (Decimal("0.30"), Decimal("0.03"), Decimal("2.50"))  # 3.5 Flash-Lite

    def request(self, system: str, user: str) -> tuple[str, dict, dict]:
        return (
            f"{self.url}/models/{self.model}:generateContent",
            {"x-goog-api-key": self.key},  # a header, so the key is never in a URL or a log
            {
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}],
                "generationConfig": {
                    "responseMimeType": "application/json",
                    "thinkingConfig": {"thinkingLevel": "minimal"},
                    "maxOutputTokens": MAX_OUTPUT_TOKENS,
                },
            },
        )

    def tokens(self, data: dict) -> tuple[int, int, int]:
        usage = data.get("usageMetadata") or {}
        output = (usage.get("candidatesTokenCount") or 0) + (usage.get("thoughtsTokenCount") or 0)
        return usage.get("promptTokenCount") or 0, usage.get("cachedContentTokenCount") or 0, output

    def text(self, data: dict) -> str:
        if not data.get("candidates"):
            raise ModelFailed("the request was blocked")
        candidate = data["candidates"][0]
        if candidate.get("finishReason") != "STOP":
            raise ModelFailed(f"stopped early: {candidate.get('finishReason')}")
        return "".join(part.get("text", "") for part in candidate["content"]["parts"])


def configured() -> list[Zai | Gemini]:
    """The models that have a key, in the order they are tried."""
    models = []
    if settings.llm_api_key:
        models.append(Zai(settings.llm_api_key, settings.llm_model, settings.llm_url,
                          settings.llm_timeout_seconds))
    if settings.llm_api_key_fallback:
        models.append(Gemini(settings.llm_api_key_fallback, settings.llm_fallback_model,
                             settings.llm_fallback_url, settings.llm_fallback_timeout_seconds))
    return models


def read_understanding(text: str) -> Understanding:
    """The model's JSON as an Understanding. Raises ValueError if it is not one."""
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("not a JSON object")
    # Models write null or "" for "nothing": leave those to the defaults.
    data = {key: value for key, value in data.items() if value not in (None, "", "null")}
    if "order_id" in data:
        data["order_id"] = _order_number(str(data["order_id"]))
    return Understanding(**data)


def reply_language(message: str, said: Language) -> Language:
    """Which script a message is in is a fact, so it is not left to the model.

    Only the model can tell English from Banglish: both are in Latin letters.
    """
    if BANGLA.search(message):
        return "bn"
    return "banglish" if said == "bn" else said


def _order_number(written: str) -> str:
    # "ord 2001" and "2001" mean ORD-2001. Anything else stays as it is, and will
    # not be among the customer's orders.
    if found := order_numbers_in(written):
        return found[0]
    return f"ORD-{written}" if written.isdigit() else written


def ask(model: Zai | Gemini, system: str, user: str) -> tuple[Understanding | None, ModelCall]:
    """One request. Returns what was understood (or None) and what it cost."""
    started = time.monotonic()
    input_tokens = cached = output_tokens = 0
    understanding = None
    try:
        url, headers, body = model.request(system, user)
        response = httpx2.post(url, headers=headers, json=body, timeout=model.timeout)
        if response.status_code != 200:
            result = f"http {response.status_code}{_error_code(response)}"
        else:
            data = response.json()
            input_tokens, cached, output_tokens = model.tokens(data)
            understanding = read_understanding(model.text(data))
            result = "ok"
    except httpx2.TimeoutException:
        result = "timeout"
    except httpx2.HTTPError as error:
        result = f"no answer ({type(error).__name__})"
    except ModelFailed as error:
        result = str(error)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        result = "the answer was not what we asked for"

    input_price, cached_price, output_price = model.prices
    cost = (input_tokens - cached) * input_price + cached * cached_price + output_tokens * output_price
    latency_ms = round((time.monotonic() - started) * 1000)
    call = ModelCall(model.name, model.model, input_tokens, output_tokens, cost / 1_000_000,
                     latency_ms, result)
    return understanding, call


def _error_code(response: httpx2.Response) -> str:
    """The provider's own code, such as Z.ai's 1113 for "no balance". Not its message."""
    try:
        error = response.json()["error"]
        return f" ({error.get('status') or error['code']})"
    except (ValueError, KeyError, TypeError, AttributeError):
        return ""


def spent_today() -> Decimal:
    """What all messages have cost since midnight in Bangladesh."""
    midnight = datetime.combine(today_in_dhaka(), clock(), DHAKA)
    with db.ops_session() as conn:
        row = conn.execute(
            "SELECT coalesce(sum(cost_usd), 0) AS spent FROM llm_calls WHERE at >= %s", (midnight,)
        ).fetchone()
    return row["spent"]


class ModelChain:
    """What the webhook uses: each model once, in order. Made anew for every message."""

    def __init__(self, models: list[Zai | Gemini]):
        self.models = models
        self.name = "models"  # becomes the model that answered
        self.calls: list[ModelCall] = []  # every request made, answered or not

    def understand(self, message: str, orders: list, policy_text: str) -> Understanding:
        # A safety net against runaway cost, not an exact limit: messages that
        # are in flight together can each pass this check.
        if spent_today() >= Decimal(str(settings.llm_daily_budget_usd)):
            raise ModelFailed("the daily model budget is used up")
        user = user_prompt(message, orders, policy_text, today_in_dhaka())
        for model in self.models:
            understanding = self._try(model, user)
            # Behind the last model there are only the keyword rules, and
            # "overloaded" comes back quickly: that one is worth a second try.
            if not understanding and model is self.models[-1] and self.calls[-1].result.startswith("http 503"):
                understanding = self._try(model, user)
            if understanding:
                self.name = model.model
                language = reply_language(message, understanding.language)
                return understanding.model_copy(update={"language": language})
        raise ModelFailed("no model gave a usable answer")

    def _try(self, model: Zai | Gemini, user: str) -> Understanding | None:
        understanding, call = ask(model, SYSTEM, user)
        self.calls.append(call)
        if not understanding:
            log.warning("%s: %s", model.model, call.result)
        return understanding
