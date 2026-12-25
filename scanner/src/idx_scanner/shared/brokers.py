"""Single canonical IDX broker metadata loader backed by brokers.idx.json.

IMPORTANT: Kode broker adalah metadata perantara/institusi, bukan identitas
pemilik dana (beneficial owner) dan bukan pemisahan -F/-D.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

_REGISTRY_PATH = Path(__file__).resolve().parent / "brokers.idx.json"
_RAW: dict[str, Any] = json.loads(_REGISTRY_PATH.read_text(encoding="utf-8"))

BROKER_DISCLAIMER: str = _RAW["disclaimer"]
BROKER_DIR: dict[str, dict[str, str]] = {
    code.upper(): {"name": info["name"], "category": info["category"]}
    for code, info in (_RAW.get("brokers") or {}).items()
}

BUMN_BROKERS: frozenset[str] = frozenset(
    code for code, info in BROKER_DIR.items() if info["category"] == "bumn"
)
FOREIGN_BROKERS: frozenset[str] = frozenset(
    code for code, info in BROKER_DIR.items() if info["category"] == "foreign"
)
LOCAL_BROKERS: frozenset[str] = frozenset(
    code for code, info in BROKER_DIR.items() if info["category"] == "local"
)

# Behavioral proxy tags (DELIBERATELY SEPARATE from institution category in brokers.idx.json!
# E.g. YP/KK are foreign-owned institutions whose apps serve heavy retail volume.)
RETAIL_PROXY_BROKERS: frozenset[str] = frozenset({"XL", "XC", "YP", "PD", "SQ", "KK"})
# Institutional/foreign/BUMN intermediary proxy set (excludes foreign-owned retail apps YP/KK)
SMART_INSTITUTIONAL_BROKERS: frozenset[str] = BUMN_BROKERS | frozenset(
    {"BK", "KZ", "AK", "RX", "ZP", "YU", "DP", "GW", "FS", "AI"}
)


def is_retail_proxy(code: str | None) -> bool:
    return str(code or "").strip().upper() in RETAIL_PROXY_BROKERS


def get_broker_info(code: str | None) -> dict[str, Any]:
    clean = str(code or "").strip().upper()
    entry = BROKER_DIR.get(clean)
    if entry:
        return {
            "code": clean,
            "name": entry["name"],
            "category": entry["category"],
            "is_intermediary_only": True,
            "known": True,
        }
    return {
        "code": clean,
        "name": clean or "—",
        "category": "unknown",
        "is_intermediary_only": True,
        "known": False,
    }


def get_broker_category(code: str | None, broker_type_hint: str | None = None) -> str:
    clean = str(code or "").strip().upper()
    if clean in BUMN_BROKERS:
        return "bumn"
    entry = BROKER_DIR.get(clean)
    if entry:
        return entry["category"]
    hint = str(broker_type_hint or "").strip().upper()
    if "FOREIGN" in hint or "ASING" in hint:
        return "foreign"
    if "LOCAL" in hint or "DOMESTIC" in hint or "LOKAL" in hint:
        return "local"
    if "GOV" in hint or "BUMN" in hint:
        return "bumn"
    return "unknown"
