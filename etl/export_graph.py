#!/usr/bin/env python3
"""
Export EthnoPharma-KG SQLite database into PostgreSQL SQL inserts or Neo4j 5 Cypher
MERGE statements so scaling to Docker Postgres / Neo4j works end-to-end.
"""

import argparse
import json
from pathlib import Path

from etl.common import get_conn

TABLES_IN_ORDER = [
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


def _pg_literal(val) -> str:
    if val is None:
        return "NULL"
    if isinstance(val, (int, float)):
        return str(val)
    escaped = str(val).replace("'", "''")
    return f"'{escaped}'"


def export_postgres_sql(db_path: Path, out_path: Path) -> int:
    conn = get_conn(db_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    total_rows = 0
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("-- Auto-generated PostgreSQL seed dump from EthnoPharma-KG SQLite\nBEGIN;\n\n")
        for tbl in TABLES_IN_ORDER:
            rows = conn.execute(f"SELECT * FROM {tbl}").fetchall()
            if not rows:
                continue
            cols = [c for c in rows[0].keys() if c != "id"]
            col_list = ", ".join(cols)
            for r in rows:
                vals = ", ".join(_pg_literal(r[c]) for c in cols)
                f.write(f"INSERT INTO {tbl} ({col_list}) VALUES ({vals}) ON CONFLICT DO NOTHING;\n")
                total_rows += 1
            f.write("\n")
        f.write("COMMIT;\n")
    conn.close()
    return total_rows


def _cypher_str(val) -> str:
    return json.dumps("" if val is None else str(val), ensure_ascii=False)


def export_neo4j_cypher(db_path: Path, out_path: Path) -> int:
    conn = get_conn(db_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    statements = 0
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("// Auto-generated Neo4j 5 Cypher import from EthnoPharma-KG SQLite\n\n")
        for r in conn.execute("SELECT * FROM organisms"):
            dg = conn.execute(
                "SELECT * FROM ayurveda_dravyaguna WHERE organism_id = ?", (r["organism_id"],)
            ).fetchone()
            extra = ""
            if dg:
                extra = (
                    f", o.sanskrit_name = {_cypher_str(dg['sanskrit_name'])}"
                    f", o.dosha_karma = {_cypher_str(dg['dosha_karma'])}"
                    f", o.shodhana_required = {int(dg['shodhana_required'])}"
                )
            f.write(
                f"MERGE (o:Organism {{organism_id: {_cypher_str(r['organism_id'])}}}) "
                f"SET o.scientific_name = {_cypher_str(r['scientific_name'])}, "
                f"o.kingdom = {_cypher_str(r['kingdom'])}, "
                f"o.family = {_cypher_str(r['family'])}{extra};\n"
            )
            statements += 1

        for r in conn.execute("SELECT * FROM compounds"):
            f.write(
                f"MERGE (c:Compound {{inchikey: {_cypher_str(r['inchikey'])}}}) "
                f"SET c.preferred_name = {_cypher_str(r['preferred_name'])}, "
                f"c.chembl_id = {_cypher_str(r['chembl_id'])}, "
                f"c.chemical_class = {_cypher_str(r['chemical_class'])}, "
                f"c.max_clinical_phase = {int(r['max_clinical_phase'] or 0)};\n"
            )
            statements += 1

        for r in conn.execute("SELECT * FROM protein_targets"):
            f.write(
                f"MERGE (t:ProteinTarget {{target_id: {_cypher_str(r['target_id'])}}}) "
                f"SET t.gene_symbol = {_cypher_str(r['gene_symbol'])}, "
                f"t.target_name = {_cypher_str(r['target_name'])}, "
                f"t.target_organism = {_cypher_str(r['target_organism'])};\n"
            )
            statements += 1

        for r in conn.execute("SELECT * FROM diseases"):
            f.write(
                f"MERGE (d:Disease {{disease_id: {_cypher_str(r['disease_id'])}}}) "
                f"SET d.disease_name = {_cypher_str(r['disease_name'])}, "
                f"d.therapeutic_area = {_cypher_str(r['therapeutic_area'])};\n"
            )
            statements += 1

        for r in conn.execute("SELECT * FROM formulations"):
            f.write(
                f"MERGE (fm:Formulation {{formulation_id: {_cypher_str(r['formulation_id'])}}}) "
                f"SET fm.name = {_cypher_str(r['name'])}, fm.tradition = {_cypher_str(r['tradition'])}, "
                f"fm.safety_severity = {_cypher_str(r['safety_severity'])}\n"
                f"WITH fm MATCH (o:Organism {{organism_id: {_cypher_str(r['organism_id'])}}}) "
                f"MERGE (fm)-[:USES_ORGANISM]->(o);\n"
            )
            statements += 1

        for r in conn.execute("SELECT * FROM organism_compounds"):
            f.write(
                f"MATCH (o:Organism {{organism_id: {_cypher_str(r['organism_id'])}}}), "
                f"(c:Compound {{inchikey: {_cypher_str(r['inchikey'])}}}) "
                f"MERGE (o)-[:CONTAINS {{part_used: {_cypher_str(r['part_used'])}, "
                f"is_primary_active: {int(r['is_primary_active'] or 0)}}}]->(c);\n"
            )
            statements += 1

        for r in conn.execute("SELECT * FROM compound_targets"):
            f.write(
                f"MATCH (c:Compound {{inchikey: {_cypher_str(r['inchikey'])}}}), "
                f"(t:ProteinTarget {{target_id: {_cypher_str(r['target_id'])}}}) "
                f"MERGE (c)-[:MODULATES {{action_type: {_cypher_str(r['action_type'])}}}]->(t);\n"
            )
            statements += 1

        for r in conn.execute("SELECT * FROM target_diseases"):
            f.write(
                f"MATCH (t:ProteinTarget {{target_id: {_cypher_str(r['target_id'])}}}), "
                f"(d:Disease {{disease_id: {_cypher_str(r['disease_id'])}}}) "
                f"MERGE (t)-[:ASSOCIATED_WITH {{association_score: {float(r['association_score'])}}}]->(d);\n"
            )
            statements += 1

    conn.close()
    return statements


def main():
    parser = argparse.ArgumentParser(description="Export EthnoPharma-KG SQLite DB to PostgreSQL or Neo4j.")
    parser.add_argument("--db", default="data/ethnopharma.db")
    parser.add_argument("--format", choices=["postgres", "neo4j"], required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    if args.format == "postgres":
        n = export_postgres_sql(Path(args.db), Path(args.out))
        print(f"[OK] Exported {n} PostgreSQL INSERT statements to {args.out}")
    else:
        n = export_neo4j_cypher(Path(args.db), Path(args.out))
        print(f"[OK] Exported {n} Neo4j Cypher statements to {args.out}")


if __name__ == "__main__":
    main()
