"""Subscription fractions, resets and transport are checked offline."""
import os
import sys
import unittest
from datetime import datetime, timezone
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(__file__))
from fakes import instance
from models import build_credit_rows
from providers import registry
from providers.base import ProviderError
from providers.nanogpt_sub import (
    KEY_USAGE_URL,
    NanoGPTSubscriptionKind,
    USAGE_URL,
    parse_payload,
    parse_token_cap,
    week_window,
)

PAYLOAD = {"active": True, "state": "active",
    "limits": {"weeklyInputTokens": 60000000, "dailyImages": 100},
    "weeklyInputTokens": {"used": 18931491, "percentUsed": .31552485, "resetAt": 1795392000000},
    "dailyImages": {"used": 0, "percentUsed": 0, "resetAt": 1794873600000}}

KEY_PAYLOAD = {
    "object": "usage",
    "scope": "current_key",
    "totals": {"inputTokens": 2_500_000, "outputTokens": 50_000},
}


class SubscriptionTests(unittest.TestCase):
    def test_two_quotas_without_credit_card(self):
        rows = parse_payload(PAYLOAD, instance("nanogpt_sub", "Harry"),
                             datetime(2026, 11, 16, tzinfo=timezone.utc))
        self.assertEqual([r.percent_used for r in rows], [31.6, 0])
        self.assertEqual(rows[0].secondary_label, "18.9M / 60M")
        self.assertTrue(rows[0].resets_at.startswith("2026-11-23"))
        self.assertEqual(rows[1].secondary_label, "0 / 100")
        self.assertEqual(build_credit_rows(rows), [])

    def test_http_and_catalogue(self):
        with patch("providers.nanogpt_sub.http_json", return_value=PAYLOAD) as http:
            rows = NanoGPTSubscriptionKind().fetch(instance("nanogpt_sub"), "test-only-key")
        http.assert_called_once_with(USAGE_URL, headers={"x-api-key": "test-only-key", "Accept": "application/json"})
        self.assertNotIn("test-only-key", repr(rows))
        self.assertIsNotNone(registry.get_kind("nanogpt_sub"))

    def test_weekly_key_cap_row_below_subscription_quota(self):
        now = datetime(2026, 11, 20, 19, 0, tzinfo=timezone.utc)  # Friday; Monday was 2026-11-16
        monday, next_monday = week_window(now)
        self.assertEqual(monday, datetime(2026, 11, 16, 0, 0, tzinfo=timezone.utc))
        self.assertEqual(next_monday, datetime(2026, 11, 23, 0, 0, tzinfo=timezone.utc))

        inst = instance("nanogpt_sub", "Harry", settings={"weekly_key_limit": "5M"})
        with patch("providers.nanogpt_sub.http_json", side_effect=[PAYLOAD, KEY_PAYLOAD]) as http:
            rows = NanoGPTSubscriptionKind().fetch(inst, "test-only-key", now=now)

        self.assertEqual(http.call_count, 2)
        self.assertEqual(
            http.call_args_list[1].args[0],
            f"{KEY_USAGE_URL}?from=2026-11-16&to=2026-11-20",
        )
        self.assertEqual([r.model_id for r in rows], ["weeklyInputTokens", "weeklyKeyInputTokens", "dailyImages"])
        self.assertEqual(rows[1].model_label, "My key (weekly)")
        self.assertEqual(rows[1].percent_used, 50.0)
        self.assertEqual(rows[1].secondary_label, "2.5M / 5M")
        self.assertEqual(rows[1].resets_at, rows[0].resets_at)

    def test_rejects_usage_that_is_not_scoped_to_current_key(self):
        rows = parse_payload(
            PAYLOAD, instance("nanogpt_sub"), key_limit=5_000_000,
            key_usage={**KEY_PAYLOAD, "scope": "account"},
        )
        self.assertEqual(rows[1].status, "error")

    def test_weekly_key_cap_parsing_and_error_isolation(self):
        self.assertIsNone(parse_token_cap(""))
        self.assertIsNone(parse_token_cap("0"))
        self.assertEqual(parse_token_cap("5M"), 5_000_000.0)
        self.assertEqual(parse_token_cap("5,000,000"), 5_000_000.0)
        self.assertEqual(parse_token_cap("500k"), 500_000.0)
        with self.assertRaises(ProviderError):
            parse_token_cap("abc")
        with self.assertRaises(ProviderError):
            parse_token_cap("-5M")

        inst = instance("nanogpt_sub", "Harry", settings={"weekly_key_limit": "5M"})
        with patch(
            "providers.nanogpt_sub.http_json",
            side_effect=[PAYLOAD, ProviderError(ProviderError.NETWORK, "Offline")],
        ):
            rows = NanoGPTSubscriptionKind().fetch(
                inst, "test-only-key", now=datetime(2026, 11, 20, tzinfo=timezone.utc)
            )
        self.assertEqual(rows[0].status, "ok")
        self.assertEqual(rows[1].model_id, "weeklyKeyInputTokens")
        self.assertEqual(rows[1].status, "error")
        self.assertEqual(rows[1].reason, "Offline")
        self.assertEqual(rows[2].status, "ok")

    def test_invalid_one_quota_does_not_hide_the_other(self):
        rows = parse_payload({**PAYLOAD, "weeklyInputTokens": {}}, instance("nanogpt_sub"))
        self.assertEqual(rows[0].status, "error")
        self.assertEqual(rows[1].percent_used, 0)
        self.assertEqual(parse_payload({"active": False}, instance("nanogpt_sub"))[0].status, "no_data")


if __name__ == "__main__":
    unittest.main()
