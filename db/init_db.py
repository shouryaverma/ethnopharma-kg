#!/usr/bin/env python3
"""Initialize the EthnoPharma-KG SQLite database and load the curated multi-tradition seed."""

import argparse
import json
import os
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB = BASE_DIR / "data" / "ethnopharma.db"
SCHEMA_PATH = BASE_DIR / "db" / "schema.sql"
SEED_PATH = BASE_DIR / "data" / "seed_ethnopharma.json"


def init_database(db_path: Path = DEFAULT_DB, reset: bool = False) -> Path:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if reset and db_path.exists():
        db_path.unlink()

    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA foreign_keys = ON;")

    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    conn.executescript(schema_sql)

    seed = json.loads(SEED_PATH.read_text(encoding="utf-8"))

    with conn:
        for s in seed.get("sources", []):
            conn.execute(
                """
                INSERT OR REPLACE INTO sources
                (source_id, title, source_type, url_or_doi, publication_year, license, notes)
                VALUES (:source_id, :title, :source_type, :url_or_doi, :publication_year, :license, :notes)
                """,
                s,
            )

        for o in seed.get("organisms", []):
            row = dict(o)
            row["native_regions"] = json.dumps(row.get("native_regions", []), ensure_ascii=False)
            conn.execute(
                """
                INSERT OR REPLACE INTO organisms
                (organism_id, scientific_name, kingdom, family, ncbi_taxon_id, native_regions, conservation_status, description)
                VALUES (:organism_id, :scientific_name, :kingdom, :family, :ncbi_taxon_id, :native_regions, :conservation_status, :description)
                """,
                row,
            )

        for v in seed.get("vernacular_names", []):
            conn.execute(
                """
                INSERT OR IGNORE INTO vernacular_names
                (organism_id, tradition, language, vernacular_name, transliteration)
                VALUES (:organism_id, :tradition, :language, :vernacular_name, :transliteration)
                """,
                v,
            )

        for dg in seed.get("ayurveda_dravyaguna", []):
            conn.execute(
                """
                INSERT OR REPLACE INTO ayurveda_dravyaguna
                (organism_id, sanskrit_name, rasa, guna, virya, vipaka, dosha_karma,
                 therapeutic_class, shodhana_required, api_reference, source_id)
                VALUES (:organism_id, :sanskrit_name, :rasa, :guna, :virya, :vipaka, :dosha_karma,
                        :therapeutic_class, :shodhana_required, :api_reference, :source_id)
                """,
                dg,
            )

        for c in seed.get("compounds", []):
            conn.execute(
                """
                INSERT OR REPLACE INTO compounds
                (inchikey, preferred_name, canonical_smiles, molecular_formula, molecular_weight,
                 chembl_id, pubchem_cid, coconut_id, imppat_id, chemical_class,
                 max_clinical_phase, bioavailability_notes, cyp_interactions)
                VALUES (:inchikey, :preferred_name, :canonical_smiles, :molecular_formula, :molecular_weight,
                        :chembl_id, :pubchem_cid, :coconut_id, :imppat_id, :chemical_class,
                        :max_clinical_phase, :bioavailability_notes, :cyp_interactions)
                """,
                c,
            )

        for oc in seed.get("organism_compounds", []):
            conn.execute(
                """
                INSERT OR IGNORE INTO organism_compounds
                (organism_id, inchikey, part_used, concentration_notes, is_primary_active, evidence_tier, source_id)
                VALUES (:organism_id, :inchikey, :part_used, :concentration_notes, :is_primary_active, :evidence_tier, :source_id)
                """,
                oc,
            )

        for f in seed.get("formulations", []):
            conn.execute(
                """
                INSERT OR REPLACE INTO formulations
                (formulation_id, name, tradition, organism_id, part_used, preparation_method,
                 processing_required, vehicle_anupana, route, administration_timing,
                 traditional_dosage_reference, traditional_indication, modern_symptom_mapping,
                 safety_severity, toxicity_and_contraindications, evidence_tier, source_id)
                VALUES (:formulation_id, :name, :tradition, :organism_id, :part_used, :preparation_method,
                        :processing_required, :vehicle_anupana, :route, :administration_timing,
                        :traditional_dosage_reference, :traditional_indication, :modern_symptom_mapping,
                        :safety_severity, :toxicity_and_contraindications, :evidence_tier, :source_id)
                """,
                f,
            )

        for t in seed.get("protein_targets", []):
            conn.execute(
                """
                INSERT OR REPLACE INTO protein_targets
                (target_id, gene_symbol, target_name, target_organism, target_class)
                VALUES (:target_id, :gene_symbol, :target_name, :target_organism, :target_class)
                """,
                t,
            )

        for ct in seed.get("compound_targets", []):
            conn.execute(
                """
                INSERT OR IGNORE INTO compound_targets
                (inchikey, target_id, action_type, mechanism_of_action, potency_nm, evidence_tier, source_id)
                VALUES (:inchikey, :target_id, :action_type, :mechanism_of_action, :potency_nm, :evidence_tier, :source_id)
                """,
                ct,
            )

        for d in seed.get("diseases", []):
            conn.execute(
                """
                INSERT OR REPLACE INTO diseases
                (disease_id, disease_name, icd10_code, therapeutic_area)
                VALUES (:disease_id, :disease_name, :icd10_code, :therapeutic_area)
                """,
                d,
            )

        for td in seed.get("target_diseases", []):
            conn.execute(
                """
                INSERT OR IGNORE INTO target_diseases
                (target_id, disease_id, association_score, clinical_phase, repurposing_rationale, source_id)
                VALUES (:target_id, :disease_id, :association_score, :clinical_phase, :repurposing_rationale, :source_id)
                """,
                td,
            )

    conn.close()
    return db_path


def main():
    parser = argparse.ArgumentParser(description="Initialize EthnoPharma-KG SQLite database.")
    parser.add_argument("--db", default=os.getenv("ETHNOPHARMA_DB_PATH", str(DEFAULT_DB)))
    parser.add_argument("--reset", action="store_true", help="Drop existing DB file before re-seeding.")
    args = parser.parse_args()

    out = init_database(Path(args.db), reset=args.reset)
    conn = sqlite3.connect(str(out))
    tables = [
        "sources",
        "organisms",
        "vernacular_names",
        "ayurveda_dravyaguna",
        "compounds",
        "organism_compounds",
        "formulations",
        "protein_targets",
        "compound_targets",
        "diseases",
        "target_diseases",
    ]
    counts = {tbl: conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0] for tbl in tables}
    conn.close()
    print(f"[OK] Database ready at: {out}")
    for k, v in counts.items():
        print(f"     - {k}: {v} rows")


if __name__ == "__main__":
    main()
