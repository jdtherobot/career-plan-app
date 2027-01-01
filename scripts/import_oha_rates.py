"""Load OHA rows for overseas stations from official_sources/oha_rent_ceilings_2026-12_republished.csv.

    python3 scripts/import_oha_rates.py   # then scripts/import_official_rates.py for COLA indexes

Rows already marked "official" (owner-supplied DTMO results) are never overwritten.
"""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CSV = ROOT / "official_sources" / "oha_rent_ceilings_2026-12_republished.csv"
DATA = ROOT / "planner_app" / "data_overseas_2026.json"
MANIFEST = ROOT / "official_sources" / "manifest.json"
GRADES = [f"E-{n}" for n in range(1, 10)]


def records() -> list[dict]:
    lines = [l for l in CSV.read_text(encoding="utf-8").splitlines() if not l.startswith("#")]
    return list(csv.DictReader(lines))


def oha_rows(rec: dict) -> list[dict]:
    rows = []
    for grade in GRADES:
        ceiling = rec["E1_E4" if grade <= "E-4" else grade.replace("-", "")]
        for dependents in (False, True):
            row = {"grade": grade, "dependents": dependents, "rentLocal": None, "uaLocal": None, "mihaLocal": None,
                   "status": "missing"}
            if ceiling:
                row.update({
                    "rentLocal": round(float(ceiling) * (1 if dependents else 0.9), 2),
                    "uaLocal": round(float(rec["ua_with_deps"]) * (1 if dependents else 0.75), 2),
                    "mihaLocal": float(rec["miha"]), "status": "republished",
                    "ratesEffective": rec["rates_effective"], "verifiedOn": "2026-12-31",
                    "verifiedBy": f"DTMO table republished by {rec['source_title'].split(' (')[0]}, effective "
                                  f"{rec['rates_effective']}" + ("" if dependents else "; without dependents = 90% rent / 75% utility (FMR 7A ch. 26)")
                                  + ". Confirm in the DTMO calculator before relying on it.",
                    "sourceTitle": rec["source_title"], "sourceUrl": rec["source_url"],
                })
            rows.append(row)
    return rows


def main() -> None:
    data = json.loads(DATA.read_text(encoding="utf-8"))
    data["policy"] = ("Military allowances are DTMO values: 'official' rows come from a DTMO result supplied by the owner, "
                      "'republished' rows from sites that copy DTMO's tables. Anything else is 'missing' and pays $0 with a "
                      "warning — never an estimate.")
    for rec in records():
        station = data["stations"].get(rec["station_id"])
        new = oha_rows(rec)
        if station:
            keep = {(r["grade"], r["dependents"]): r for r in station["oha"] if r["status"] == "official"}
            station["oha"] = [keep.get((r["grade"], r["dependents"]), r) for r in new]
            continue
        data["stations"][rec["station_id"]] = {
            "label": rec["label"], "dtmoLocality": rec["dtmo_locality"], "currency": rec["currency"],
            "roeLocalPerUsd": float(rec["local_per_usd"]), "roeEffective": rec["roe_effective"],
            "ratesEffective": rec["rates_effective"], "status": "republished", "oha": new, "cola": [
                {"grade": g, "dependents": d, "monthlyUsd": None, "status": "missing"} for g in GRADES for d in (False, True)],
            "colaNote": "Computed from DTMO's index and spendable income tables; enter a monthly figure here to override.",
            "notes": "No researched living costs for this base: the planner uses your own budget for food, transport, etc. there.",
            "sources": [{"title": rec["source_title"], "url": rec["source_url"]}],
        }
    DATA.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    docs = [d for d in manifest["documents"] if d["id"] != "oha-republished-2026-12"]
    docs.append({
        "id": "oha-republished-2026-12", "agency": "Defense Travel Management Office (DTMO) — republished",
        "title": "OHA rent ceilings by grade, overseas bases (tables effective November–December 2026)",
        "detail": ("DTMO's site refuses automated access, so these figures were transcribed from sites that republish its "
                   "tables. Partly verified: E-5 ceilings, utility and move-in allowances were compared across sites, and the UK "
                   "utility (£831 × 75% = £623.25) and move-in (£502) figures match the official Alconbury result. "
                   "Most other grades rest on one or two sites."),
        "officialUrl": "https://www.travel.dod.mil/Allowances/Overseas-Housing-Allowance/",
        "effective": "2026-12-16", "retrieved": "2026-12-31", "retrievedBy": "Transcribed from the sites named in the file",
        "file": CSV.name, "sha256": hashlib.sha256(CSV.read_bytes()).hexdigest(), "status": "reconstructed",
        "values": [{"label": f"{r['label']} · E-7", "value": f"{r['currency']} {float(r['E7']) * .9:,.0f} without / {float(r['E7']):,.0f} with dependents"}
                   for r in records()],
        "feeds": ["OHA at overseas bases (rows marked 'republished')"],
    })
    manifest["documents"] = docs
    MANIFEST.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
