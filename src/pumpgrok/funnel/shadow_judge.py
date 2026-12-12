"""Log-only shadow judge. It never changes a gate, a ticket, or a sleeve size.

Text is sent to the DeepSeek-compatible gateway first. If that call fails and
``PUMPGROK_GROK__API_KEY`` is set, the same prompt goes through the xAI chat
endpoint after a ``grok.budget`` debit and a ``grok.cache`` lookup. Either
miss is logged and the funnel continues.

The event-bus prefilter is not applied: it admits desk candidates by age and
buyer count, which would drop calibration rows. Budget and cache still apply
to the Grok path.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

import httpx

from pumpgrok.funnel.judge import JudgeView
from pumpgrok.grok.budget import BudgetUnavailable, LayeredBudget
from pumpgrok.grok.cache import Cache, build_cache_key_payload, canonical_request_hash
from pumpgrok.replay.clock import Clock

__all__ = [
    "ShadowAnswer",
    "arm_shadow",
    "current_shadow",
    "install_shadow",
    "parse_shadow_json",
]

log = logging.getLogger("pumpgrok.funnel.shadow")

_PROMPT = (
    "Score this paper-funnel mint. Reply with JSON only, probabilities from 0 to 1: "
    "organic, late, exit_risk, take, trend_fit, virality, community_signals, launch_timing. "
    "Missing social data is a low score. Do not recommend a size."
)


@dataclass(frozen=True)
class ShadowAnswer:
    """Judge probabilities plus the narrative scores. Missing numbers stay None."""

    view: JudgeView | None
    narrative: str


class _Idle:
    def assess(self, mint: str, text: str) -> ShadowAnswer | None:
        del mint, text
        return None


class ShadowRouter:
    """Fault-tolerant router. Network errors become a logged miss."""

    def __init__(
        self,
        *,
        base_url: str,
        provider: str,
        clock: Clock,
        timeout_s: float = 2.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._provider = provider
        self._clock = clock
        self._timeout_s = timeout_s
        self._cache = Cache(clock=clock)

    def assess(self, mint: str, text: str) -> ShadowAnswer | None:
        prompt = f"{_PROMPT}\n\nmint={mint}\n{text}"
        try:
            raw = self._complete(mint, prompt)
        except Exception as exc:
            log.info("shadow judge unavailable error=%s", type(exc).__name__)
            return None
        if not raw:
            return None
        return parse_shadow_json(raw)

    def _complete(self, mint: str, prompt: str) -> str | None:
        if self._provider in {"auto", "deepseek"}:
            body = _post_chat(self._base_url, prompt, self._timeout_s, key="")
            if body:
                return body
            if self._provider == "deepseek":
                log.info("shadow judge deepseek unreachable")
                return None
        if self._provider in {"auto", "grok"}:
            return self._grok(mint, prompt)
        return None

    def _grok(self, mint: str, prompt: str) -> str | None:
        key = os.environ.get("PUMPGROK_GROK__API_KEY", "").strip()
        if not key:
            log.info("shadow judge grok key unset")
            return None
        cached = self._cache.get(_cache_key(mint, prompt), "narrative")
        if cached is not None:
            return cached
        if not _charge():
            log.info("shadow judge grok budget exhausted")
            return None
        body = _post_chat("https://api.x.ai/v1", prompt, self._timeout_s, key=key)
        if body:
            self._cache.set(_cache_key(mint, prompt), body, "narrative")
        else:
            log.info("shadow judge grok unreachable")
        return body


_installed: dict[str, object] = {"shadow": _Idle()}


def install_shadow(router: object) -> None:
    """Replace the process-wide shadow router. Tests install a fake."""
    _installed["shadow"] = router


def current_shadow() -> object:
    """The router the sleeve runner calls. The default answers nothing."""
    return _installed["shadow"]


def arm_shadow(base_url: str, provider: str, clock: Clock) -> None:
    """Install the live router. A bad URL still installs; calls then no-op."""
    install_shadow(ShadowRouter(base_url=base_url, provider=provider, clock=clock))


def parse_shadow_json(raw: str) -> ShadowAnswer | None:
    """Pull the eight scores out of a model reply. Malformed text is a miss."""
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        payload = json.loads(raw[start : end + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    view = _view(payload)
    narrative = _narrative(payload)
    if view is None and not narrative:
        return None
    return ShadowAnswer(view, narrative)


def _view(payload: dict[str, object]) -> JudgeView | None:
    organic = _unit(payload.get("organic"))
    late = _unit(payload.get("late"))
    exit_risk = _unit(payload.get("exit_risk"))
    take = _unit(payload.get("take"))
    if organic is None or late is None or exit_risk is None or take is None:
        return None
    return JudgeView(organic=organic, late=late, exit_risk=exit_risk, take=take)


def _narrative(payload: dict[str, object]) -> str:
    names = ("trend_fit", "virality", "community_signals", "launch_timing")
    parts: list[str] = []
    for name in names:
        value = _unit(payload.get(name))
        if value is not None:
            parts.append(f"{name}={value}")
    return " ".join(parts)[:200]


def _unit(value: object) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if number < 0 or number > 1:
        return None
    return number


def _cache_key(mint: str, prompt: str) -> str:
    digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    payload = build_cache_key_payload(
        agent="narrative",
        model="shadow",
        prompt_hash=digest,
        consequence_id=mint[:64],
    )
    return canonical_request_hash(payload)


def _charge() -> bool:
    try:
        budget = LayeredBudget(Path("var") / "grok_shadow_budget.json")
        return budget.try_debit("narrative")
    except (BudgetUnavailable, OSError):
        log.info("shadow judge grok budget unavailable")
        return False


def _post_chat(base_url: str, prompt: str, timeout_s: float, *, key: str) -> str | None:
    headers = {"content-type": "application/json"}
    if key:
        headers["authorization"] = f"Bearer {key}"
    payload = {
        "model": "deepseek-chat" if "x.ai" not in base_url else "grok-4",
        "temperature": 0,
        "messages": [{"role": "user", "content": prompt}],
    }
    try:
        response = httpx.post(
            f"{base_url}/chat/completions",
            json=payload,
            headers=headers,
            timeout=timeout_s,
        )
    except httpx.HTTPError:
        return None
    if response.status_code != 200:
        return None
    return _message_text(response.json())


def _message_text(body: object) -> str | None:
    if not isinstance(body, dict):
        return None
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    first = choices[0]
    if not isinstance(first, dict):
        return None
    message = first.get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    if not isinstance(content, str) or not content.strip():
        return None
    return content
