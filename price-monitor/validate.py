#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pure validation and decision rules for the price monitor."""
from __future__ import annotations

from typing import Any

from jd_mobile import compact

# Price changes are compared to the last PUBLISHED price, not the last raw
# observation.  This prevents slow cumulative drift and keeps the site stable.
UPDATE_THRESHOLD_RATIO = 0.005   # strictly greater than 0.5%
ANOMALY_THRESHOLD_RATIO = 0.30   # strictly greater than 30% vs a live price


def title_check(item: dict[str, Any], title: str) -> tuple[bool, str]:
    """Return (ok, detail).  Every ``verify.all`` group needs one match in the
    title; no ``verify.exclude`` token may appear."""
    verify = item.get("verify") or {}
    text = compact(title)
    if not text:
        return False, "京东页面标题为空"
    groups = verify.get("all") or []
    for group in groups:
        tokens = group if isinstance(group, list) else [group]
        if not tokens:
            continue
        if not any(compact(tok) in text for tok in tokens):
            return False, "标题缺少校验词：" + " / ".join(str(x) for x in tokens)
    for bad in verify.get("exclude") or []:
        bad_s = compact(bad)
        if bad_s and bad_s in text:
            return False, "标题出现排除词：" + str(bad)
    return True, ""


def money_to_cents(value: Any) -> int | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number:  # NaN
        return None
    # Guard against absurd floating values while keeping normal JD prices.
    if number > 1e9 or number < -1e9:
        return None
    return int(round(number * 100))


def cents_to_money(cents: int) -> int | float:
    if cents % 100 == 0:
        return cents // 100
    return round(cents / 100, 2)


def pct_change(old_cents: int, new_cents: int) -> float:
    if old_cents <= 0:
        return 0.0
    return round((new_cents - old_cents) / old_cents * 100, 4)


def exceeds_update_threshold(old_cents: int, new_cents: int) -> bool:
    """Strictly greater than 0.5%, using integer cents to avoid float drift."""
    if old_cents <= 0:
        return new_cents > 0
    return abs(new_cents - old_cents) * 200 > old_cents


def exceeds_anomaly_threshold(old_cents: int, new_cents: int) -> bool:
    """Strictly greater than 30% vs the published live price."""
    if old_cents <= 0:
        return True
    return abs(new_cents - old_cents) * 100 > old_cents * 30


def evaluate(item: dict[str, Any], entry: dict[str, Any], observation: dict[str, Any] | None, now_iso: str) -> dict[str, Any]:
    """Classify one observation.

    Returns a result dict with ``action`` one of:
    not_tracked, unmapped, failed, pending_review, initial, updated, unchanged.
    """
    base: dict[str, Any] = {
        "id": item["id"],
        "jd_sku": item.get("jd_sku"),
        "category": item.get("category"),
        "action": "failed",
        "reason": None,
        "detail": "",
        "previous_price": entry.get("price"),
        "observed_price": None,
        "price_after": entry.get("price"),
        "change_pct": None,
        "title": "",
        "http_status": None,
        "checked_at": now_iso,
    }
    if not item.get("tracked"):
        base["action"] = "not_tracked"
        base["detail"] = "功能选项，不抓价"
        return base
    if not item.get("jd_sku"):
        base["action"] = "unmapped"
        base["reason"] = "unmapped"
        base["detail"] = "尚未绑定京东 SKU，保留内置参考价"
        return base
    obs = observation or {}
    base["http_status"] = obs.get("http_status")
    base["title"] = obs.get("title") or ""
    if not obs.get("ok"):
        base["action"] = "failed"
        base["reason"] = obs.get("error") or "observation_missing"
        base["detail"] = obs.get("detail") or "未取得有效价格观测"
        return base

    title_ok, title_detail = title_check(item, base["title"])
    if not title_ok:
        base["action"] = "failed"
        base["reason"] = "title_mismatch"
        base["detail"] = title_detail
        return base

    new_cents = money_to_cents(obs.get("price"))
    if new_cents is None or new_cents <= 0:
        base["action"] = "failed"
        base["reason"] = "price_invalid"
        base["detail"] = "价格不是有效的正数"
        return base
    base["observed_price"] = cents_to_money(new_cents)

    lo = money_to_cents(item.get("min_price"))
    hi = money_to_cents(item.get("max_price"))
    if lo is not None and hi is not None and (new_cents < lo or new_cents > hi):
        base["action"] = "failed"
        base["reason"] = "price_out_of_bounds"
        base["detail"] = f"价格 {cents_to_money(new_cents)} 超出安全区间 {cents_to_money(lo)}–{cents_to_money(hi)}"
        return base

    old_cents = money_to_cents(entry.get("price"))
    if old_cents is None:
        old_cents = 0
    if entry.get("source") != "jd-mobile" or old_cents <= 0:
        # First valid live observation for this SKU.  The embedded values are
        # estimates, so a large first difference is published only after the
        # SKU/title/bounds have all been validated.
        base["action"] = "initial"
        base["change_pct"] = pct_change(old_cents, new_cents) if old_cents > 0 else None
        base["price_after"] = cents_to_money(new_cents)
        return base

    if exceeds_anomaly_threshold(old_cents, new_cents):
        base["action"] = "pending_review"
        base["reason"] = "price_change_gt_30pct"
        base["detail"] = (
            f"相对已发布价变动 {pct_change(old_cents, new_cents)}%，超过 30% 异常阈值，保留旧价待人工复核"
        )
        base["change_pct"] = pct_change(old_cents, new_cents)
        return base

    base["change_pct"] = pct_change(old_cents, new_cents)
    if exceeds_update_threshold(old_cents, new_cents):
        base["action"] = "updated"
        base["price_after"] = cents_to_money(new_cents)
    else:
        base["action"] = "unchanged"
        base["price_after"] = cents_to_money(old_cents)
    return base


def observation_from_fetch(sku: str, fetched: dict[str, Any]) -> dict[str, Any]:
    """Shape a fetch result before storing it in logs/tests."""
    return {
        "ok": bool(fetched.get("ok")),
        "http_status": fetched.get("http_status"),
        "final_url": fetched.get("final_url") or "",
        "title": fetched.get("title") or "",
        "price": fetched.get("price"),
        "error": fetched.get("error"),
        "detail": fetched.get("detail") or "",
    }
