#!/usr/bin/env python3
"""
Generic tabular CSV importer for regional ethnopharmacology exports
(IMPPAT 3.0, HERB / TCMSP, AfroDb, NuBBE DB).

Expected columns (case-insensitive, flexible aliases):
  scientific_name, vernacular_name (optional), kingdom (optional), part_used,
  compound_name, inchikey (or smiles if RDKit installed), smiles, chembl_id (optional)
"""

import argparse
import csv
from pathlib import Path

from etl.common import (
    get_conn,
    is_valid_inchikey,
    normalize_kingdom,
    resolve_or_create_organism,
    smiles_to_inchikey,
)


def ingest_regional_csv(db_path: Path, csv_path: Path, tradition: str, source_id: str) -> dict:
    conn = get_conn(db_path)
    stats = {"rows_read": 0, "links_inserted": 0, "skipped_no_inchikey": 0}

    with conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO sources (source_id, title, source_type, publication_year)
            VALUES (?, ?, 'open_database', 2026)
            """,
            (source_id, f"Regional CSV Import ({tradition}): {csv_path.name}"),
        )

    with open(csv_path, "r", encoding="utf-8", errors="replace") as f:
        reader = csv.DictReader(f)
        with conn:
            for raw in reader:
                stats["rows_read"] += 1
                row = {k.strip().lower(): (v or "").strip() for k, v in raw.items() if k}

                org_name = row.get("scientific_name") or row.get("plant_name") or row.get("organism")
                smiles = row.get("smiles") or row.get("canonical_smiles") or ""
                ik = (row.get("inchikey") or row.get("standard_inchikey") or "").upper()
                if not is_valid_inchikey(ik) and smiles:
                    ik = smiles_to_inchikey(smiles) or ""
                if not org_name or not is_valid_inchikey(ik):
                    stats["skipped_no_inchikey"] += 1
                    continue

                kingdom = normalize_kingdom(row.get("kingdom"))
                family = row.get("family") or None
                org_id = resolve_or_create_organism(conn, org_name, kingdom=kingdom, family=family)
                part = row.get("part_used") or row.get("plant_part") or "unspecified"
                comp_name = row.get("compound_name") or row.get("phytochemical_name") or ik
                chembl_id = row.get("chembl_id") or None

                if row.get("vernacular_name"):
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO vernacular_names (organism_id, tradition, language, vernacular_name)
                        VALUES (?, ?, ?, ?)
                        """,
                        (org_id, tradition, row.get("language") or "Regional", row["vernacular_name"]),
                    )
                conn.execute(
                    """
                    INSERT OR IGNORE INTO compounds (inchikey, preferred_name, canonical_smiles, chembl_id)
                    VALUES (?, ?, ?, ?)
                    """,
                    (ik, comp_name, smiles or "UNKNOWN", chembl_id),
                )
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO organism_compounds
                    (organism_id, inchikey, part_used, is_primary_active, evidence_tier, source_id)
                    VALUES (?, ?, ?, 1, 'phytochemical_isolation', ?)
                    """,
                    (org_id, ik, part, source_id),
                )
                stats["links_inserted"] += cur.rowcount

    conn.close()
    return stats


def main():
    parser = argparse.ArgumentParser(description="Import regional ethnopharmacology CSV into EthnoPharma-KG.")
    parser.add_argument("--db", default="data/ethnopharma.db")
    parser.add_argument("--file", required=True)
    parser.add_argument(
        "--tradition",
        required=True,
        help="For example: Ayurveda, Traditional Chinese Medicine, African Traditional Medicine, South American Traditional Medicine, Unani Medicine, Siddha Medicine, Tibetan Medicine, Japanese Kampo Medicine, European Herbal Medicine",
    )
    parser.add_argument("--source-id", default="SRC_REGIONAL_CSV")
    args = parser.parse_args()
    res = ingest_regional_csv(Path(args.db), Path(args.file), args.tradition, args.source_id)
    print(f"[OK] Regional CSV import complete: {res}")


if __name__ == "__main__":
    main()
