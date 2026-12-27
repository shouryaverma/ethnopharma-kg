#!/usr/bin/env python3
"""
Enrich EthnoPharma Knowledge Graph compounds with COCONUT identifiers (`CNP...`)
and NPClassifier chemical classes from the open Zenodo COCONUT NPClassifier dataset
(https://zenodo.org/records/10629838, `coconut_predictions.zip` or `coconut_predictions.tsv`).
"""

import argparse
import csv
import io
import zipfile
from pathlib import Path

from etl.common import get_conn


def enrich_from_coconut_tsv(db_path: Path, tsv_or_zip: Path) -> dict:
    conn = get_conn(db_path)
    stats = {"rows_scanned": 0, "matched_compounds": 0}

    smiles_to_ik: dict[str, list[str]] = {}
    for r in conn.execute("SELECT inchikey, canonical_smiles FROM compounds WHERE canonical_smiles IS NOT NULL"):
        sm = r["canonical_smiles"].strip()
        if sm and sm != "UNKNOWN":
            smiles_to_ik.setdefault(sm, []).append(r["inchikey"])

    if not smiles_to_ik:
        conn.close()
        return stats

    def _process_stream(text_stream):
        reader = csv.DictReader(text_stream, delimiter="\t")
        with conn:
            for row in reader:
                stats["rows_scanned"] += 1
                sm = (row.get("smiles") or "").strip()
                if sm not in smiles_to_ik:
                    continue
                cid = (row.get("coconut_id") or "").strip() or None
                cclass = (
                    (row.get("prediction_class") or "").strip()
                    or (row.get("prediction_superclass") or "").strip()
                    or (row.get("prediction_pathway") or "").strip()
                    or None
                )
                for ik in smiles_to_ik[sm]:
                    cur = conn.execute(
                        """
                        UPDATE compounds
                        SET coconut_id = COALESCE(coconut_id, ?),
                            chemical_class = CASE
                                WHEN chemical_class IS NULL
                                  OR chemical_class LIKE 'Natural Product (%'
                                THEN COALESCE(?, chemical_class)
                                ELSE chemical_class
                            END
                        WHERE inchikey = ?
                        """,
                        (cid, cclass, ik),
                    )
                    stats["matched_compounds"] += cur.rowcount

    if str(tsv_or_zip).endswith(".zip"):
        with zipfile.ZipFile(tsv_or_zip) as zf:
            tsv_name = next((n for n in zf.namelist() if n.endswith(".tsv") and "__MACOSX" not in n), None)
            if not tsv_name:
                raise ValueError(f"No .tsv file found inside {tsv_or_zip}")
            with zf.open(tsv_name) as raw:
                _process_stream(io.TextIOWrapper(raw, encoding="utf-8", errors="replace"))
    else:
        with open(tsv_or_zip, "r", encoding="utf-8", errors="replace") as f:
            _process_stream(f)

    conn.close()
    return stats


def main():
    parser = argparse.ArgumentParser(description="Backfill COCONUT identifiers and NPClassifier chemical classes.")
    parser.add_argument("--db", default="data/ethnopharma.db")
    parser.add_argument("--file", required=True, help="Path to coconut_predictions.zip or coconut_predictions.tsv")
    args = parser.parse_args()
    res = enrich_from_coconut_tsv(Path(args.db), Path(args.file))
    print(f"[OK] COCONUT enrichment complete: {res}")


if __name__ == "__main__":
    main()
