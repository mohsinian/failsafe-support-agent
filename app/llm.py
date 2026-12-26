"""The language models that read a message, tried one after the other.

GLM first, then Gemini. A model's only job is to say what the customer wants, and
its answer is checked. Too slow, an error, cut short, blocked or not the shape we
asked for: the next model is tried. If none answers, a model that said it was
overloaded is tried once more, as that comes back quickly. After that, or once
the day's budget is spent, the caller falls back to keyword rules, which change
nothing.

Plain HTTP rather than the two SDKs: it is one request each, with no hidden
retries to lengthen the wait.
"""

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from datetime import time as clock
from decimal import Decimal
from typing import Any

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

# USD per million tokens: input, cached input, output (the providers' price pages,
# 24 December 2026). Gemini's free tier costs nothing, but its paid price is
# recorded so the figures stay true. A model not listed is counted at the highest.
PRICES = {
    "gemini-3.5-flash-lite": (Decimal("0.30"), Decimal("0.03"), Decimal("2.50")),
    "glm-5.3-flash": (Decimal("0.15"), Decimal("0.03"), Decimal("0.50")),
    "glm-4.7-flash": (Decimal("0"), Decimal("0"), Decimal("0")),  # free
}
UNLISTED_PRICE = (Decimal("0.30"), Decimal("0.30"), Decimal("2.50"))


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
    """GLM. The default address is Z.ai's general API: its coding one is meant for coding tools."""

    name = "zai"

    def request(self, system: str, user: str) -> tuple[str, dict, dict]:
        """Where to post, the headers and the body."""
        # GLM-5 models cannot stop thinking, and by default think as much as they
        # can, so they are asked for little. Older ones can simply be told not to.
        thinking = (
            {"reasoning_effort": "low"} if self.model.startswith("glm-5")
            else {"thinking": {"type": "disabled"}}
        )
        return (
            f"{self.url}/chat/completions",
            {"Authorization": f"Bearer {self.key}"},
            {
                "model": self.model,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "response_format": {"type": "json_object"},
                **thinking,
                "max_tokens": MAX_OUTPUT_TOKENS,
            },
        )

    def attach(self, body: dict, picture: str) -> None:
        """Add a JPEG, in base64, to what is asked about."""
        turn = body["messages"][1]
        turn["content"] = [
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{picture}"}},
            {"type": "text", "text": turn["content"]},
        ]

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

    def attach(self, body: dict, picture: str) -> None:
        """Add a JPEG, in base64, to what is asked about."""
        inline = {"mimeType": "image/jpeg", "data": picture}
        body["contents"][0]["parts"].insert(0, {"inlineData": inline})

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
    if settings.zai_api_key:
        models.append(Zai(settings.zai_api_key, settings.zai_model,
                          settings.zai_url, settings.zai_timeout_seconds))
    if settings.gemini_api_key:
        models.append(Gemini(settings.gemini_api_key, settings.gemini_model,
                             settings.gemini_url, settings.gemini_timeout_seconds))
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


def ask(
    model: Zai | Gemini, system: str, user: str, read=read_understanding, picture: str = ""
) -> tuple[Any, ModelCall]:
    """One request. Returns the answer as `read` made it (or None) and what it cost.

    `picture` is a JPEG in base64, for a question about a photo (app/photos.py).
    """
    started = time.monotonic()
    input_tokens = cached = output_tokens = 0
    answer = None
    try:
        url, headers, body = model.request(system, user)
        if picture:
            model.attach(body, picture)
        data = post(url, model.timeout, headers=headers, json=body)
        input_tokens, cached, output_tokens = model.tokens(data)
        answer = read(model.text(data))
        result = "ok"
    except ModelFailed as error:
        result = str(error)
    except BAD_ANSWER:
        result = NOT_WHAT_WE_ASKED

    cost = token_cost(model.model, input_tokens, cached, output_tokens)
    latency_ms = round((time.monotonic() - started) * 1000)
    call = ModelCall(model.name, model.model, input_tokens, output_tokens, cost, latency_ms, result)
    return answer, call


def first_answer(providers: list, attempt: Callable, calls: list[ModelCall]) -> tuple[Any, Any]:
    """Each provider once, in order; then one that said it was overloaded, once
    more, as that comes back quickly.

    `attempt` makes one request, adds it to `calls` and returns the answer, or
    something empty. Returns (provider, answer), or (None, None).
    """
    overloaded = []
    for provider in providers:
        if answer := attempt(provider):
            return provider, answer
        if calls[-1].result.startswith("http 503"):
            overloaded.append(provider)
    for provider in overloaded:
        if answer := attempt(provider):
            return provider, answer
    return None, None


# What reading a provider's answer can raise when it is not the shape expected.
BAD_ANSWER = (ValueError, KeyError, IndexError, TypeError, AttributeError)
NOT_WHAT_WE_ASKED = "the answer was not what we asked for"


def post(url: str, timeout: float, **request) -> dict:
    """The provider's JSON. Raises ModelFailed with a reason that quotes nobody."""
    try:
        response = httpx2.post(url, timeout=timeout, **request)
    except httpx2.TimeoutException:
        raise ModelFailed("timeout") from None
    except httpx2.HTTPError as error:
        raise ModelFailed(f"no answer ({type(error).__name__})") from None
    if response.status_code != 200:
        raise ModelFailed(f"http {response.status_code}{_error_code(response)}")
    return response.json()


def token_cost(model: str, input_tokens: int, cached: int, output_tokens: int) -> Decimal:
    input_price, cached_price, output_price = PRICES.get(model, UNLISTED_PRICE)
    cost = (input_tokens - cached) * input_price + cached * cached_price + output_tokens * output_price
    return cost / 1_000_000


def _error_code(response: httpx2.Response) -> str:
    """The provider's own code, such as Z.ai's 1113 for "no balance". Not its message."""
    try:
        error = response.json()["error"]
        return f" ({error.get('status') or error['code']})"
    except (ValueError, KeyError, TypeError, AttributeError):
        return ""


def budget_spent() -> bool:
    """A safety net against runaway cost, not an exact limit: messages that are in
    flight together can each pass this check."""
    return spent_today() >= Decimal(str(settings.llm_daily_budget_usd))


def spent_today() -> Decimal:
    """What all messages have cost since midnight in Bangladesh."""
    with db.ops_session() as conn:
        row = conn.execute(
            "SELECT coalesce(sum(cost_usd), 0) AS spent FROM llm_calls WHERE at >= %s", (_midnight(),)
        ).fetchone()
    return row["spent"]


def no_orders_budget_spent() -> bool:
    """Whether numbers with no orders have used their part of today's budget.

    Anyone can invent such a number, so the limits per number do not hold them
    back. Like the daily budget, a safety net and not an exact limit.
    """
    with db.ops_session() as conn:
        row = conn.execute(
            """
            SELECT coalesce(sum(c.cost_usd), 0) AS spent
            FROM llm_calls c JOIN events e USING (tenant, event_id)
            WHERE c.at >= %s AND NOT EXISTS
                (SELECT 1 FROM orders o WHERE o.tenant = e.tenant AND o.phone = e.phone)
            """,
            (_midnight(),),
        ).fetchone()
    return row["spent"] >= Decimal(str(settings.llm_no_orders_budget_usd))


def _midnight() -> datetime:
    return datetime.combine(today_in_dhaka(), clock(), DHAKA)


class ModelChain:
    """What the webhook uses: each model once, in order. Made anew for every message."""

    def __init__(self, models: list[Zai | Gemini]):
        self.models = models
        self.name = "models"  # becomes the model that answered
        self.calls: list[ModelCall] = []  # every request made, answered or not

    def understand(self, message: str, orders: list, policy_text: str) -> Understanding:
        if budget_spent():
            raise ModelFailed("the daily model budget is used up")
        user = user_prompt(message, orders, policy_text, today_in_dhaka())
        model, understanding = first_answer(self.models, lambda m: self._try(m, user), self.calls)
        if not understanding:
            raise ModelFailed("no model gave a usable answer")
        return self._settled(model, message, understanding)

    def _try(self, model: Zai | Gemini, user: str) -> Understanding | None:
        understanding, call = ask(model, SYSTEM, user)
        self.calls.append(call)
        if not understanding:
            log.warning("%s: %s", model.model, call.result)
        return understanding

    def _settled(self, model: Zai | Gemini, message: str, understanding: Understanding) -> Understanding:
        self.name = model.model
        return understanding.model_copy(update={"language": reply_language(message, understanding.language)})
