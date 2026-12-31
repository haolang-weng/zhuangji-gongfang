#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Merge category SKU drafts into catalog.json and derive verify rules.

This is a maintenance tool, not part of the daily workflow.  Each draft entry
contains a manually/web-searched JD SKU; the derived rules only assert that the
live page title still contains the target brand and the target model tokens
that appeared in the verified mapping title.  Exact SKU selection remains a
reviewed mapping decision.
"""
from __future__ import annotations

import json
import re
import sys
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CATALOG = ROOT / "catalog.json"
PARTS = ROOT / "catalog-parts"

BRAND_ALIASES = {
    "Intel": ["intel", "英特尔"],
    "AMD": ["amd", "锐龙", "ryzen"],
    "微星": ["微星", "msi"],
    "华硕": ["华硕", "asus"],
    "蓝宝石": ["蓝宝石", "sapphire"],
    "蓝戟": ["蓝戟", "intel", "arc"],
    "七彩虹": ["七彩虹", "colorful"],
    "海盗船": ["海盗船", "corsair", "美商海盗船"],
    "金士顿": ["金士顿", "kingston"],
    "光威": ["光威", "gloway"],
    "金百达": ["金百达", "kingbank"],
    "芝奇": ["芝奇", "gskill", "g.skill"],
    "英睿达": ["英睿达", "crucial"],
    "航嘉": ["航嘉", "huntkey"],
    "长城": ["长城", "greatwall"],
    "振华": ["振华", "superflower"],
    "海韵": ["海韵", "seasonic"],
    "酷冷至尊": ["酷冷至尊", "coolermaster", "cooler master"],
    "先马": ["先马", "sama"],
    "乔思伯": ["乔思伯", "jonsbo"],
    "分形工艺": ["分形工艺", "fractal"],
    "联力": ["联力", "lianli"],
}

# Extra verification groups for a reviewed alias or a multi-variant page.
EXTRA_GROUPS = {
    "gpu-9070xt": [["氮动", "nitro"]],
    "psu-v850-sfx": [["850gold", "850w", "850"]],
    "case-north": [["胡桃木", "木炭黑"]],
}

# Tokens that are accurate in marketing copy but omitted from the live JD title.
DROP_TOKENS = {
    "case-tuf-gt302": ["装备库"],
}


def compact(text: str) -> str:
    s = unicodedata.normalize("NFKC", str(text or "")).lower()
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", s)


def has_cjk(s: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", s))


def target_chunks(name: str) -> list[str]:
    chunks = re.split(r"[\s/()（）+,，、]+", name or "")
    out = []
    for chunk in chunks:
        c = compact(chunk)
        if not c or c in out:
            continue
        if len(c) < 2 and not has_cjk(c):
            continue
        out.append(c)
    return out


def main() -> int:
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    drafts: dict[str, dict] = {}
    for f in sorted(PARTS.glob("*.json")):
        data = json.loads(f.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data = data.get("items") or data.get("results") or []
        for entry in data:
            drafts[entry["id"]] = entry

    duplicate_skus = {}
    for entry in drafts.values():
        sku = entry.get("jd_sku")
        if sku:
            duplicate_skus.setdefault(str(sku), []).append(entry["id"])
    duplicates = {k: v for k, v in duplicate_skus.items() if len(v) > 1}

    mapped = 0
    unmapped = []
    warnings = []
    for it in catalog.get("items", []):
        iid = it["id"]
        d = drafts.get(iid)
        it["jd_sku"] = None
        it["jd_url"] = None
        it["mapping_title"] = ""
        it["mapping_confidence"] = "none"
        it["mapping_notes"] = ""
        it["verify"] = {"all": [], "exclude": []}
        if not it.get("tracked"):
            it["mapping_notes"] = "功能选项，不抓价"
            continue
        if not d:
            unmapped.append(iid)
            it["mapping_notes"] = "缺少类别草稿"
            continue
        sku = str(d.get("jd_sku") or "").strip()
        title = str(d.get("title") or "")
        it["mapping_title"] = title
        it["mapping_confidence"] = d.get("confidence") or "none"
        it["mapping_notes"] = d.get("notes") or ""
        if not sku:
            unmapped.append(iid)
            continue
        if not re.fullmatch(r"\d{5,}", sku):
            warnings.append(f"{iid}: invalid sku {sku!r}")
            unmapped.append(iid)
            continue
        it["jd_sku"] = sku
        it["jd_url"] = f"https://item.jd.com/{sku}.html"
        mapped += 1
        title_c = compact(title)
        name_c = compact(it.get("name") or "")
        groups = []
        brand = it.get("brand") or ""
        aliases = BRAND_ALIASES.get(brand, [])
        present_aliases = [a for a in aliases if compact(a) in title_c]
        if present_aliases:
            groups.append(present_aliases)
        elif aliases:
            warnings.append(f"{iid}: no brand alias from {aliases} found in mapping title")
        dropped = []
        for token in target_chunks(it.get("name") or ""):
            if token in title_c:
                if not any(token in [compact(a) for a in g] for g in groups):
                    groups.append([token])
            else:
                dropped.append(token)
        drop_ids = set(DROP_TOKENS.get(iid, []))
        if drop_ids:
            groups = [
                [t for t in g if t not in drop_ids]
                for g in groups
            ]
            groups = [g for g in groups if g]
        for g in EXTRA_GROUPS.get(iid, []):
            if any(compact(t) in title_c for t in g):
                groups.append(g)
            else:
                warnings.append(f"{iid}: extra verify group {g} not in mapping title")
        if it.get("category") == "cpu":
            # JD titles often split "i5-12400F" into "i5处理器12400F" or
            # "i5 12400F". Require the model code without the i3/i5/i7/i9
            # prefix so the validation cannot degrade to brand-only.
            last = (it.get("name") or "").split()[-1]
            model = re.sub(r"^i[3579]-", "", last, flags=re.I)
            model_c = compact(model)
            if model_c and model_c not in [compact(x) for g in groups for x in g]:
                if model_c in title_c:
                    groups.append([model_c])
                else:
                    warnings.append(f"{iid}: CPU model token {model_c!r} not in mapping title")
        if not groups:
            warnings.append(f"{iid}: empty verify groups; fallback to full name token")
            if name_c:
                groups.append([name_c])
        it["verify"] = {"all": groups, "exclude": []}
        if dropped:
            it["verify_dropped_tokens"] = dropped

    catalog["mapping"] = {
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tracked_entries": sum(1 for it in catalog["items"] if it.get("tracked")),
        "mapped_entries": mapped,
        "unmapped_entries": len(unmapped),
        "unmapped": unmapped,
        "duplicate_skus": duplicates,
    }
    CATALOG.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"tracked={catalog['mapping']['tracked_entries']} mapped={mapped} unmapped={len(unmapped)}")
    print("unmapped:", ", ".join(unmapped))
    if duplicates:
        print("DUPLICATE SKUS:", duplicates, file=sys.stderr)
    for w in warnings[:40]:
        print("WARN:", w, file=sys.stderr)
    return 1 if duplicates else 0


if __name__ == "__main__":
    raise SystemExit(main())
