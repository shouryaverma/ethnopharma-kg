#!/usr/bin/env python3
"""
Streaming ingestor for the Creative Commons Zero LOTUS Natural Products dataset
(Zenodo Digital Object Identifier: 10.5281/zenodo.7534071).

Download `230106_frozen_metadata.csv.gz` from https://zenodo.org/records/7534071 and run:
  - Full stream up to a row limit:
      python -m etl.ingest_lotus --file 230106_frozen_metadata.csv.gz --limit 25000
  - Exhaustive match against all organisms currently in the database (recommended for clean knowledge graph density):
      python -m etl.ingest_lotus --file 230106_frozen_metadata.csv.gz --match-existing-organisms
"""

import argparse
import csv
import gzip
import re
from pathlib import Path

from etl.common import get_conn, is_valid_inchikey, normalize_kingdom, resolve_or_create_organism


def _extract_binomial(name: str) -> str:
    clean = re.sub(r"\(.*?\)", "", name or "").strip()
    parts = clean.split()
    return f"{parts[0]} {parts[1]}".lower() if len(parts) >= 2 else clean.lower()


def ingest_lotus_csv(
    db_path: Path,
    csv_gz_path: Path,
    limit: int = 10000,
    species_filter: set[str] | None = None,
    match_existing_organisms: bool = False,
    max_per_organism: int = 150,
) -> dict:
    conn = get_conn(db_path)
    stats = {
        "rows_read": 0,
        "rows_matched": 0,
        "compounds_inserted": 0,
        "classes_updated": 0,
        "pairs_inserted": 0,
    }

    with conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO sources (source_id, title, source_type, url_or_doi, publication_year, license, notes)
            VALUES (
                'SRC_LOTUS_ZENODO',
                'LOTUS Initiative Open Natural Products Frozen Dataset (Zenodo)',
                'open_database',
                'https://doi.org/10.5281/zenodo.7534071',
                2023,
                'Creative Commons Zero 1.0',
                'Exhaustive structure-organism natural product occurrences with NPClassifier chemical taxonomy and literature references.'
            )
            """
        )

    existing_binomial_map: dict[str, str] = {}
    if match_existing_organisms:
        for r in conn.execute("SELECT organism_id, scientific_name FROM organisms WHERE kingdom != 'mineral'"):
            raw_sci = r["scientific_name"]
            existing_binomial_map[_extract_binomial(raw_sci)] = r["organism_id"]
            # Also match parenthetical synonyms such as "(synonym Enantia chlorantha)"
            for m in re.findall(r"(?:synonym|syn\.)\s+([A-Z][a-z]+\s+[a-z\-]+)", raw_sci, re.IGNORECASE):
                existing_binomial_map[m.lower()] = r["organism_id"]

    per_org_counts: dict[str, int] = {}
    opener = gzip.open if str(csv_gz_path).endswith(".gz") else open
    with opener(csv_gz_path, "rt", encoding="utf-8", errors="replace") as f:
        reader = csv.DictReader(f)
        with conn:
            for row in reader:
                if limit and not match_existing_organisms and stats["rows_read"] >= limit:
                    break
                stats["rows_read"] += 1

                org_name = (row.get("organism_name") or "").strip()
                if not org_name:
                    continue

                org_id = None
                if match_existing_organisms:
                    b = _extract_binomial(org_name)
                    org_id = existing_binomial_map.get(b)
                    if not org_id:
                        continue
                    if max_per_organism and per_org_counts.get(org_id, 0) >= max_per_organism:
                        continue
                elif species_filter and org_name.lower() not in species_filter and _extract_binomial(org_name) not in species_filter:
                    continue

                ik = (row.get("structure_inchikey") or "").strip().upper()
                smiles = (row.get("structure_smiles") or "").strip()
                if not (is_valid_inchikey(ik) and smiles):
                    continue

                stats["rows_matched"] += 1
                if org_id is None:
                    family = (row.get("organism_taxonomy_06family") or "").strip() or None
                    kingdom = normalize_kingdom(row.get("organism_taxonomy_02kingdom"))
                    org_id = resolve_or_create_organism(conn, org_name, kingdom=kingdom, family=family)

                comp_name = (row.get("structure_nameTraditional") or row.get("structure_nameIupac") or ik).strip()
                chem_class = (
                    (row.get("structure_taxonomy_npclassifier_03class") or "").strip()
                    or (row.get("structure_taxonomy_npclassifier_02superclass") or "").strip()
                    or None
                )
                formula = (row.get("structure_molecular_formula") or "").strip() or None
                pubchem_cid = (row.get("structure_cid") or "").strip() or None
                if pubchem_cid and "." in pubchem_cid:
                    pubchem_cid = pubchem_cid.split(".")[0]
                try:
                    mw = round(float(row.get("structure_exact_mass") or 0), 2) or None
                except ValueError:
                    mw = None

                cur_c = conn.execute(
                    """
                    INSERT OR IGNORE INTO compounds
                    (inchikey, preferred_name, canonical_smiles, molecular_formula, molecular_weight, pubchem_cid, chemical_class)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (ik, comp_name[:200], smiles, formula, mw, pubchem_cid, chem_class),
                )
                stats["compounds_inserted"] += cur_c.rowcount

                if chem_class or pubchem_cid:
                    cur_u = conn.execute(
                        """
                        UPDATE compounds
                        SET chemical_class = CASE
                                WHEN chemical_class IS NULL
                                  OR chemical_class LIKE 'Natural Product (%'
                                THEN COALESCE(?, chemical_class)
                                ELSE chemical_class
                            END,
                            pubchem_cid = COALESCE(pubchem_cid, ?),
                            molecular_formula = COALESCE(molecular_formula, ?),
                            molecular_weight = COALESCE(molecular_weight, ?)
                        WHERE inchikey = ?
                        """,
                        (chem_class, pubchem_cid, formula, mw, ik),
                    )
                    if cur_u.rowcount and chem_class:
                        stats["classes_updated"] += 1

                doi = (row.get("reference_doi") or "").strip()
                notes = f"LOTUS reference Digital Object Identifier: {doi}" if doi else None
                cur_p = conn.execute(
                    """
                    INSERT OR IGNORE INTO organism_compounds
                    (organism_id, inchikey, part_used, concentration_notes, is_primary_active, evidence_tier, source_id)
                    VALUES (?, ?, 'whole organism occurrence', ?, 0, 'phytochemical_isolation', 'SRC_LOTUS_ZENODO')
                    """,
                    (org_id, ik, notes),
                )
                if cur_p.rowcount:
                    stats["pairs_inserted"] += 1
                    per_org_counts[org_id] = per_org_counts.get(org_id, 0) + 1

    conn.close()
    return stats


def main():
    parser = argparse.ArgumentParser(description="Ingest LOTUS frozen metadata into the EthnoPharma Knowledge Graph.")
    parser.add_argument("--db", default="data/ethnopharma.db")
    parser.add_argument("--file", required=True, help="Path to 230106_frozen_metadata.csv.gz")
    parser.add_argument("--limit", type=int, default=10000, help="Max rows to process when not matching existing organisms (0 = all).")
    parser.add_argument(
        "--match-existing-organisms",
        action="store_true",
        help="Scan entire LOTUS dump and ingest every verified phytochemical belonging to organisms already in the database.",
    )
    parser.add_argument("--max-per-organism", type=int, default=150, help="Cap LOTUS compounds added per existing organism.")
    args = parser.parse_args()
    res = ingest_lotus_csv(
        Path(args.db),
        Path(args.file),
        limit=args.limit,
        match_existing_organisms=args.match_existing_organisms,
        max_per_organism=args.max_per_organism,
    )
    print(f"[OK] LOTUS ingestion complete: {res}")


if __name__ == "__main__":
    main()
