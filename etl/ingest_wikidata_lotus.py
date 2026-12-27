#!/usr/bin/env python3
"""
Live Wikidata / LOTUS Creative Commons Zero Natural Products Enricher (SPARQL).
Supports two modes:
  1. Species occurrence query (`wdt:P703` "found in taxon"): pulls verified phytochemicals
     for organisms in the database.
  2. Batched InChIKey cross-referencing (`VALUES ?inchikey`): resolves ChEMBL identifiers
     (`wdt:P592`) and PubChem Compound identifiers (`wdt:P662`) for thousands of existing
     LOTUS compounds in seconds so Open Targets can link them to clinical targets and diseases.
"""

import argparse
import re
import time
from pathlib import Path

import requests

from etl.common import get_conn, http_session, is_valid_inchikey, normalize_formula

WIKIDATA_SPARQL_URL = "https://query.wikidata.org/sparql"

SPECIES_QUERY_TEMPLATE = """
SELECT DISTINCT ?compoundLabel ?inchikey ?smiles ?formula ?mass ?pubchem ?chembl WHERE {{
  ?taxon wdt:P225 "{species}" .
  ?compound wdt:P703 ?taxon .
  ?compound wdt:P235 ?inchikey .
  ?compound wdt:P233 ?smiles .
  OPTIONAL {{ ?compound wdt:P274 ?formula . }}
  OPTIONAL {{ ?compound wdt:P2067 ?mass . }}
  OPTIONAL {{ ?compound wdt:P662 ?pubchem . }}
  OPTIONAL {{ ?compound wdt:P592 ?chembl . }}
  ?compound rdfs:label ?compoundLabel .
  FILTER(LANG(?compoundLabel) = "en")
  FILTER(!STRSTARTS(?compoundLabel, "Q"))
}}
ORDER BY DESC(BOUND(?chembl)) DESC(BOUND(?pubchem)) STRLEN(?compoundLabel)
LIMIT {limit}
"""

BATCH_XREF_TEMPLATE = """
SELECT DISTINCT ?inchikey ?chembl ?pubchem WHERE {{
  VALUES ?inchikey {{ {values} }}
  ?compound wdt:P235 ?inchikey .
  OPTIONAL {{ ?compound wdt:P592 ?chembl . }}
  OPTIONAL {{ ?compound wdt:P662 ?pubchem . }}
  FILTER(BOUND(?chembl) || BOUND(?pubchem))
}}
"""


def _extract_binomial(scientific_name: str) -> str | None:
    clean = re.sub(r"\(.*?\)", "", scientific_name).strip()
    parts = clean.split()
    if len(parts) < 2:
        return None
    genus, epithet = parts[0], parts[1]
    if not re.match(r"^[A-Z][a-z]+$", genus) or not re.match(r"^[a-z\-]+$", epithet):
        return None
    return f"{genus} {epithet}"


def _clean_compound_label(label: str, inchikey: str) -> str:
    txt = label.strip()
    if not txt or re.match(r"^Q\d+$", txt):
        return inchikey
    return txt[:180]


def resolve_chembl_ids_from_wikidata(
    db_path: Path,
    batch_size: int = 120,
    delay_sec: float = 0.4,
    limit: int = 0,
) -> dict:
    """Resolve ChEMBL and PubChem identifiers for compounds missing chembl_id using batched Wikidata SPARQL."""
    conn = get_conn(db_path)
    session = http_session(user_agent="EthnoPharma-Knowledge-Graph/2.1 (Open Science Research)")
    stats = {"checked": 0, "chembl_resolved": 0, "pubchem_resolved": 0, "errors": 0}

    sql = "SELECT inchikey FROM compounds WHERE chembl_id IS NULL ORDER BY preferred_name"
    if limit and limit > 0:
        sql += f" LIMIT {int(limit)}"
    keys = [r["inchikey"] for r in conn.execute(sql).fetchall() if is_valid_inchikey(r["inchikey"])]

    for i in range(0, len(keys), batch_size):
        chunk = keys[i : i + batch_size]
        stats["checked"] += len(chunk)
        vals = " ".join(f'"{k}"' for k in chunk)
        query = BATCH_XREF_TEMPLATE.format(values=vals)
        try:
            resp = session.post(
                WIKIDATA_SPARQL_URL,
                data={"query": query},
                headers={"Accept": "application/sparql-results+json"},
                timeout=35,
            )
            if resp.status_code == 429:
                time.sleep(3.0)
                resp = session.post(
                    WIKIDATA_SPARQL_URL,
                    data={"query": query},
                    headers={"Accept": "application/sparql-results+json"},
                    timeout=35,
                )
            resp.raise_for_status()
            bindings = resp.json().get("results", {}).get("bindings") or []
            with conn:
                for b in bindings:
                    ik = (b.get("inchikey", {}).get("value") or "").strip().upper()
                    chembl = (b.get("chembl", {}).get("value") or "").strip().upper() or None
                    pubchem = (b.get("pubchem", {}).get("value") or "").strip() or None
                    if chembl:
                        cur = conn.execute(
                            "UPDATE compounds SET chembl_id = COALESCE(chembl_id, ?) WHERE inchikey = ?",
                            (chembl, ik),
                        )
                        stats["chembl_resolved"] += cur.rowcount
                    if pubchem:
                        cur = conn.execute(
                            "UPDATE compounds SET pubchem_cid = COALESCE(pubchem_cid, ?) WHERE inchikey = ?",
                            (pubchem, ik),
                        )
                        stats["pubchem_resolved"] += cur.rowcount
        except requests.RequestException as exc:
            stats["errors"] += 1
            print(f"[WARN] Wikidata batch cross-reference failed on batch {i // batch_size}: {exc}")
        time.sleep(delay_sec)

    conn.close()
    return stats


def enrich_from_wikidata_lotus(
    db_path: Path,
    per_species: int = 35,
    delay_sec: float = 0.5,
    max_species: int = 0,
) -> dict:
    conn = get_conn(db_path)
    session = http_session(user_agent="EthnoPharma-Knowledge-Graph/2.1 (Open Science Ethnopharmacology)")
    stats = {
        "species_queried": 0,
        "species_matched": 0,
        "compounds_added": 0,
        "links_added": 0,
        "chembl_ids_found": 0,
        "errors": 0,
    }

    with conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO sources (source_id, title, source_type, url_or_doi, publication_year, license, notes)
            VALUES (
                'SRC_WIKIDATA_LOTUS',
                'LOTUS Natural Products on Wikidata (Creative Commons Zero Live SPARQL)',
                'open_database',
                'https://doi.org/10.7554/eLife.70780',
                2022,
                'Creative Commons Zero',
                'Structured organism-to-compound occurrences retrieved live from Wikidata and the LOTUS Initiative.'
            )
            """
        )

    organisms = conn.execute(
        "SELECT organism_id, scientific_name, kingdom FROM organisms WHERE kingdom != 'mineral' ORDER BY scientific_name"
    ).fetchall()
    if max_species and max_species > 0:
        organisms = organisms[:max_species]

    for org in organisms:
        binomial = _extract_binomial(org["scientific_name"])
        if not binomial:
            continue
        stats["species_queried"] += 1
        query = SPECIES_QUERY_TEMPLATE.format(species=binomial.replace('"', ""), limit=int(per_species))

        try:
            resp = session.get(
                WIKIDATA_SPARQL_URL,
                params={"query": query, "format": "json"},
                headers={"Accept": "application/sparql-results+json"},
                timeout=30,
            )
            if resp.status_code == 429:
                time.sleep(3.0)
                resp = session.get(
                    WIKIDATA_SPARQL_URL,
                    params={"query": query, "format": "json"},
                    headers={"Accept": "application/sparql-results+json"},
                    timeout=30,
                )
            resp.raise_for_status()
            bindings = resp.json().get("results", {}).get("bindings") or []
            if not bindings:
                time.sleep(delay_sec)
                continue

            stats["species_matched"] += 1
            seen_ik: set[str] = set()
            with conn:
                for b in bindings:
                    ik = (b.get("inchikey", {}).get("value") or "").strip().upper()
                    smiles = (b.get("smiles", {}).get("value") or "").strip()
                    if not (is_valid_inchikey(ik) and smiles) or ik in seen_ik:
                        continue
                    seen_ik.add(ik)

                    label = _clean_compound_label(b.get("compoundLabel", {}).get("value") or "", ik)
                    formula = normalize_formula(b.get("formula", {}).get("value"))
                    pubchem = (b.get("pubchem", {}).get("value") or "").strip() or None
                    chembl = (b.get("chembl", {}).get("value") or "").strip().upper() or None
                    try:
                        mass = round(float(b.get("mass", {}).get("value")), 2) if b.get("mass") else None
                    except (TypeError, ValueError):
                        mass = None

                    cur_c = conn.execute(
                        """
                        INSERT OR IGNORE INTO compounds
                        (inchikey, preferred_name, canonical_smiles, molecular_formula, molecular_weight,
                         chembl_id, pubchem_cid, chemical_class, max_clinical_phase)
                        VALUES (?, ?, ?, ?, ?, ?, ?, 'Natural Product (LOTUS Wikidata)', 0)
                        """,
                        (ik, label, smiles, formula, mass, chembl, pubchem),
                    )
                    stats["compounds_added"] += cur_c.rowcount
                    if chembl:
                        conn.execute(
                            "UPDATE compounds SET chembl_id = COALESCE(chembl_id, ?) WHERE inchikey = ?",
                            (chembl, ik),
                        )
                        stats["chembl_ids_found"] += 1
                    if pubchem:
                        conn.execute(
                            "UPDATE compounds SET pubchem_cid = COALESCE(pubchem_cid, ?) WHERE inchikey = ?",
                            (pubchem, ik),
                        )

                    cur_l = conn.execute(
                        """
                        INSERT OR IGNORE INTO organism_compounds
                        (organism_id, inchikey, part_used, is_primary_active, evidence_tier, source_id)
                        VALUES (?, ?, 'whole organism occurrence', 0, 'phytochemical_isolation', 'SRC_WIKIDATA_LOTUS')
                        """,
                        (org["organism_id"], ik),
                    )
                    stats["links_added"] += cur_l.rowcount
        except requests.RequestException as exc:
            stats["errors"] += 1
            print(f"[WARN] Wikidata/LOTUS query failed for {binomial}: {exc}")
        time.sleep(delay_sec)

    conn.close()
    return stats


def main():
    parser = argparse.ArgumentParser(description="Enrich organisms and cross-reference ChEMBL IDs via Wikidata/LOTUS SPARQL.")
    parser.add_argument("--db", default="data/ethnopharma.db")
    parser.add_argument("--per-species", type=int, default=35)
    parser.add_argument("--max-species", type=int, default=0)
    parser.add_argument("--resolve-chembl", action="store_true", help="Batch-resolve ChEMBL IDs for all compounds missing chembl_id.")
    args = parser.parse_args()
    if args.resolve_chembl:
        print(f"[OK] Wikidata ChEMBL resolution: {resolve_chembl_ids_from_wikidata(Path(args.db))}")
    else:
        print(f"[OK] Wikidata/LOTUS enrichment: {enrich_from_wikidata_lotus(Path(args.db), per_species=args.per_species, max_species=args.max_species)}")


if __name__ == "__main__":
    main()
