#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Fetch a JD product's public mobile page and extract its displayed price.

Data source verified from GitHub Actions on 2026-12-31:
    https://item.m.jd.com/product/<sku>.html
The page embeds a JSON object under ``priceFloor.ext.jdPrice``.  We only read
the public page; there is no login, cookie reuse, captcha bypass, or proxy.
"""
from __future__ import annotations

import html as html_lib
import json
import re
import socket
import time
import unicodedata
import urllib.error
import urllib.request
from typing import Any

MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
    "Mobile/15E148 Safari/604.1"
)
ANDROID_UA = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
)
WECHAT_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 "
    "MicroMessenger/8.0.50(0x18003237) NetType/WIFI Language/zh_CN"
)
USER_AGENTS = (
    ("safari", MOBILE_UA),
    ("android", ANDROID_UA),
    ("wechat", WECHAT_UA),
    ("safari", MOBILE_UA),
)
RETRYABLE_ERRORS = {
    "network_error", "blocked", "price_missing", "title_missing",
    "http_403", "http_429", "http_500", "http_502", "http_503", "http_504",
}
DEFAULT_TIMEOUT = 30
MAX_BYTES = 3 * 1024 * 1024


def compact(text: Any) -> str:
    """Normalize text for model/title matching (lowercase, strip separators)."""
    s = unicodedata.normalize("NFKC", str(text or "")).lower()
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", s)


def _balanced_object(text: str, start: int, limit: int = 20000) -> str | None:
    """Return the balanced ``{...}`` object starting at ``start``."""
    if start < 0 or start >= len(text) or text[start] != "{":
        return None
    depth = 0
    in_string = False
    escaped = False
    end_limit = min(len(text), start + limit)
    for i in range(start, end_limit):
        ch = text[i]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        else:
            if ch == '"':
                in_string = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[start : i + 1]
    return None


def extract_price(page_html: str) -> float | None:
    """Extract the public displayed price from a JD mobile item page.

    The preferred source is the structured ``priceFloor.ext.jdPrice`` object.
    A narrow regex fallback only runs when the structured object is not valid
    JSON (for example if the site changes its inline serialization).
    """
    if not page_html:
        return None
    for m in re.finditer(r'"priceFloor"\s*:', page_html):
        brace = page_html.find("{", m.end())
        if brace < 0 or brace - m.end() > 30:
            continue
        raw = _balanced_object(page_html, brace)
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except (ValueError, TypeError):
            continue
        if isinstance(obj, dict):
            ext = obj.get("ext")
            if isinstance(ext, dict):
                value = ext.get("jdPrice")
                try:
                    price = float(str(value).replace(",", "").strip())
                except (TypeError, ValueError):
                    price = None
                if price is not None:
                    return price
    # Narrow fallback: only accept a jdPrice immediately near the priceFloor key.
    m = re.search(
        r'"priceFloor"\s*:\s*\{.{0,8000}?"jdPrice"\s*:\s*"([0-9]+(?:\.[0-9]+)?)"',
        page_html,
        re.S,
    )
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            return None
    return None


def extract_title(page_html: str) -> str:
    m = re.search(r"<title[^>]*>(.*?)</title>", page_html or "", re.S | re.I)
    if not m:
        return ""
    return re.sub(r"\s+", " ", html_lib.unescape(m.group(1))).strip()


def parse_item_page(page_html: str, final_url: str = "", http_status: int | None = 200) -> dict[str, Any]:
    title = extract_title(page_html)
    price = extract_price(page_html)
    result: dict[str, Any] = {
        "ok": False,
        "http_status": http_status,
        "final_url": final_url,
        "title": title,
        "price": price,
        "error": None,
        "detail": "",
    }
    if final_url and "risk_handler" in final_url:
        result["error"] = "blocked"
        result["detail"] = "京东风控验证页（跳过，不绕过）"
        return result
    if not title:
        result["error"] = "title_missing"
        result["detail"] = "京东页面没有可解析的商品标题"
        return result
    if "京东验证" in title or "安全验证" in title:
        result["error"] = "blocked"
        result["detail"] = "京东风控验证页（跳过，不绕过）"
        return result
    if price is None:
        result["error"] = "price_missing"
        result["detail"] = "页面未找到 priceFloor.ext.jdPrice"
        return result
    if price <= 0:
        result["error"] = "price_invalid"
        result["detail"] = "解析到的价格小于等于 0"
        return result
    result["ok"] = True
    return result


def fetch_jd_item(sku: str, timeout: int = DEFAULT_TIMEOUT, user_agent: str | None = None) -> dict[str, Any]:
    """Fetch a JD mobile product page once and return parsed information."""
    sku = str(sku or "").strip()
    if not re.fullmatch(r"\d{5,}", sku):
        return {
            "ok": False,
            "http_status": None,
            "final_url": "",
            "title": "",
            "price": None,
            "error": "invalid_sku",
            "detail": "SKU 不是纯数字",
        }
    url = f"https://item.m.jd.com/product/{sku}.html"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": user_agent or MOBILE_UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Referer": "https://m.jd.com/",
            "Connection": "close",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(MAX_BYTES)
            status = resp.status
            final_url = resp.geturl()
        page_html = raw.decode("utf-8", errors="ignore")
        return parse_item_page(page_html, final_url=final_url, http_status=status)
    except urllib.error.HTTPError as exc:
        return {
            "ok": False,
            "http_status": exc.code,
            "final_url": exc.geturl(),
            "title": "",
            "price": None,
            "error": f"http_{exc.code}",
            "detail": f"HTTP {exc.code}",
        }
    except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        return {
            "ok": False,
            "http_status": None,
            "final_url": "",
            "title": "",
            "price": None,
            "error": "network_error",
            "detail": f"网络错误：{type(reason).__name__}: {str(reason)[:160]}",
        }


def fetch_with_retries(
    sku: str,
    attempts: int = 4,
    timeout: int = DEFAULT_TIMEOUT,
    cooldown: float = 1.8,
) -> dict[str, Any]:
    """Try a few low-frequency requests with different normal mobile UAs.

    A risk-control page is never bypassed (no captcha solving, no login, no
    proxy rotation).  We simply wait and try again a limited number of times,
    as a normal user might reload the page.  Persistent verification pages
    remain failures and keep the last published price.
    """
    last: dict[str, Any] | None = None
    attempts = max(1, min(int(attempts), len(USER_AGENTS)))
    log: list[str] = []
    for i in range(attempts):
        label, ua = USER_AGENTS[i]
        last = fetch_jd_item(sku, timeout=timeout, user_agent=ua)
        last["attempts"] = i + 1
        last["ua_used"] = label
        if last.get("ok"):
            last["attempt_log"] = log
            return last
        log.append(f"{label}:{last.get('error')}")
        if last.get("error") not in RETRYABLE_ERRORS:
            break
        if i < attempts - 1:
            time.sleep(cooldown + i * 0.6)
    if last is None:
        last = {
            "ok": False,
            "http_status": None,
            "final_url": "",
            "title": "",
            "price": None,
            "error": "network_error",
            "detail": "没有发出请求",
        }
    last["attempt_log"] = log
    if attempts > 1 and not last.get("ok"):
        last["detail"] = (last.get("detail") or "") + f"（已低频重试 {len(log)} 次）"
    return last
