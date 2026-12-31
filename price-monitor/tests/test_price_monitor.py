#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for the deterministic price-monitor rules.

Run: python3 -m unittest discover -s price-monitor/tests -v
"""
from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import jd_mobile  # noqa: E402
from jd_mobile import compact, extract_price, extract_title, fetch_with_retries, parse_item_page  # noqa: E402
from publish import apply_run, empty_diff, initial_prices  # noqa: E402
from validate import (  # noqa: E402
    evaluate,
    exceeds_anomaly_threshold,
    exceeds_update_threshold,
    title_check,
)

NOW1 = "2026-12-31T03:30:00+08:00"
NOW2 = "2027-01-01T03:30:00+08:00"
NOW3 = "2027-01-02T03:30:00+08:00"


def item(iid="cpu-12400f", **overrides):
    base = {
        "id": iid,
        "category": "cpu",
        "name": "Intel 酷睿 i5-12400F",
        "baseline_price": 949,
        "tracked": True,
        "jd_sku": "100031035610",
        "jd_url": "https://item.jd.com/100031035610.html",
        "min_price": 100,
        "max_price": 20000,
        "verify": {
            "all": [["intel", "英特尔"], ["12400f"]],
            "exclude": ["12490f", "12600kf", "13400f"],
        },
    }
    base.update(overrides)
    return base


def catalog(*items):
    return {
        "schema_version": 1,
        "items": [
            *items,
            {
                "id": "gpu-igpu",
                "category": "gpu",
                "name": "使用 CPU 核显输出",
                "baseline_price": 0,
                "tracked": False,
                "jd_sku": None,
                "min_price": 0,
                "max_price": 0,
                "verify": {"all": [], "exclude": []},
            },
        ],
    }


def obs(price, title="英特尔（Intel）酷睿12代 i5处理器12400F 6核12线程 台式机CPU", **overrides):
    base = {
        "ok": True,
        "http_status": 200,
        "final_url": "https://item.m.jd.com/product/100031035610.html",
        "title": title,
        "price": price,
        "error": None,
        "detail": "",
    }
    base.update(overrides)
    return base


class JDMobileParsingTests(unittest.TestCase):
    def test_fixture_price_and_title(self):
        page = (ROOT / "tests" / "fixtures" / "jd_mobile_sample.html").read_text(encoding="utf-8")
        self.assertEqual(extract_price(page), 949.0)
        self.assertIn("i5处理器12400F", extract_title(page))
        parsed = parse_item_page(page, final_url="https://item.m.jd.com/product/100031035610.html")
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["price"], 949.0)

    def test_price_zero_is_rejected(self):
        page = '<title>测试</title><script>x={"priceFloor":{"ext":{"jdPrice":"0.00"}}}</script>'
        parsed = parse_item_page(page)
        self.assertFalse(parsed["ok"])
        self.assertEqual(parsed["error"], "price_invalid")

    def test_price_missing_is_rejected(self):
        parsed = parse_item_page("<title>测试商品</title><script>x=1;</script>")
        self.assertFalse(parsed["ok"])
        self.assertEqual(parsed["error"], "price_missing")

    def test_missing_price_never_returns_other_prices(self):
        page = (
            '<title>测试商品</title>'
            '<script>x={"other":{"jdPrice":"12.00"},"priceFloor":{"ext":{"noPrice":"12.00"}}}</script>'
        )
        self.assertIsNone(extract_price(page))

    def test_blocked_page(self):
        parsed = parse_item_page("<title>京东验证</title>", final_url="https://cfe.m.jd.com/risk_handler/xxx")
        self.assertFalse(parsed["ok"])
        self.assertEqual(parsed["error"], "blocked")

    def test_compact_strips_separators(self):
        self.assertEqual(compact("Intel i5-12400F（盒装）"), "inteli512400f盒装")


def fake_fetch(error_sequence):
    """Build a stub that returns errors until the sequence is exhausted."""
    calls = []
    def _fake(sku, timeout=30, user_agent=None):
        calls.append(user_agent)
        if len(calls) <= len(error_sequence):
            err = error_sequence[len(calls) - 1]
            if err:
                return {"ok": False, "error": err, "http_status": 200, "final_url": "", "title": "京东验证", "price": None, "detail": err}
        return {"ok": True, "error": None, "http_status": 200, "final_url": "https://item.m.jd.com/product/" + sku + ".html", "title": "测试商品", "price": 99.0, "detail": ""}
    return _fake, calls


class FetchRetryTests(unittest.TestCase):
    def test_rotates_ua_and_stops_on_success(self):
        fake, calls = fake_fetch(["blocked", "blocked"])
        with patch.object(jd_mobile, "fetch_jd_item", side_effect=fake), patch.object(jd_mobile.time, "sleep") as sleeper:
            res = fetch_with_retries("100000000001", attempts=4, cooldown=0)
        self.assertTrue(res["ok"])
        self.assertEqual(res["attempts"], 3)
        self.assertEqual(len(calls), 3)
        self.assertNotEqual(calls[0], calls[1])
        self.assertEqual(sleeper.call_count, 2)
        self.assertEqual(res["attempt_log"], ["safari:blocked", "android:blocked"])

    def test_persistent_blocked_stops_at_max_attempts(self):
        fake, calls = fake_fetch(["blocked", "blocked", "blocked", "blocked", "blocked"])
        with patch.object(jd_mobile, "fetch_jd_item", side_effect=fake), patch.object(jd_mobile.time, "sleep"):
            res = fetch_with_retries("100000000001", attempts=4, cooldown=0)
        self.assertFalse(res["ok"])
        self.assertEqual(res["attempts"], 4)
        self.assertEqual(len(calls), 4)

    def test_non_retryable_error_does_not_retry(self):
        fake, calls = fake_fetch(["invalid_sku"])
        with patch.object(jd_mobile, "fetch_jd_item", side_effect=fake), patch.object(jd_mobile.time, "sleep") as sleeper:
            res = fetch_with_retries("abc", attempts=4, cooldown=0)
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"], "invalid_sku")
        self.assertEqual(len(calls), 1)
        sleeper.assert_not_called()


class ThresholdTests(unittest.TestCase):
    def test_exact_half_percent_does_not_update(self):
        self.assertFalse(exceeds_update_threshold(100000, 100500))
        self.assertFalse(exceeds_update_threshold(100000, 99500))

    def test_above_half_percent_updates(self):
        self.assertTrue(exceeds_update_threshold(100000, 100501))
        self.assertTrue(exceeds_update_threshold(100000, 99499))

    def test_exact_30_percent_is_not_anomaly(self):
        self.assertFalse(exceeds_anomaly_threshold(100000, 130000))
        self.assertFalse(exceeds_anomaly_threshold(100000, 70000))

    def test_over_30_percent_is_anomaly(self):
        self.assertTrue(exceeds_anomaly_threshold(100000, 130001))
        self.assertTrue(exceeds_anomaly_threshold(100000, 69999))


class EvaluateTests(unittest.TestCase):
    def setUp(self):
        self.it = item()
        self.entry = {"price": 949, "source": "reference", "status": "reference"}

    def test_title_pass_and_fail(self):
        ok, _ = title_check(self.it, "英特尔酷睿 i5-12400F 盒装")
        self.assertTrue(ok)
        bad, detail = title_check(self.it, "英特尔酷睿 i5-12490F 盒装")
        self.assertFalse(bad)
        self.assertIn("12400f", detail)

    def test_initial_live_price_is_accepted(self):
        r = evaluate(self.it, self.entry, obs(929), NOW1)
        self.assertEqual(r["action"], "initial")
        self.assertEqual(r["price_after"], 929)
        self.assertEqual(r["change_pct"], round((929 - 949) / 949 * 100, 4))

    def test_live_price_above_half_updates(self):
        entry = {"price": 1000, "source": "jd-mobile", "status": "ok"}
        r = evaluate(self.it, entry, obs(1006), NOW1)
        self.assertEqual(r["action"], "updated")
        self.assertEqual(r["price_after"], 1006)

    def test_live_price_at_half_percent_unchanged(self):
        entry = {"price": 1000, "source": "jd-mobile", "status": "ok"}
        r = evaluate(self.it, entry, obs(1005), NOW1)
        self.assertEqual(r["action"], "unchanged")
        self.assertEqual(r["price_after"], 1000)

    def test_large_change_goes_to_review(self):
        entry = {"price": 1000, "source": "jd-mobile", "status": "ok"}
        r = evaluate(self.it, entry, obs(1400), NOW1)
        self.assertEqual(r["action"], "pending_review")
        self.assertEqual(r["price_after"], 1000)
        self.assertIn("30%", r["detail"])

    def test_zero_price_is_rejected(self):
        r = evaluate(self.it, {"price": 949, "source": "jd-mobile"}, obs(0), NOW1)
        self.assertEqual(r["action"], "failed")
        self.assertEqual(r["reason"], "price_invalid")

    def test_out_of_bounds_is_rejected(self):
        r = evaluate(self.it, {"price": 949, "source": "jd-mobile"}, obs(50), NOW1)
        self.assertEqual(r["action"], "failed")
        self.assertEqual(r["reason"], "price_out_of_bounds")

    def test_title_mismatch_is_rejected(self):
        r = evaluate(self.it, {"price": 949, "source": "jd-mobile"}, obs(929, title="i5-12490F 盒装"), NOW1)
        self.assertEqual(r["action"], "failed")
        self.assertEqual(r["reason"], "title_mismatch")

    def test_network_failure_keeps_price_semantics(self):
        r = evaluate(self.it, {"price": 929, "source": "jd-mobile"}, {"ok": False, "error": "network_error"}, NOW1)
        self.assertEqual(r["action"], "failed")
        self.assertEqual(r["price_after"], 929)


class PublishTests(unittest.TestCase):
    def setUp(self):
        self.cat = catalog(item())
        self.prices = initial_prices(self.cat, NOW1)

    def test_initial_run_sets_live_and_keeps_no_false_diff(self):
        prices, diff, report, changes = apply_run(
            self.cat, self.prices, {"cpu-12400f": obs(949)}, NOW1
        )
        self.assertEqual(changes, [])
        self.assertEqual(diff["count"], 0)
        self.assertEqual(prices["live_entries"], 1)
        self.assertEqual(prices["prices"]["cpu-12400f"]["source"], "jd-mobile")
        self.assertEqual(prices["prices"]["cpu-12400f"]["status"], "ok")
        self.assertEqual(prices["prices"]["gpu-igpu"]["status"], "not_tracked")
        self.assertEqual(report["summary"]["success"], 1)

    def test_first_live_price_below_30_percent_but_different_is_recorded(self):
        prices, diff, report, changes = apply_run(
            self.cat, self.prices, {"cpu-12400f": obs(929)}, NOW1
        )
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0]["kind"], "initial")
        self.assertEqual(changes[0]["old_price"], 949)
        self.assertEqual(changes[0]["new_price"], 929)
        self.assertEqual(prices["prices"]["cpu-12400f"]["price"], 929)
        self.assertEqual(diff["count"], 1)

    def test_updated_then_unchanged_then_idempotent(self):
        prices, diff, report, changes = apply_run(self.cat, self.prices, {"cpu-12400f": obs(949)}, NOW1)
        prices, diff, report, changes = apply_run(
            self.cat, prices, {"cpu-12400f": obs(929)}, NOW2
        )
        self.assertEqual(changes[0]["kind"], "updated")
        self.assertEqual(prices["prices"]["cpu-12400f"]["price"], 929)
        self.assertEqual(prices["updated_at"], NOW2)
        # Same observation again: no diff, price metadata keeps previous change.
        prices2, diff2, report2, changes2 = apply_run(
            self.cat, prices, {"cpu-12400f": obs(929)}, NOW3
        )
        self.assertEqual(changes2, [])
        self.assertEqual(diff2["count"], 0)
        self.assertEqual(prices2["prices"]["cpu-12400f"]["price"], 929)
        self.assertEqual(prices2["prices"]["cpu-12400f"]["previous_price"], 949)
        self.assertEqual(prices2["updated_at"], NOW2)
        self.assertEqual(prices2["last_checked_at"], NOW3)
        self.assertEqual(report2["summary"]["unchanged"], 1)

    def test_anomaly_keeps_old_price_and_marks_review(self):
        prices, _, _, _ = apply_run(self.cat, self.prices, {"cpu-12400f": obs(949)}, NOW1)
        before = copy.deepcopy(prices)
        prices, diff, report, changes = apply_run(
            self.cat, prices, {"cpu-12400f": obs(1400)}, NOW2
        )
        self.assertEqual(changes, [])
        self.assertEqual(diff["count"], 0)
        entry = prices["prices"]["cpu-12400f"]
        self.assertEqual(entry["price"], 949)
        self.assertEqual(entry["status"], "pending_review")
        self.assertIn("30%", entry["last_error"])
        self.assertEqual(report["summary"]["pending_review"], 1)
        self.assertEqual(prices["pending_review_entries"], 1)
        self.assertEqual(before["prices"]["cpu-12400f"]["status"], "ok")

    def test_failure_keeps_old_price_and_status_failed(self):
        prices, _, _, _ = apply_run(self.cat, self.prices, {"cpu-12400f": obs(949)}, NOW1)
        prices, diff, report, changes = apply_run(
            self.cat,
            prices,
            {"cpu-12400f": {"ok": False, "error": "network_error", "detail": "timeout"}},
            NOW2,
        )
        self.assertEqual(changes, [])
        entry = prices["prices"]["cpu-12400f"]
        self.assertEqual(entry["price"], 949)
        self.assertEqual(entry["status"], "failed")
        self.assertEqual(entry["last_error"], "timeout")
        self.assertEqual(diff["count"], 0)
        self.assertEqual(report["summary"]["failed"], 1)

    def test_unmapped_keeps_reference(self):
        cat = catalog(item(jd_sku=None))
        prices = initial_prices(cat, NOW1)
        prices, diff, report, changes = apply_run(cat, prices, {}, NOW1)
        self.assertEqual(prices["prices"]["cpu-12400f"]["price"], 949)
        self.assertEqual(prices["prices"]["cpu-12400f"]["source"], "reference")
        self.assertEqual(prices["prices"]["cpu-12400f"]["status"], "unmapped")
        self.assertEqual(report["summary"]["unmapped"], 1)
        self.assertEqual(prices["unmapped_entries"], 1)

    def test_prices_json_has_all_entries(self):
        prices, _, _, _ = apply_run(self.cat, self.prices, {"cpu-12400f": obs(929)}, NOW1)
        self.assertEqual(set(prices["prices"]), {"cpu-12400f", "gpu-igpu"})
        self.assertEqual(prices["total_entries"], 2)
        self.assertEqual(prices["tracked_entries"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
