"""NanoGPT subscription quotas, independent of prepaid credit balances."""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from models import UsageRow, format_reset_countdown
from providers.base import (FieldSpec, ProviderError, ProviderKind,
                            SECRET_STORE_HELP, http_json, make_row)

USAGE_URL = "https://nano-gpt.com/api/subscription/v1/usage"
KEY_USAGE_URL = "https://nano-gpt.com/api/v1/usage"

_TOKEN_CAP_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*([kmb])?\s*$", re.IGNORECASE)
_TOKEN_MULTIPLIERS = {"k": 1_000.0, "m": 1_000_000.0, "b": 1_000_000_000.0}


def _count(value: float) -> str:
    return f"{value / 1_000_000:.1f}M".replace(".0M", "M") if value >= 1_000_000 else f"{value:,.0f}"


def _as_utc(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def week_window(now: datetime | None = None) -> tuple[datetime, datetime]:
    """Return ``(monday_00_utc, next_monday_00_utc)`` for the current UTC week."""
    ref = _as_utc(now)
    monday = (ref - timedelta(days=ref.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    return monday, monday + timedelta(days=7)


def parse_token_cap(raw: Any) -> float | None:
    """Parse an optional token cap like ``5M`` or ``5000000``. Blank/0 disables it."""
    if raw is None:
        return None
    text = str(raw).strip().replace(",", "")
    if not text:
        return None
    match = _TOKEN_CAP_RE.match(text)
    if not match:
        raise ProviderError(
            ProviderError.CONFIG,
            "Weekly key token cap must be a number (for example 5M or 5000000).",
        )
    value = float(match.group(1))
    suffix = (match.group(2) or "").lower()
    if suffix:
        value *= _TOKEN_MULTIPLIERS[suffix]
    if not math.isfinite(value) or value < 0:
        raise ProviderError(ProviderError.CONFIG, "Weekly key token cap cannot be negative.")
    return value if value > 0 else None


def _key_usage_row(
    key_usage: Any,
    key_limit: float,
    instance: Any,
    resets_at: str,
    now: datetime | None = None,
) -> UsageRow:
    """Build the per-key weekly input token row from ``/api/v1/usage``."""
    try:
        if key_usage.get("scope") != "current_key":
            raise ValueError("Unexpected usage scope")
        used = float(key_usage["totals"]["inputTokens"])
        if not math.isfinite(used) or used < 0 or not math.isfinite(key_limit) or key_limit <= 0:
            raise ValueError("Invalid numbers")
        percent = round(max(0.0, min(100.0, (used / key_limit) * 100.0)), 1)
        return make_row(
            instance,
            "weeklyKeyInputTokens",
            "My key (weekly)",
            percent_used=percent,
            resets_at=resets_at,
            reset_text=format_reset_countdown(resets_at, now=now),
            secondary_label=f"{_count(used)} / {_count(key_limit)}",
        )
    except (KeyError, TypeError, ValueError):
        return make_row(
            instance,
            "weeklyKeyInputTokens",
            "My key (weekly)",
            status="error",
            reason="Invalid weekly key usage.",
        )


def parse_payload(
    payload: Any,
    instance: Any,
    now: datetime | None = None,
    *,
    key_usage: Any = None,
    key_limit: float | None = None,
    key_error: str | None = None,
) -> list[UsageRow]:
    """The API returns a fraction and milliseconds; convert each exactly once."""
    if not isinstance(payload, dict):
        raise ProviderError(ProviderError.BAD_RESPONSE, "Invalid subscription response.")
    if payload.get("active") is not True or payload.get("state") != "active":
        return [make_row(instance, "subscription", "Subscription inactive", status="no_data",
                         reason="Check your NanoGPT subscription.")]
    rows: list[UsageRow] = []
    for key, label in (("weeklyInputTokens", "Weekly input tokens"), ("dailyImages", "Daily images")):
        try:
            quota = payload[key]
            used, limit, fraction, epoch = (float(quota["used"]), float(payload["limits"][key]),
                                            float(quota["percentUsed"]), float(quota["resetAt"]))
            if not all(math.isfinite(v) for v in (used, limit, fraction, epoch)) or limit <= 0:
                raise ValueError("Invalid numbers")
            reset = datetime.fromtimestamp(epoch / 1000, timezone.utc).isoformat()
            rows.append(make_row(instance, key, label,
                percent_used=round(max(0, min(100, fraction * 100)), 1), resets_at=reset,
                reset_text=format_reset_countdown(reset, now=now),
                secondary_label=f"{_count(used)} / {_count(limit)}"))
        except (KeyError, TypeError, ValueError, OSError, OverflowError):
            rows.append(make_row(instance, key, label, status="error", reason=f"Invalid {label.lower()} quota."))

        if key == "weeklyInputTokens" and key_limit:
            key_reset = week_window(now)[1].isoformat()
            if key_error:
                rows.append(make_row(instance, "weeklyKeyInputTokens", "My key (weekly)",
                                     status="error", reason=key_error))
            elif key_usage is not None:
                rows.append(_key_usage_row(key_usage, key_limit, instance, key_reset, now=now))
    return rows


class NanoGPTSubscriptionKind(ProviderKind):
    kind = "nanogpt_sub"
    display_name = "NanoGPT Subscription"
    category = "api_key"
    description = "Weekly input tokens and daily images for a NanoGPT subscription. Separate from prepaid credits."
    fields = [
        FieldSpec(key="api_key", label="Subscription API key", kind="secret", help=SECRET_STORE_HELP),
        FieldSpec(
            key="weekly_key_limit",
            label="Weekly key token cap (optional)",
            kind="text",
            required=False,
            default="",
            placeholder="e.g. 5M or 5000000",
            help="Adds a bar below the subscription quota for this key's own weekly input tokens (since Monday 00:00 UTC).",
        ),
    ]
    min_poll_seconds = 300

    def fetch(self, instance: Any, secret: str | None, now: datetime | None = None) -> list[UsageRow]:
        if not secret:
            raise ProviderError(ProviderError.CONFIG, "Add your NanoGPT subscription API key in Settings.")
        key_limit = parse_token_cap(instance.settings.get("weekly_key_limit"))
        headers = {"x-api-key": secret, "Accept": "application/json"}
        payload = http_json(USAGE_URL, headers=headers)
        key_usage: Any = None
        key_error: str | None = None
        if key_limit:
            ref = _as_utc(now)
            monday, _ = week_window(ref)
            key_url = f"{KEY_USAGE_URL}?from={monday:%Y-%m-%d}&to={ref:%Y-%m-%d}"
            try:
                key_usage = http_json(key_url, headers=headers)
            except ProviderError as exc:
                key_error = exc.message
        return parse_payload(payload, instance, now=now, key_usage=key_usage,
                             key_limit=key_limit, key_error=key_error)
