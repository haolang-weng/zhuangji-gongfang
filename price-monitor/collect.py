#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Collect public JD prices, validate them, and write small diff-only files.

Run locally (network must be able to reach item.m.jd.com):
    python3 price-monitor/collect.py --delay 1.0
Seed reference data without network:
    python3 price-monitor/collect.py --init-only
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from jd_mobile import RETRYABLE_ERRORS, fetch_with_retries  # noqa: E402
from publish import (  # noqa: E402
    SOURCE_ID,
    SOURCE_LABEL,
    apply_run,
    empty_diff,
    empty_report,
    initial_prices,
)
from validate import observation_from_fetch  # noqa: E402

TZ = ZoneInfo("Asia/Shanghai")


def now_iso() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def write_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def load_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def validate_catalog(catalog: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    seen = set()
    for item in catalog.get("items", []):
        iid = item.get("id")
        if not iid:
            errors.append("catalog item missing id")
            continue
        if iid in seen:
            errors.append(f"duplicate catalog id: {iid}")
        seen.add(iid)
        if item.get("tracked"):
            if item.get("baseline_price") is None:
                errors.append(f"{iid}: missing baseline_price")
            if item.get("jd_sku"):
                verify = item.get("verify") or {}
                if not verify.get("all"):
                    errors.append(f"{iid}: mapped item missing verify.all rules")
            lo, hi = item.get("min_price"), item.get("max_price")
            if not isinstance(lo, (int, float)) or not isinstance(hi, (int, float)) or lo <= 0 or hi < lo:
                errors.append(f"{iid}: invalid min/max price bounds")
    return errors


def _report_markdown(report: dict[str, Any], prices: dict[str, Any]) -> str:
    s = report["summary"]
    lines = [
        "## 装机工坊每日价格更新",
        "",
        f"- 运行时间：北京时间 {report['report_time']}",
        f"- 已抓取：{s['attempted']} 款；成功：{s['success']}；更新价格：{s['changed']}；"
        f"未变/低于阈值：{s['unchanged']}；待复核：{s['pending_review']}；失败：{s['failed']}；未绑定：{s['unmapped']}",
        f"- 已上线实时价：{prices.get('live_entries', 0)} / {prices.get('tracked_entries', 0)}；"
        f"上次实际改价：{prices.get('updated_at') or '暂无'}",
        "",
    ]
    changes = [r for r in report["items"] if r["action"] in ("initial", "updated") and r.get("previous_price") != r.get("price_after")]
    if changes:
        lines += ["### 本次价格变化", "", "| 配件 | 旧价 | 新价 | 变动 |", "|---|---:|---:|---:|"]
        for r in changes[:40]:
            pct = r.get("change_pct")
            pct_s = f"{pct:+.2f}%" if isinstance(pct, (int, float)) else "-"
            lines.append(f"| {r['id']} | ¥{r['previous_price']} | ¥{r['price_after']} | {pct_s} |")
        lines.append("")
    bad = [r for r in report["items"] if r["action"] in ("failed", "pending_review")]
    if bad:
        lines += ["### 未更新（保留上次有效价）", ""]
        for r in bad[:60]:
            lines.append(f"- `{r['id']}`：{r.get('reason') or r['action']} — {r.get('detail') or ''}")
        lines.append("")
    return "\n".join(lines) + "\n"


def append_logs(log_dir: Path, now: str, report: dict[str, Any]) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / (now[:10] + ".jsonl")
    with log_path.open("a", encoding="utf-8") as fh:
        for r in report.get("items", []):
            rec = {**r, "logged_at": now, "source": SOURCE_ID}
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        fh.write(json.dumps({"logged_at": now, "summary": report.get("summary")}, ensure_ascii=False) + "\n")
    return log_path


def append_history(history_dir: Path, now: str, changes: list[dict[str, Any]]) -> Path | None:
    if not changes:
        return None
    history_dir.mkdir(parents=True, exist_ok=True)
    path = history_dir / (now[:7] + ".jsonl")
    with path.open("a", encoding="utf-8") as fh:
        for rec in changes:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="装机工坊每日价格采集")
    parser.add_argument("--root", default=str(HERE.parent), help="数据根目录（默认是 price-monitor 的上一级）")
    parser.add_argument("--catalog", default=None, help="catalog.json 路径")
    parser.add_argument("--init-only", action="store_true", help="只按内置参考价初始化数据文件，不联网")
    parser.add_argument("--delay", type=float, default=1.0, help="每个 SKU 之间的等待秒数")
    parser.add_argument("--timeout", type=int, default=30, help="单个请求超时秒数")
    parser.add_argument("--attempts", type=int, default=4, help="单 SKU 最多低频尝试次数（含首次，2–4）")
    parser.add_argument("--second-pass-cooldown", type=float, default=60.0, help="第二轮重试前冷却秒数；设为负值可关闭第二轮")
    parser.add_argument("--second-pass-attempts", type=int, default=4, help="第二轮单 SKU 最多尝试次数")
    parser.add_argument("--now", default=None, help="测试用固定时间（ISO 8601）")
    parser.add_argument("--no-write", action="store_true", help="只抓取与校验，不写数据文件（排障用）")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    catalog_path = Path(args.catalog).resolve() if args.catalog else root / "price-monitor" / "catalog.json"
    catalog = load_json(catalog_path)
    if not isinstance(catalog, dict) or not catalog.get("items"):
        print("ERROR: catalog not found or empty:", catalog_path, file=sys.stderr)
        return 2
    errors = validate_catalog(catalog)
    if errors:
        print("ERROR: catalog validation failed:", file=sys.stderr)
        for e in errors[:30]:
            print("  -", e, file=sys.stderr)
        return 2

    prices_path = root / "prices.json"
    diff_path = root / "price-diff.json"
    report_path = root / "price-report.json"
    history_dir = root / "price-history"
    log_dir = root / "price-monitor" / "logs"
    now = args.now or now_iso()

    if args.init_only:
        prices = initial_prices(catalog, now)
        diff = empty_diff(now)
        report = empty_report(now)
        report["summary"]["tracked"] = sum(1 for it in catalog["items"] if it.get("tracked"))
        report["summary"]["unmapped"] = sum(
            1 for it in catalog["items"] if it.get("tracked") and not it.get("jd_sku")
        )
        write_json_atomic(prices_path, prices)
        write_json_atomic(diff_path, diff)
        write_json_atomic(report_path, report)
        print(f"Initialized reference data: {prices['tracked_entries']} tracked, {prices['mapped_entries']} mapped")
        return 0

    existing_prices = load_json(prices_path)
    if not isinstance(existing_prices, dict):
        existing_prices = initial_prices(catalog, now)

    tracked = [it for it in catalog["items"] if it.get("tracked") and it.get("jd_sku")]
    print(f"Fetching {len(tracked)} JD public mobile pages (delay {args.delay}s)...", flush=True)
    observations: dict[str, dict[str, Any]] = {}
    for idx, item in enumerate(tracked, 1):
        sku = str(item["jd_sku"])
        fetched = fetch_with_retries(sku, attempts=args.attempts, timeout=args.timeout)
        observations[item["id"]] = observation_from_fetch(sku, fetched)
        mark = "OK" if fetched.get("ok") else "FAIL:" + str(fetched.get("error"))
        tries = fetched.get("attempts", 1)
        print(
            f"[{idx:02d}/{len(tracked):02d}] {item['id']} ({sku}) {mark} price={fetched.get('price')} attempts={tries}",
            flush=True,
        )
        if idx < len(tracked) and args.delay > 0:
            time.sleep(args.delay)

    # Second pass: after a longer cooldown, retry only transient failures.
    # Persistent risk-control pages remain failures; no captcha bypass or
    # proxy rotation is attempted.
    if args.second_pass_cooldown >= 0 and args.second_pass_attempts > 0:
        retry_items = [
            it for it in tracked
            if not (observations.get(it["id"]) or {}).get("ok")
            and (observations.get(it["id"]) or {}).get("error") in RETRYABLE_ERRORS
        ]
        if retry_items:
            print(
                f"Second pass: {len(retry_items)} transient failures; cooling down {args.second_pass_cooldown:g}s...",
                flush=True,
            )
            if args.second_pass_cooldown > 0:
                time.sleep(args.second_pass_cooldown)
            for idx, item in enumerate(retry_items, 1):
                iid = item["id"]
                sku = str(item["jd_sku"])
                before = (observations.get(iid) or {}).get("error")
                fetched = fetch_with_retries(
                    sku,
                    attempts=args.second_pass_attempts,
                    timeout=args.timeout,
                    cooldown=2.6,
                )
                observations[iid] = observation_from_fetch(sku, fetched)
                mark = "OK" if fetched.get("ok") else "FAIL:" + str(fetched.get("error"))
                print(
                    f"[retry {idx:02d}/{len(retry_items):02d}] {iid} ({sku}) {mark} "
                    f"price={fetched.get('price')} attempts={fetched.get('attempts', 1)} (was {before})",
                    flush=True,
                )
                if idx < len(retry_items) and args.delay > 0:
                    time.sleep(args.delay)

    prices, diff, report, changes = apply_run(catalog, existing_prices, observations, now)

    if not args.no_write:
        write_json_atomic(prices_path, prices)
        write_json_atomic(diff_path, diff)
        write_json_atomic(report_path, report)
        hist = append_history(history_dir, now, changes)
        log_path = append_logs(log_dir, now, report)
        print(f"Wrote {prices_path.name}, {diff_path.name}, {report_path.name}")
        if hist:
            print(f"Appended history: {hist}")
        print(f"Logs: {log_path}")
        summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as fh:
                fh.write(_report_markdown(report, prices))

    s = report["summary"]
    print(
        "Summary: tracked={tracked} attempted={attempted} success={success} changed={changed} "
        "unchanged={unchanged} pending_review={pending_review} failed={failed} unmapped={unmapped}".format(**s)
    )
    # Health gate for GitHub Actions / alerting. One or two failed SKUs are
    # tolerated with a warning; a large failure rate marks the run failed.
    attempted = s["attempted"]
    if attempted == 0:
        print("ALERT: no tracked SKU was attempted", file=sys.stderr)
        return 1
    rate = s["success"] / attempted
    print(f"Success rate: {rate:.1%}")
    if rate < 0.8:
        print(f"ALERT: success rate {rate:.1%} is below 80%; workflow should fail and alert", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
