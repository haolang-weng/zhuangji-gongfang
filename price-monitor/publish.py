#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Merge validated price observations into small, diff-only data files."""
from __future__ import annotations

from copy import deepcopy
from typing import Any

from validate import (
    cents_to_money,
    evaluate,
    money_to_cents,
)

SOURCE_ID = "jd-mobile-public"
SOURCE_LABEL = "京东商品页公开展示价（不含优惠券、PLUS、地区补贴）"
SCHEMA_VERSION = 1


def _entry_for(item: dict[str, Any]) -> dict[str, Any]:
    tracked = bool(item.get("tracked"))
    return {
        "price": item.get("baseline_price") if tracked else 0,
        "source": "reference" if tracked else "none",
        "status": "reference" if tracked else "not_tracked",
        "observed_at": None,
        "checked_at": None,
        "previous_price": None,
        "change_pct": None,
        "last_error": None,
    }


def _meta_counts(catalog: dict[str, Any], prices: dict[str, Any]) -> dict[str, int]:
    entries = prices.get("prices") or {}
    tracked_ids = [it["id"] for it in catalog.get("items", []) if it.get("tracked")]
    mapped = [it for it in catalog.get("items", []) if it.get("tracked") and it.get("jd_sku")]
    live = 0
    for i in tracked_ids:
        e = entries.get(i) or {}
        try:
            price = float(e.get("price") or 0)
        except (TypeError, ValueError):
            price = 0
        if e.get("source") == "jd-mobile" and price > 0:
            live += 1
    return {
        "total_entries": len(catalog.get("items", [])),
        "tracked_entries": len(tracked_ids),
        "mapped_entries": len(mapped),
        "live_entries": live,
    }


def initial_prices(catalog: dict[str, Any], now_iso: str) -> dict[str, Any]:
    """Seed prices.json from the embedded reference prices.

    No live price is claimed before a successful real observation.
    """
    entries = {}
    for item in catalog.get("items", []):
        entries[item["id"]] = _entry_for(item)
    doc: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "source": SOURCE_ID,
        "source_label": SOURCE_LABEL,
        "currency": "CNY",
        "generated_at": now_iso,
        "updated_at": now_iso,
        "last_checked_at": None,
        "prices": entries,
    }
    doc.update(_meta_counts(catalog, doc))
    doc["failed_entries"] = 0
    doc["pending_review_entries"] = 0
    doc["unmapped_entries"] = sum(
        1 for it in catalog.get("items", []) if it.get("tracked") and not it.get("jd_sku")
    )
    return doc


def empty_diff(now_iso: str | None = None) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "updated_at": now_iso,
        "count": 0,
        "changes": [],
    }


def empty_report(now_iso: str) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "report_time": now_iso,
        "source": SOURCE_ID,
        "source_label": SOURCE_LABEL,
        "summary": {
            "tracked": 0,
            "attempted": 0,
            "success": 0,
            "changed": 0,
            "initial": 0,
            "updated": 0,
            "unchanged": 0,
            "pending_review": 0,
            "failed": 0,
            "unmapped": 0,
        },
        "items": [],
    }


def apply_run(
    catalog: dict[str, Any],
    prices_doc: dict[str, Any],
    observations: dict[str, dict[str, Any] | None],
    now_iso: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """Apply one run.

    Returns (prices_doc, diff_doc, report_doc, history_records).
    The caller writes the files atomically and appends history records only
    for actual price changes.
    """
    prices = deepcopy(prices_doc or initial_prices(catalog, now_iso))
    prices.setdefault("prices", {})
    for item in catalog.get("items", []):
        prices["prices"].setdefault(item["id"], _entry_for(item))

    results: list[dict[str, Any]] = []
    changes: list[dict[str, Any]] = []
    summary = {
        "tracked": 0, "attempted": 0, "success": 0, "changed": 0,
        "initial": 0, "updated": 0, "unchanged": 0, "pending_review": 0,
        "failed": 0, "unmapped": 0,
    }

    for item in catalog.get("items", []):
        iid = item["id"]
        entry = prices["prices"][iid]
        tracked = bool(item.get("tracked"))
        if not tracked:
            res = evaluate(item, entry, None, now_iso)
            results.append({**res, "price_after": entry.get("price")})
            continue
        summary["tracked"] += 1
        if not item.get("jd_sku"):
            entry["status"] = "unmapped"
            entry["checked_at"] = now_iso
            entry["last_error"] = "未绑定京东 SKU"
            res = evaluate(item, entry, None, now_iso)
            results.append({**res, "price_after": entry.get("price")})
            summary["unmapped"] += 1
            continue

        summary["attempted"] += 1
        obs = observations.get(iid)
        res = evaluate(item, entry, obs, now_iso)
        action = res["action"]
        old_price = entry.get("price")
        old_cents = money_to_cents(old_price) or 0
        new_cents = money_to_cents(res.get("observed_price"))
        entry["checked_at"] = now_iso

        if action in ("initial", "updated", "unchanged"):
            summary["success"] += 1
            summary[action] += 1
            entry["source"] = "jd-mobile"
            entry["status"] = "ok"
            entry["last_error"] = None
            entry["observed_at"] = now_iso
            if action in ("initial", "updated"):
                # evaluate() guarantees a valid observed price for both
                # actions, so new_cents is always a positive int here.
                assert new_cents is not None
                entry["price"] = cents_to_money(new_cents)
                entry["previous_price"] = old_price
                entry["change_pct"] = res.get("change_pct")
                # Keep history/diff strictly for real price changes. The
                # first live observation that equals the reference is a
                # source transition only, recorded in the report.
                if action == "updated" or old_cents != new_cents:
                    rec = {
                        "id": iid,
                        "jd_sku": item.get("jd_sku"),
                        "category": item.get("category"),
                        "kind": action,
                        "old_price": old_price,
                        "new_price": entry["price"],
                        "change_pct": res.get("change_pct"),
                        "observed_at": now_iso,
                        "source": "jd-mobile",
                    }
                    changes.append(rec)
                    summary["changed"] += 1
            # For unchanged, price and previous change metadata remain intact.
            if entry["status"] == "ok":
                res["price_after"] = entry["price"]
        elif action == "pending_review":
            entry["status"] = "pending_review"
            entry["last_error"] = res.get("detail") or "价格异常待复核"
            summary["pending_review"] += 1
            res["price_after"] = old_price
        else:
            entry["status"] = "failed"
            entry["last_error"] = res.get("detail") or res.get("reason") or "采集失败"
            summary["failed"] += 1
            res["price_after"] = old_price
        results.append(res)

    # Metadata is updated every run (last_checked_at), while updated_at only
    # changes when at least one price was actually published/verified live.
    prices["schema_version"] = SCHEMA_VERSION
    prices["source"] = SOURCE_ID
    prices["source_label"] = SOURCE_LABEL
    prices["currency"] = "CNY"
    prices["generated_at"] = now_iso
    prices["last_checked_at"] = now_iso
    if summary["initial"] or summary["updated"]:
        prices["updated_at"] = now_iso
    counts = _meta_counts(catalog, prices)
    prices.update(counts)
    prices["failed_entries"] = summary["failed"]
    prices["pending_review_entries"] = summary["pending_review"]
    prices["unmapped_entries"] = summary["unmapped"]

    diff = {
        "schema_version": SCHEMA_VERSION,
        "updated_at": now_iso,
        "count": len(changes),
        "changes": changes,
    }
    report = {
        "schema_version": SCHEMA_VERSION,
        "report_time": now_iso,
        "source": SOURCE_ID,
        "source_label": SOURCE_LABEL,
        "summary": summary,
        "items": results,
    }
    return prices, diff, report, changes
