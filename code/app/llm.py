"""The model layer: one validated call, with retries, caching and a full log.

Settings come only from the environment, per the four variables in .env.example
plus optional model names. No key and no provider address is written here.

Three things every call gets:

* strict JSON-schema output, validated against a pydantic model before any code
  reads it. A reply that does not validate is not a reply;
* a bounded retry loop. Validation errors are fed back to the model verbatim;
  rate limits back off and retry. When the budget is exhausted the caller gets
  None and decides what that means -- which, for a mandatory check, is
  "unresolved", never "pay";
* a line in the run's model-call log: model, attempt, latency, tokens, outcome.
  Never the key.

The cache is keyed on model plus the exact prompt plus the schema, so re-running
eval costs nothing and gives the same answers.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from .schemas import strict_schema

T = TypeVar("T", bound=BaseModel)

CACHE_DIR = Path(__file__).resolve().parent.parent / "out" / "llm_cache"

# Model choice per role. Overridable from the environment; these are names, not
# addresses, so they are settings rather than hard-coded provider details.
PLANNER_MODEL = os.environ.get("UC1_PLANNER_MODEL", "openai/gpt-oss-20b")
REASONING_MODEL = os.environ.get("UC1_REASONING_MODEL", "openai/gpt-oss-120b")
REVIEW_MODEL = os.environ.get("UC1_REVIEW_MODEL", "openai/gpt-oss-20b")

MAX_VALIDATION_ATTEMPTS = 3
MAX_RATE_LIMIT_RETRIES = 3


@dataclass
class ModelCall:
    agent: str
    model: str
    attempt: int
    ok: bool
    ms: float
    retry: int = 0
    cached: bool = False
    prompt_tokens: int = 0
    completion_tokens: int = 0
    error: str = ""
    system: str = ""
    user: str = ""
    raw: str = ""

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


@dataclass
class LLM:
    """Groq-backed structured completion. Degrades to unavailable without a key."""
    calls: list[ModelCall] = field(default_factory=list)
    use_cache: bool = True
    _client: Any = None
    _unavailable_reason: str = ""

    def __post_init__(self) -> None:
        key = os.environ.get("GROQ_API_KEY", "").strip()
        base = os.environ.get("GROQ_BASE_URL", "").strip().rstrip("/")
        if not key:
            self._unavailable_reason = "GROQ_API_KEY is not set"
            return
        try:
            from groq import Groq
        except ImportError:
            self._unavailable_reason = "the groq package is not installed"
            return
        # base_url is passed explicitly: the SDK picks up the key on its own but
        # not the address, and both must come from the environment.
        self._client = Groq(api_key=key, base_url=base or None)

    @property
    def available(self) -> bool:
        return self._client is not None

    @property
    def unavailable_reason(self) -> str:
        return self._unavailable_reason

    def structured(self, *, agent: str, model: str, system: str, user: str,
                   schema_model: type[T], max_tokens: int = 1200) -> T | None:
        """One validated reply, or None when the budget is spent.

        None is a real outcome, not an exception: the caller knows whether the
        check it was running is mandatory.
        """
        if not self.available:
            return None

        schema = strict_schema(schema_model)
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        cache_key = _key(model, system, user, schema)

        cached = self._read_cache(cache_key)
        if cached is not None:
            try:
                parsed = schema_model.model_validate_json(cached)
                self.calls.append(ModelCall(agent=agent, model=model, attempt=0, ok=True,
                                            ms=0.0, cached=True, raw=cached))
                return parsed
            except ValidationError:
                pass  # stale cache entry from an older schema; fall through and call

        strict = True
        for attempt in range(1, MAX_VALIDATION_ATTEMPTS + 1):
            content, call = self._complete(agent, model, messages, schema, max_tokens,
                                           attempt, strict=strict)
            if content is None:
                self.calls.append(call)
                # "Failed to generate JSON" means the model could not satisfy strict
                # schema mode. Retrying identically is pointless at temperature 0, so
                # drop to plain JSON mode with the schema stated in the prompt and let
                # pydantic do the enforcing instead of the provider.
                if strict and _is_generation_failure(call.error):
                    strict = False
                    messages[0]["content"] += (
                        "\n\nReply with JSON only, matching this schema exactly:\n"
                        + json.dumps(schema))
                    continue
                return None
            try:
                parsed = schema_model.model_validate_json(content)
            except ValidationError as exc:
                call.ok = False
                call.error = f"ValidationError: {exc.error_count()} problem(s)"
                self.calls.append(call)
                # Hand the model its own mistake and let it correct itself.
                messages += [
                    {"role": "assistant", "content": content},
                    {"role": "user", "content":
                        "That reply did not match the required schema:\n"
                        f"{exc}\n\nReturn corrected JSON only."},
                ]
                continue
            call.ok = True
            self.calls.append(call)
            self._write_cache(cache_key, content)
            return parsed

        return None

    def _complete(self, agent, model, messages, schema, max_tokens, attempt, strict=True):
        """One provider call, retrying on rate limits.

        Every HTTP attempt is logged, including the ones that were rate limited
        and retried, so the trace shows what the run actually cost.
        """
        call = None
        for retry in range(MAX_RATE_LIMIT_RETRIES + 1):
            call = ModelCall(agent=agent, model=model, attempt=attempt, retry=retry,
                             ok=False, ms=0.0, system=messages[0]["content"],
                             user=messages[1]["content"])
            started = time.perf_counter()
            try:
                response = self._client.chat.completions.create(
                    model=model,
                    messages=messages,
                    max_tokens=max_tokens,
                    temperature=0,
                    response_format=({"type": "json_schema", "json_schema": {
                        "name": "reply", "schema": schema, "strict": True}}
                        if strict else {"type": "json_object"}),
                )
            except Exception as exc:  # noqa: BLE001 - provider errors are data here
                call.ms = round((time.perf_counter() - started) * 1000, 1)
                call.error = f"{type(exc).__name__}: {str(exc)[:400]}"
                status = getattr(exc, "status_code", None)
                if status in (408, 429, 500, 502, 503, 529) and retry < MAX_RATE_LIMIT_RETRIES:
                    self.calls.append(call)  # the retried attempt is part of the record
                    time.sleep(min(2 ** retry, 8))
                    continue
                return None, call

            call.ms = round((time.perf_counter() - started) * 1000, 1)
            if response.usage:
                call.prompt_tokens = response.usage.prompt_tokens or 0
                call.completion_tokens = response.usage.completion_tokens or 0
            content = (response.choices[0].message.content or "").strip()
            call.raw = content[:4000]
            return content, call

        call.error = "rate limited after retries"
        return None, call

    # -- cache ---------------------------------------------------------------
    def _read_cache(self, key: str) -> str | None:
        if not self.use_cache:
            return None
        path = CACHE_DIR / f"{key}.json"
        return path.read_text(encoding="utf-8") if path.is_file() else None

    def _write_cache(self, key: str, content: str) -> None:
        if not self.use_cache:
            return
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        (CACHE_DIR / f"{key}.json").write_text(content, encoding="utf-8")


def _is_generation_failure(error: str) -> bool:
    """A 400 meaning the model could not produce output matching the strict schema.

    Distinct from a malformed request: the call was fine, the generation was not.
    """
    return "Failed to generate JSON" in error or "json_validate_failed" in error


def _key(model: str, system: str, user: str, schema: dict) -> str:
    blob = json.dumps({"m": model, "s": system, "u": user, "j": schema}, sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:32]
