#!/usr/bin/env python3
"""Master ETL command-line orchestrator for the EthnoPharma Knowledge Graph."""

import argparse
from pathlib import Path

from db.init_db import init_database
from etl.deduplicate import deduplicate_database
from etl.export_graph import export_neo4j_cypher, export_postgres_sql
from etl.ingest_chembl import enrich_from_chembl
from etl.ingest_coconut import enrich_from_coconut_tsv
from etl.ingest_lotus import ingest_lotus_csv
from etl.ingest_opentargets import enrich_drugs_from_opentargets, enrich_from_opentargets
from etl.ingest_pubchem import enrich_from_pubchem
from etl.ingest_wikidata_lotus import enrich_from_wikidata_lotus, resolve_chembl_ids_from_wikidata


def main():
    parser = argparse.ArgumentParser(description="Run EthnoPharma Knowledge Graph ETL pipeline stages.")
    parser.add_argument("--db", default="data/ethnopharma.db")
    parser.add_argument("--seed", action="store_true", help="Initialize or re-seed core database.")
    parser.add_argument("--reset", action="store_true", help="Reset database before seeding.")
    parser.add_argument("--lotus-file", default="", help="Path to Zenodo 230106_frozen_metadata.csv.gz.")
    parser.add_argument("--coconut-file", default="", help="Path to Zenodo coconut_predictions.zip or .tsv.")
    parser.add_argument("--enrich-wikidata", action="store_true", help="Pull live LOTUS natural products from Wikidata SPARQL.")
    parser.add_argument("--resolve-wikidata-chembl", action="store_true", help="Batch-resolve ChEMBL IDs via Wikidata for all compounds.")
    parser.add_argument("--per-species", type=int, default=35, help="Maximum LOTUS compounds per species.")
    parser.add_argument("--enrich-pubchem", action="store_true", help="Verify/backfill SMILES, formulas, PubChem CIDs and ChEMBL IDs.")
    parser.add_argument("--pubchem-limit", type=int, default=150)
    parser.add_argument("--enrich-chembl", action="store_true", help="Fetch live mechanisms and targets from ChEMBL REST.")
    parser.add_argument("--enrich-opentargets-drugs", action="store_true", help="Fetch drug mechanisms, targets and clinical phases from Open Targets.")
    parser.add_argument("--enrich-opentargets", action="store_true", help="Fetch live target-disease links from Open Targets.")
    parser.add_argument("--enrich-all", action="store_true", help="Run Wikidata ChEMBL resolution + Open Targets (drugs + target-disease).")
    parser.add_argument("--deduplicate", action="store_true", help="Run smart same-culture deduplication and merge pass.")
    parser.add_argument("--export-postgres", default="", help="Optional output path for PostgreSQL seed SQL dump.")
    parser.add_argument("--export-neo4j", default="", help="Optional output path for Neo4j Cypher dump.")
    args = parser.parse_args()

    db_path = Path(args.db)
    if args.seed or args.reset or not db_path.exists():
        init_database(db_path, reset=args.reset)
        print(f"[OK] Seeded database at {db_path}")

    if args.lotus_file:
        print("[INFO] Ingesting Zenodo LOTUS frozen metadata for existing organisms...")
        print(ingest_lotus_csv(db_path, Path(args.lotus_file), match_existing_organisms=True, max_per_organism=120))

    if args.coconut_file:
        print("[INFO] Enriching COCONUT identifiers and NPClassifier classes...")
        print(enrich_from_coconut_tsv(db_path, Path(args.coconut_file)))

    if args.enrich_wikidata:
        print("[INFO] Running live Wikidata/LOTUS species enrichment...")
        print(enrich_from_wikidata_lotus(db_path, per_species=args.per_species))

    if args.resolve_wikidata_chembl or args.enrich_all:
        print("[INFO] Batch-resolving ChEMBL and PubChem identifiers from Wikidata...")
        print(resolve_chembl_ids_from_wikidata(db_path))

    if args.enrich_pubchem:
        print("[INFO] Running live PubChem compound verification...")
        print(enrich_from_pubchem(db_path, limit=args.pubchem_limit))

    if args.enrich_chembl:
        print("[INFO] Running live ChEMBL enrichment...")
        print(enrich_from_chembl(db_path))

    if args.enrich_opentargets_drugs or args.enrich_all:
        print("[INFO] Running batched Open Targets drug mechanism and target enrichment...")
        print(enrich_drugs_from_opentargets(db_path))

    if args.enrich_opentargets or args.enrich_all:
        print("[INFO] Running Open Targets target-disease repurposing enrichment...")
        print(enrich_from_opentargets(db_path))

    if args.deduplicate or args.seed or args.reset or args.lotus_file or args.enrich_all:
        print("[INFO] Running smart same-culture deduplication and merge...")
        print(deduplicate_database(db_path))

    if args.export_postgres:
        n = export_postgres_sql(db_path, Path(args.export_postgres))
        print(f"[OK] Exported {n} PostgreSQL statements to {args.export_postgres}")

    if args.export_neo4j:
        n = export_neo4j_cypher(db_path, Path(args.export_neo4j))
        print(f"[OK] Exported {n} Neo4j Cypher statements to {args.export_neo4j}")


if __name__ == "__main__":
    main()
