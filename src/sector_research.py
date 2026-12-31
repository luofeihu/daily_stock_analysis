# -*- coding: utf-8 -*-
"""Opt-in, offline, point-in-time sector research. No orders or predictions."""
from __future__ import annotations

import argparse
import copy
import csv
import json
import math
from datetime import datetime
from pathlib import Path
from typing import Any


SCHEMA_VERSION = 1
USABLE = {"available", "estimated"}
STATUS = USABLE | {"missing", "not_supported", "fallback", "stale", "partial", "fetch_failed"}
SOURCE_TYPES = {"primary", "secondary", "assumption"}
COMMERCIAL_STAGES = {"C0": "concept", "C1": "validation", "C2": "contract",
                     "C3": "delivery_acceptance_or_payment", "C4": "repeat_economics"}


class ResearchUnavailable(ValueError):
    """Inputs cannot support a calculation (not a zero)."""

    def __init__(self, reason: str, status: str = "missing"):
        super().__init__(reason)
        self.status = status


def timestamp(value: Any) -> datetime:
    """Require offset-aware ISO 8601 timestamps; reject ambiguous local time."""
    if not isinstance(value, str):
        raise ValueError("timestamp must be an ISO 8601 string")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.utcoffset() is None:
        raise ValueError("timestamp must include timezone")
    return result


def number(value: Any, low: float | None = None, high: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("numeric value must be finite")
    if low is not None and value < low or high is not None and value > high:
        raise ValueError("numeric value outside permitted range")
    return float(value)


def unique(items: list, key: str) -> dict:
    result = {}
    for row in items:
        identifier = row[key]
        if not isinstance(identifier, str) or not identifier or identifier in result:
            raise ValueError(f"duplicated or empty {key}")
        result[identifier] = row
    return result


class Evidence:
    def __init__(self, rows: list[dict], cutoff: datetime):
        self.rows = unique(rows, "id")
        self.cutoff = cutoff

    def assess(self, identifier: str, *, observed: datetime | None = None,
               known_by: datetime | None = None, actual: bool = False) -> dict:
        row = self.rows.get(identifier)
        if row is None:
            return {"id": identifier, "status": "missing", "reason": "evidence_id_not_found"}
        status = row["status"]
        if status not in STATUS or row["source_type"] not in SOURCE_TYPES:
            raise ValueError("invalid evidence status/source_type")
        measured, published = timestamp(row["observed_at"]), timestamp(row["published_at"])
        if published < measured:
            raise ValueError("published_at cannot precede observed_at")
        if published > min(self.cutoff, known_by or self.cutoff):
            # Do not expose the future record, even its title/source/values.
            return {"id": identifier, "status": "missing", "reason": "not_known_at_cutoff"}
        if observed is not None and measured != observed:
            status = "stale" if measured < observed else "missing"
        if actual and row["source_type"] == "assumption":
            status = "missing"
        if not isinstance(row["source"], str) or not row["source"].strip():
            status = "missing"
        return {"id": identifier, "source_type": row["source_type"], "source": row["source"],
                "observed_at": row["observed_at"], "published_at": row["published_at"], "status": status}

    def require(self, identifier: str, **kwargs) -> dict:
        item = self.assess(identifier, **kwargs)
        if item["status"] not in USABLE:
            raise ResearchUnavailable(f"{identifier}: {item.get('reason', item['status'])}", item["status"])
        return item


def unavailable(exc: Exception) -> dict:
    return {"status": getattr(exc, "status", "missing"), "reason": str(exc)}


def quality(provenance: list[dict]) -> str:
    return "estimated" if any(
        row["status"] == "estimated" or row["source_type"] != "primary" for row in provenance
    ) else "available"


def events_report(events: list[dict], evidence: Evidence) -> list[dict]:
    """Display only known records. Do not promote a media claim to confirmed progress."""
    result = []
    for row in unique(events, "id").values():
        proof = evidence.assess(row["evidence_id"])
        if proof["status"] not in USABLE:
            result.append({"id": row["id"], "status": proof["status"], "evidence": proof})
            continue
        stage = row["commercial_stage"]
        if stage not in COMMERCIAL_STAGES:
            raise ValueError("invalid commercial_stage")
        result.append({"id": row["id"], "project_id": row["project_id"], "description": row["description"],
                       "reported_stage": stage, "stage_label": COMMERCIAL_STAGES[stage],
                       "status": quality([proof]), "evidence": proof,
                       "primary_supported": proof["source_type"] == "primary" and proof["status"] == "available"})
    return sorted(result, key=lambda item: (
        timestamp(item["evidence"]["published_at"]) if item["status"] in USABLE else evidence.cutoff, item["id"]
    ))


def project_progress(events: list[dict]) -> list[dict]:
    """Latest supported stage, retaining contradictions and negative subsequent developments.

    Each row is a claim tagged by the input author, not an NLP-extracted fact.
    A project can go backwards; never take max(stage).
    """
    by_project = {}
    for event in events:
        if event["status"] in USABLE:
            by_project.setdefault(event["project_id"], []).append(event)
    output = []
    for project_id, rows in sorted(by_project.items()):
        primary = [row for row in rows if row["primary_supported"]]
        latest = max((timestamp(r["evidence"]["published_at"]) for r in primary), default=None)
        stages = {r["reported_stage"] for r in primary if timestamp(r["evidence"]["published_at"]) == latest}
        # Repeated articles from one source are not multiple independent confirmations.
        output.append({
            "project_id": project_id, "status": "available" if len(stages) == 1 else "partial" if stages else "missing",
            "latest_primary_stage": next(iter(stages)) if len(stages) == 1 else None,
            "latest_primary_published_at": latest.isoformat() if latest else None,
            "observed_event_count": len(rows), "distinct_source_count": len({r["evidence"]["source"] for r in rows}),
            "latest_reported_stage": rows[-1]["reported_stage"],
            "latest_reported_source_type": rows[-1]["evidence"]["source_type"],
            "latest_reported_published_at": rows[-1]["evidence"]["published_at"],
        })
    return output


def _spend(row: dict, prefix: str) -> float:
    return number(row[f"{prefix}_units"], 0) * number(row[f"{prefix}_unit_price"], 0) * number(
        row[f"{prefix}_delivery_ratio"], 0, 1
    )


def scenario_report(scenarios: list[dict], evidence: Evidence) -> list[dict]:
    """Non-overlapping project spend bridge, then company recognition bridge."""
    output = []
    for scenario in unique(scenarios, "id").values():
        base = {"id": scenario["id"], "status": "estimated", "kind": "conditional_scenario"}
        try:
            if not isinstance(scenario["baseline_period"], str) or not isinstance(scenario["scenario_period"], str):
                raise ValueError("periods must be explicit strings")
            if not scenario["baseline_period"] or not scenario["scenario_period"]:
                raise ValueError("periods cannot be empty")
            projects = unique(scenario["projects"], "project_id")
            if not projects:
                raise ResearchUnavailable("no projects")
            project_rows = []
            for project in projects.values():
                proofs = [evidence.require(project[k]) for k in ("baseline_evidence_id", "scenario_evidence_id")]
                old, new = _spend(project, "baseline"), _spend(project, "scenario")
                project_rows.append({"project_id": project["project_id"], "baseline_spend": old,
                                     "scenario_spend": new, "incremental_spend": new - old, "evidence": proofs})
            totals = {key: sum(p[key] for p in project_rows) for key in
                      ("baseline_spend", "scenario_spend", "incremental_spend")}
            companies = []
            seen = set()
            allocations = {}
            for company in scenario.get("companies", []):
                key = (company["company_id"], company["project_id"])
                if key in seen:
                    raise ValueError("duplicated company/project allocation")
                seen.add(key)
                if company["project_id"] not in projects:
                    raise ValueError("company references unknown project")
                project = next(p for p in project_rows if p["project_id"] == company["project_id"])
                try:
                    proofs = [evidence.require(company[k]) for k in ("baseline_evidence_id", "scenario_evidence_id")]
                except (KeyError, ResearchUnavailable) as exc:
                    companies.append({"company_id": company["company_id"], "project_id": company["project_id"],
                                      **unavailable(exc)})
                    continue
                def revenue(prefix: str) -> float:
                    value_share = number(company[f"{prefix}_value_share"], 0, 1)
                    supplier_share = number(company[f"{prefix}_supplier_share"], 0, 1)
                    recognition = number(company[f"{prefix}_recognition_ratio"], 0, 1)
                    alloc_key = (company["project_id"], prefix)
                    allocations[alloc_key] = allocations.get(alloc_key, 0) + value_share * supplier_share
                    if allocations[alloc_key] > 1 + 1e-9:
                        raise ValueError("company allocations exceed end-market project spend")
                    return project[f"{prefix}_spend"] * value_share * supplier_share * recognition
                try:
                    previous, current = revenue("baseline"), revenue("scenario")
                except KeyError as exc:
                    companies.append({"company_id": company["company_id"], "project_id": company["project_id"],
                                      **unavailable(exc)})
                    continue
                companies.append({"company_id": company["company_id"], "project_id": company["project_id"],
                                  "status": "estimated", "baseline_revenue": previous,
                                  "scenario_revenue": current, "incremental_revenue": current - previous,
                                  "evidence": proofs})
            # Refuse a sum for companies with any incomplete mapped project.
            company_totals = []
            for company_id in sorted({x["company_id"] for x in companies}):
                rows = [r for r in companies if r["company_id"] == company_id]
                complete = all(r["status"] == "estimated" for r in rows)
                company_totals.append({"company_id": company_id, "status": "estimated" if complete else "partial",
                                       "incremental_revenue": sum(r["incremental_revenue"] for r in rows)
                                       if complete else None})
            base.update(baseline_period=scenario["baseline_period"], scenario_period=scenario["scenario_period"],
                        **totals, projects=project_rows, companies=companies, company_totals=company_totals)
        except (KeyError, ResearchUnavailable) as exc:
            base.update(unavailable(exc))
        output.append(base)
    return output


def member_from_daily_bar(code: str, row: dict, *, session_close: str, amount_multiplier: float) -> dict:
    """Convert DSA's date/amount/pct_chg columns; require a verified amount unit."""
    close = timestamp(session_close)
    if str(row["date"])[:10] != close.date().isoformat():
        raise ResearchUnavailable("daily bar does not correspond to the requested session", "stale")
    multiplier = number(amount_multiplier, 0)
    if multiplier == 0:
        raise ValueError("amount multiplier must be positive")
    return {"code": code, "turnover": number(row["amount"], 0) * multiplier,
            "return": number(row["pct_chg"], -100) / 100}


def import_standard_daily_bars(payload: dict, stream, *, amount_multiplier: float) -> dict:
    """Fill the two existing snapshot member lists from a standard DSA CSV.

    A batch is pinned to the snapshot evidence ID; imputed/estimated turnover or
    returns are excluded rather than silently classified as observed market data.
    """
    result = copy.deepcopy(payload)
    market = result["market"]
    members = set(market["cohort"]["members"])
    snapshots = {timestamp(market[key]["session_close"]).date().isoformat(): market[key]
                 for key in ("prior", "current")}
    if len(snapshots) != 2:
        raise ValueError("require two distinct snapshot dates")
    if number(amount_multiplier, 0) == 0:
        raise ValueError("amount multiplier must be positive")
    for snapshot in snapshots.values():
        snapshot["members"] = []
    reader = csv.DictReader(stream)
    required = {"code", "date", "amount", "pct_chg", "amount_status", "return_status", "evidence_id"}
    if not required.issubset(reader.fieldnames or []):
        raise ValueError("CSV missing required columns: " + ", ".join(sorted(required - set(reader.fieldnames or []))))
    seen = set()
    excluded = []
    for row in reader:
        code, day = row["code"], row["date"]
        if code not in members or day not in snapshots:
            continue
        key = (code, day)
        if key in seen:
            raise ValueError(f"duplicate daily-bar row: {code} {day}")
        seen.add(key)
        snapshot = snapshots[day]
        if row["evidence_id"] != snapshot["evidence_id"]:
            excluded.append({"code": code, "date": day, "reason": "evidence batch mismatch"})
            continue
        if row["amount_status"] != "available" or row["return_status"] != "available":
            excluded.append({"code": code, "date": day, "reason": "amount or return not observed"})
            continue
        try:
            member = member_from_daily_bar(
                code, dict(row, amount=float(row["amount"]), pct_chg=float(row["pct_chg"])),
                session_close=snapshot["session_close"], amount_multiplier=amount_multiplier,
            )
        except (ValueError, TypeError) as exc:
            excluded.append({"code": code, "date": day, "reason": f"invalid daily bar: {exc}"})
            continue
        snapshot["members"].append(member)
    for day, snapshot in snapshots.items():
        found = {row["code"] for row in snapshot["members"]}
        for code in sorted(members - found):
            if (code, day) not in seen:
                excluded.append({"code": code, "date": day, "reason": "missing daily bar"})
    market["daily_bar_import"] = {
        "status": "partial" if excluded else "available",
        "expected_rows": len(members) * len(snapshots),
        "imported_rows": sum(len(s["members"]) for s in snapshots.values()),
        "excluded": excluded,
    }
    return result


def _window(row: dict, members: set[str], evidence: Evidence) -> dict:
    close = timestamp(row["session_close"])
    if close > evidence.cutoff or row["full_session"] is not True:
        raise ResearchUnavailable("snapshot is future or not a full completed session")
    market = number(row["market_turnover"], 0)
    if market == 0:
        raise ResearchUnavailable("zero market turnover denominator")
    benchmark_return = number(row["benchmark_return"], -1)
    proof = evidence.require(row["evidence_id"], observed=close, actual=True)
    records = unique(row["members"], "code")
    if set(records) != members:
        raise ResearchUnavailable("incomplete or changed cohort members")
    # Turnover values must represent the same currency and market universe as denominator.
    values = {code: {"turnover": number(record["turnover"], 0), "return": number(record["return"], -1)}
              for code, record in records.items()}
    turnover = sum(r["turnover"] for r in values.values())
    if turnover > market or turnover == 0:
        raise ValueError("sector turnover must be positive and no greater than market turnover")
    count = len(members)
    sector_return = math.fsum(r["return"] for r in values.values()) / count
    return {"session_close": row["session_close"], "evidence": proof, "turnover": turnover,
            "turnover_share": turnover / market, "breadth": sum(r["return"] > 0 for r in values.values()) / count,
            "equal_weight_return": sector_return, "benchmark_return": benchmark_return,
            "relative_return": sector_return - benchmark_return, "members": values}


def etf_report(etfs: list[dict], evidence: Evidence, prior_close: datetime, current_close: datetime) -> list[dict]:
    output = []
    for row in unique(etfs, "id").values():
        try:
            points = []
            proofs = []
            for prefix, close in (("prior", prior_close), ("current", current_close)):
                point = row[prefix]
                for k in ("shares_evidence_id", "nav_evidence_id"):
                    proofs.append(evidence.require(point[k], observed=close, actual=True))
                shares, nav = number(point["shares"], 0), number(point["nav"], 0)
                if nav == 0:
                    raise ValueError("NAV must be positive")
                points.append((shares, nav))
            (s0, n0), (s1, n1) = points
            output.append({"id": row["id"], "status": quality(proofs), "evidence": proofs,
                           "share_change": s1 - s0, "nav_change": n1 - n0,
                           "aum_change": s1 * n1 - s0 * n0,
                           "nav_effect": s0 * (n1 - n0), "share_effect_at_end_nav": (s1 - s0) * n1,
                           "note": "Share effect is an approximation, not observed cash flow or net main-fund inflow."})
        except (KeyError, ResearchUnavailable) as exc:
            output.append({"id": row["id"], **unavailable(exc)})
    return output


def market_report(market: dict, evidence: Evidence, currency: str) -> dict:
    try:
        cohort = market["cohort"]
        members = cohort["members"]
        if not isinstance(members, list) or not members or not all(isinstance(c, str) and c for c in members):
            raise ValueError("cohort members must be nonempty stock codes")
        member_set = set(members)
        if len(member_set) != len(members):
            raise ValueError("duplicate cohort member")
        prior_close = timestamp(market["prior"]["session_close"])
        current_close = timestamp(market["current"]["session_close"])
        expected_close = timestamp(market["expected_current_close"])
        if current_close != expected_close:
            raise ResearchUnavailable("current session does not match expected latest complete session",
                                      "stale" if current_close < expected_close else "missing")
        if prior_close >= current_close or prior_close.date() == current_close.date():
            raise ValueError("require distinct ordered trading sessions")
        selection_mode = cohort.get("selection_mode", "point_in_time")
        if selection_mode == "retrospective_sample":
            cohort_proof = evidence.require(cohort["evidence_id"])
            if cohort_proof["source_type"] != "assumption":
                raise ValueError("retrospective sample requires explicit assumption evidence")
        elif selection_mode == "point_in_time":
            cohort_proof = evidence.require(cohort["evidence_id"], known_by=prior_close, actual=True)
            if timestamp(cohort_proof["observed_at"]) > prior_close:
                raise ResearchUnavailable("cohort was not observed by prior close")
        else:
            raise ValueError("unknown cohort selection_mode")
        if not market["universe"] or market["currency"] != currency:
            raise ValueError("market universe and currency must match research input")
        if any(market[key]["universe"] != market["universe"] or market[key]["currency"] != currency
               for key in ("prior", "current")):
            raise ValueError("snapshot universe or currency mismatch")
        prev, curr = _window(market["prior"], member_set, evidence), _window(market["current"], member_set, evidence)
        ratio = curr["turnover_share"] / prev["turnover_share"]
        # These are declared research thresholds, not a fitted strategy or probability.
        if ratio >= 1.25 and curr["breadth"] >= 0.60 and curr["relative_return"] > 0:
            stage = "expansion_candidate"
        elif ratio >= 1.25 and (curr["breadth"] < 0.50 or curr["relative_return"] <= 0):
            stage = "high_turnover_divergence"
        elif ratio <= 0.80 and curr["relative_return"] <= 0:
            stage = "contraction_candidate"
        else:
            stage = "mixed_or_unconfirmed"
        candidates = []
        for code in sorted(member_set):
            p, c = prev["members"][code], curr["members"][code]
            pr, cr = p["return"] - prev["benchmark_return"], c["return"] - curr["benchmark_return"]
            growth = c["turnover"] / p["turnover"] if p["turnover"] else None
            role = "unconfirmed"
            if pr > 0 and cr > 0 and c["turnover"] >= curr["turnover"] / len(members):
                role = "persistent_strength_candidate"
            elif pr <= 0 and cr >= 0.02 and growth is not None and growth >= 1.5:
                role = "relay_strength_candidate"
            candidates.append({"code": code, "prior_relative_return": pr, "current_relative_return": cr,
                               "turnover_ratio": growth, "current_sector_turnover_share": c["turnover"] / curr["turnover"],
                               "role": role})
        candidates.sort(key=lambda c: (-c["current_relative_return"], -c["current_sector_turnover_share"], c["code"]))
        if selection_mode == "retrospective_sample":
            for candidate in candidates:
                candidate["role"] = "not_evaluated_retrospective_sample"
            stage = "retrospective_observation_only"
        # Do not reuse ETF values as part of turnover stage or add them to financing/other flows.
        etfs = etf_report(market.get("etfs", []), evidence, prior_close, current_close)
        for row in (prev, curr):
            del row["members"]
        return {"status": quality([cohort_proof, prev["evidence"], curr["evidence"]]), "universe": market["universe"],
                "currency": currency, "cohort_id": cohort["id"], "cohort_size": len(members),
                "cohort_selection_mode": selection_mode,
                "cohort_evidence": cohort_proof, "prior": prev, "current": curr, "turnover_share_ratio": ratio,
                "stage": stage, "candidates": candidates, "etfs": etfs,
                "note": "Turnover is not net inflow; equal-weight cohort return is not an official sector index."}
    except (KeyError, ResearchUnavailable) as exc:
        return unavailable(exc)


def analyze(payload: dict) -> dict:
    """Return reproducible research with evidence gates for data supplied as of cutoff."""
    if payload["schema_version"] != SCHEMA_VERSION:
        raise ValueError("unsupported schema_version")
    cutoff = timestamp(payload["as_of"])
    evidence = Evidence(payload["evidence"], cutoff)
    currency = payload["currency"]
    if not isinstance(currency, str) or len(currency) != 3 or not currency.isalpha() or not currency.isupper():
        raise ValueError("currency must be a three-letter uppercase code")
    events = events_report(payload.get("events", []), evidence)
    market_result = market_report(payload.get("market", {}), evidence, currency)
    if "daily_bar_import" in payload.get("market", {}):
        market_result["daily_bar_import"] = payload["market"]["daily_bar_import"]
    return {
        "schema_version": SCHEMA_VERSION, "sector": payload["sector"], "as_of": payload["as_of"],
        "currency": currency, "purpose": "scenario and observation research only; not investment advice",
        "events": events, "project_progress": project_progress(events),
        "scenarios": scenario_report(payload.get("scenarios", []), evidence),
        "market": market_result,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="point-in-time sector research JSON")
    parser.add_argument("--daily-bars", type=Path, help="optional standardized DSA daily-bar CSV")
    parser.add_argument("--amount-multiplier", type=float, help="verified CSV source amount unit scale")
    parser.add_argument("--require-point-in-time-market", action="store_true",
                        help="emit JSON but exit 3 unless market has complete primary point-in-time evidence")
    args = parser.parse_args(argv)
    if (args.daily_bars is None) != (args.amount_multiplier is None):
        parser.error("--daily-bars and --amount-multiplier must be supplied together")
    try:
        with args.input.open(encoding="utf-8") as stream:
            payload = json.load(stream)
        if args.daily_bars:
            with args.daily_bars.open(encoding="utf-8-sig", newline="") as stream:
                payload = import_standard_daily_bars(payload, stream, amount_multiplier=args.amount_multiplier)
        report = analyze(payload)
        print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        parser.exit(2, f"invalid sector research input: {exc}\n")
    market = report["market"]
    if args.require_point_in_time_market and (
        market["status"] != "available" or market.get("cohort_selection_mode") != "point_in_time"
    ):
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
