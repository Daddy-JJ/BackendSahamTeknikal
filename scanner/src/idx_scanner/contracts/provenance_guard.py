"""Shared provenance and anti-mixup contract validators for all Python pillars."""
from __future__ import annotations

from math import isfinite
from typing import Any, Literal

PillarName = Literal["fundamental", "teknikal", "bandarmologi"]
HorizonMode = Literal["trading", "investasi"]
PillarStatus = Literal["PASS", "WATCH", "BLOCK", "NO_DATA"]
ClaimKind = Literal["FAKTA", "ESTIMASI", "OPINI"]
ProvenanceKind = Literal["OBSERVED", "DERIVED", "PROXY", "PARTIAL", "FALLBACK"]

ALLOWED_STATUSES: frozenset[str] = frozenset({"PASS", "WATCH", "BLOCK", "NO_DATA"})
ALLOWED_RATINGS: frozenset[str | None] = frozenset({"A", "B", "C", "D", None})
ALLOWED_PROVENANCE: frozenset[str] = frozenset({"OBSERVED", "DERIVED", "PROXY", "PARTIAL", "FALLBACK"})


def finite_or_none(value: Any) -> float | None:
    """Return float if finite numeric (excluding bool), else None. Never coerces missing to 0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if isfinite(val) else None


def build_source_stamp(
    *,
    provider: str,
    as_of: str | None,
    stale: bool,
    lag_days: int | None = None,
    provenance: ProvenanceKind = "DERIVED",
    null_reason: str | None = None,
) -> dict[str, Any]:
    if provenance not in ALLOWED_PROVENANCE:
        raise ValueError(f"Invalid provenance: {provenance}")
    clean_as_of = str(as_of)[:10] if as_of else None
    return {
        "provider": provider,
        "asOf": clean_as_of,
        "stale": bool(stale or clean_as_of is None),
        "lagDays": lag_days,
        "provenance": provenance,
        "nullReason": null_reason,
    }


def validate_pillar_output(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate and return a normalized PillarOutput dict before DB persistence."""
    pillar = payload.get("pillar")
    horizon = payload.get("horizon")
    status = payload.get("status")
    rating = payload.get("rating")
    source = payload.get("source")

    if pillar not in ("fundamental", "teknikal", "bandarmologi"):
        raise ValueError(f"Invalid pillar: {pillar}")
    if horizon not in ("trading", "investasi"):
        raise ValueError(f"Invalid horizon: {horizon}")
    if status not in ALLOWED_STATUSES:
        raise ValueError(f"Invalid status: {status}")
    if rating not in ALLOWED_RATINGS:
        raise ValueError(f"Invalid rating (must be A/B/C/D/None): {rating}")
    if not isinstance(source, dict) or "asOf" not in source or "provenance" not in source:
        raise ValueError("Missing source provenance stamp")
    if status == "NO_DATA" and rating is not None:
        raise ValueError("NO_DATA pillar must emit rating=None")
    if status == "NO_DATA" and not source.get("nullReason"):
        raise ValueError("NO_DATA pillar must specify source.nullReason")

    return payload
