#!/usr/bin/env python3
"""
Live Open Targets Platform Version 4 GraphQL Enricher (High-Throughput Batched).
Provides two enrichment stages:
  1. Batched Drug Mechanisms & Clinical Phases (`drugs(chemblIds: [...])`):
     Resolves all compounds with ChEMBL identifiers in batches of 40 into validated human
     protein targets (with Swiss-Prot UniProt accession and gene symbol), mechanisms of action,
     maximum clinical trial phase, and clinical indications.
  2. Target-Disease Repurposing Associations (`target(ensemblId)`):
     Queries top clinical and genetic disease associations with real therapeutic areas
     for every human protein target with a gene symbol.
"""

import argparse
import time
from pathlib import Path

import requests

from etl.common import get_conn, http_session

OT_GRAPHQL_URL = "https://api.platform.opentargets.org/api/v4/graphql"

STAGE_TO_PHASE = {
    "APPROVAL": 4,
    "PHASE_4": 4,
    "PHASE_3": 3,
    "PHASE_2_3": 3,
    "PHASE_2": 2,
    "PHASE_1_2": 2,
    "PHASE_1": 1,
    "EARLY_PHASE_1": 1,
    "PRECLINICAL": 0,
}

BATCH_DRUGS_QUERY = """
query BatchDrugs($ids: [String!]!) {
  drugs(chemblIds: $ids) {
    id
    name
    maximumClinicalStage
    mechanismsOfAction {
      rows {
        actionType
        mechanismOfAction
        targets {
          id
          approvedSymbol
          approvedName
          proteinIds {
            id
            source
          }
        }
      }
    }
    indications {
      rows {
        maxClinicalStage
        disease {
          id
          name
          therapeuticAreas {
            name
          }
        }
      }
    }
  }
}
"""

SEARCH_TARGET_QUERY = """
query SearchTarget($q: String!) {
  search(queryString: $q, entityNames: ["target"], page: {index: 0, size: 1}) {
    hits {
      id
      name
      entity
    }
  }
}
"""

ASSOC_QUERY = """
query TargetDiseases($ensemblId: String!, $size: Int!) {
  target(ensemblId: $ensemblId) {
    id
    approvedSymbol
    associatedDiseases(page: {index: 0, size: $size}) {
      rows {
        score
        disease {
          id
          name
          therapeuticAreas {
            name
          }
        }
      }
    }
  }
}
"""


def _ensure_source(conn) -> None:
    with conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO sources (source_id, title, source_type, url_or_doi, publication_year, license)
            VALUES ('SRC_OPENTARGETS_API', 'Open Targets Platform GraphQL Live Enrichment', 'open_database',
                    'https://api.platform.opentargets.org/api/v4/graphql', 2026, 'Creative Commons Zero')
            """
        )


def _stage_to_phase(stage: str | None) -> int:
    if not stage:
        return 0
    return STAGE_TO_PHASE.get(stage.upper(), 0)


def _pick_uniprot_id(target: dict) -> str:
    for pid in target.get("proteinIds") or []:
        if pid.get("source") == "uniprot_swissprot" and pid.get("id"):
            return pid["id"]
    return target["id"]


def enrich_drugs_from_opentargets(
    db_path: Path,
    batch_size: int = 40,
    delay_sec: float = 0.15,
    limit: int = 0,
) -> dict:
    """Pull validated drug clinical phases, mechanisms of action, and Swiss-Prot targets in batches."""
    conn = get_conn(db_path)
    session = http_session()
    _ensure_source(conn)

    stats = {
        "compounds_checked": 0,
        "drugs_matched": 0,
        "targets_added": 0,
        "mechanisms_added": 0,
        "indication_diseases_added": 0,
    }

    sql = """
        SELECT inchikey, preferred_name, chembl_id
        FROM compounds
        WHERE chembl_id IS NOT NULL AND TRIM(chembl_id) != ''
        ORDER BY max_clinical_phase DESC, preferred_name
    """
    if limit and limit > 0:
        sql += f" LIMIT {int(limit)}"
    compounds = conn.execute(sql).fetchall()

    chembl_to_rows: dict[str, list] = {}
    for c in compounds:
        cid = c["chembl_id"].strip().upper()
        chembl_to_rows.setdefault(cid, []).append(c)

    unique_ids = list(chembl_to_rows.keys())
    for i in range(0, len(unique_ids), batch_size):
        chunk = unique_ids[i : i + batch_size]
        stats["compounds_checked"] += len(chunk)
        try:
            resp = session.post(
                OT_GRAPHQL_URL,
                json={"query": BATCH_DRUGS_QUERY, "variables": {"ids": chunk}},
                timeout=30,
            )
            resp.raise_for_status()
            drugs = (resp.json().get("data") or {}).get("drugs") or []

            with conn:
                for drug in drugs:
                    if not drug:
                        continue
                    cid = (drug.get("id") or "").upper()
                    matched_rows = chembl_to_rows.get(cid) or []
                    if not matched_rows:
                        continue

                    stats["drugs_matched"] += 1
                    phase = _stage_to_phase(drug.get("maximumClinicalStage"))
                    evidence_tier = "approved_mechanism" if phase >= 4 else ("human_clinical" if phase >= 1 else "in_vitro")

                    moa_rows = (drug.get("mechanismsOfAction") or {}).get("rows") or []
                    ind_rows = (drug.get("indications") or {}).get("rows") or []

                    for c in matched_rows:
                        conn.execute(
                            """
                            UPDATE compounds
                            SET max_clinical_phase = MAX(COALESCE(max_clinical_phase, 0), ?)
                            WHERE inchikey = ?
                            """,
                            (phase, c["inchikey"]),
                        )

                        linked_target_ids: list[tuple[str, str]] = []
                        for moa in moa_rows:
                            action = (moa.get("actionType") or "MODULATOR").upper()
                            moa_text = moa.get("mechanismOfAction") or action
                            for tgt in moa.get("targets") or []:
                                symbol = tgt.get("approvedSymbol")
                                existing = None
                                if symbol:
                                    existing = conn.execute(
                                        "SELECT target_id FROM protein_targets WHERE UPPER(gene_symbol) = UPPER(?) LIMIT 1",
                                        (symbol,),
                                    ).fetchone()
                                t_id = existing["target_id"] if existing else _pick_uniprot_id(tgt)
                                cur_t = conn.execute(
                                    """
                                    INSERT OR IGNORE INTO protein_targets
                                    (target_id, gene_symbol, target_name, target_organism, target_class)
                                    VALUES (?, ?, ?, 'Homo sapiens', 'Open Targets Validated Target')
                                    """,
                                    (t_id, symbol, tgt.get("approvedName") or symbol or t_id),
                                )
                                stats["targets_added"] += cur_t.rowcount
                                cur_ct = conn.execute(
                                    """
                                    INSERT OR IGNORE INTO compound_targets
                                    (inchikey, target_id, action_type, mechanism_of_action, potency_nm, evidence_tier, source_id)
                                    VALUES (?, ?, ?, ?, NULL, ?, 'SRC_OPENTARGETS_API')
                                    """,
                                    (c["inchikey"], t_id, action, moa_text, evidence_tier),
                                )
                                stats["mechanisms_added"] += cur_ct.rowcount
                                linked_target_ids.append((t_id, symbol or t_id))

                        for ind in ind_rows[:8]:
                            dis = ind.get("disease") or {}
                            d_id = dis.get("id")
                            d_name = dis.get("name")
                            if not (d_id and d_name):
                                continue
                            areas = [a.get("name") for a in (dis.get("therapeuticAreas") or []) if a.get("name")]
                            area = areas[0] if areas else "Clinical Indication"
                            ind_phase = _stage_to_phase(ind.get("maxClinicalStage"))
                            cur_d = conn.execute(
                                """
                                INSERT OR IGNORE INTO diseases (disease_id, disease_name, icd10_code, therapeutic_area)
                                VALUES (?, ?, NULL, ?)
                                """,
                                (d_id, d_name, area),
                            )
                            stats["indication_diseases_added"] += cur_d.rowcount
                            if linked_target_ids and ind_phase >= 2:
                                score = min(0.95, 0.55 + 0.1 * ind_phase)
                                for t_id, sym in linked_target_ids[:3]:
                                    conn.execute(
                                        """
                                        INSERT OR IGNORE INTO target_diseases
                                        (target_id, disease_id, association_score, clinical_phase, repurposing_rationale, source_id)
                                        VALUES (?, ?, ?, ?, ?, 'SRC_OPENTARGETS_API')
                                        """,
                                        (
                                            t_id,
                                            d_id,
                                            round(score, 4),
                                            ind_phase,
                                            f"Clinical indication ({ind.get('maxClinicalStage')}) for {c['preferred_name']} ({cid}) via {sym}.",
                                        ),
                                    )
        except requests.RequestException as exc:
            print(f"[WARN] Open Targets batch drug lookup failed on batch {i // batch_size}: {exc}")
        time.sleep(delay_sec)

    conn.close()
    return stats


def enrich_from_opentargets(
    db_path: Path,
    top_k: int = 8,
    min_score: float = 0.45,
    delay_sec: float = 0.12,
) -> dict:
    """Enrich human protein targets with top clinical and genetic target-disease associations."""
    conn = get_conn(db_path)
    session = http_session()
    _ensure_source(conn)

    stats = {"targets_checked": 0, "diseases_added": 0, "associations_added": 0}
    targets = conn.execute(
        """
        SELECT target_id, gene_symbol, target_name
        FROM protein_targets
        WHERE gene_symbol IS NOT NULL
          AND TRIM(gene_symbol) != ''
          AND target_organism = 'Homo sapiens'
        ORDER BY gene_symbol
        """
    ).fetchall()

    for t in targets:
        stats["targets_checked"] += 1
        symbol = t["gene_symbol"].strip()
        try:
            r1 = session.post(
                OT_GRAPHQL_URL,
                json={"query": SEARCH_TARGET_QUERY, "variables": {"q": symbol}},
                timeout=20,
            )
            r1.raise_for_status()
            hits = (r1.json().get("data") or {}).get("search", {}).get("hits") or []
            if not hits:
                continue
            ensembl_id = hits[0]["id"]

            r2 = session.post(
                OT_GRAPHQL_URL,
                json={"query": ASSOC_QUERY, "variables": {"ensemblId": ensembl_id, "size": top_k}},
                timeout=20,
            )
            r2.raise_for_status()
            rows = (
                (r2.json().get("data") or {})
                .get("target", {})
                .get("associatedDiseases", {})
                .get("rows")
                or []
            )

            with conn:
                for row in rows:
                    score = float(row.get("score") or 0.0)
                    if score < min_score:
                        continue
                    disease = row.get("disease") or {}
                    d_id = disease.get("id")
                    d_name = disease.get("name")
                    if not (d_id and d_name):
                        continue
                    areas = [a.get("name") for a in (disease.get("therapeuticAreas") or []) if a.get("name")]
                    area = areas[0] if areas else "Open Targets Mapped"

                    cur_d = conn.execute(
                        """
                        INSERT OR IGNORE INTO diseases (disease_id, disease_name, icd10_code, therapeutic_area)
                        VALUES (?, ?, NULL, ?)
                        """,
                        (d_id, d_name, area),
                    )
                    stats["diseases_added"] += cur_d.rowcount
                    if areas:
                        conn.execute(
                            """
                            UPDATE diseases
                            SET therapeutic_area = ?
                            WHERE disease_id = ? AND (therapeutic_area IS NULL OR therapeutic_area = 'Open Targets Mapped')
                            """,
                            (area, d_id),
                        )

                    cur_td = conn.execute(
                        """
                        INSERT OR IGNORE INTO target_diseases
                        (target_id, disease_id, association_score, clinical_phase, repurposing_rationale, source_id)
                        VALUES (?, ?, ?, 0, ?, 'SRC_OPENTARGETS_API')
                        """,
                        (
                            t["target_id"],
                            d_id,
                            round(score, 4),
                            f"Open Targets genetic and clinical evidence linking {symbol} ({ensembl_id}) to {d_name} (score={score:.3f}).",
                        ),
                    )
                    stats["associations_added"] += cur_td.rowcount
        except requests.RequestException as exc:
            print(f"[WARN] Open Targets target lookup failed for {symbol}: {exc}")
        time.sleep(delay_sec)

    conn.close()
    return stats


def main():
    parser = argparse.ArgumentParser(description="Enrich drug mechanisms and target-disease links from Open Targets GraphQL.")
    parser.add_argument("--db", default="data/ethnopharma.db")
    parser.add_argument("--drugs", action="store_true", help="Also pull drug mechanisms, targets, and indications by ChEMBL ID.")
    parser.add_argument("--top-k", type=int, default=8)
    parser.add_argument("--min-score", type=float, default=0.45)
    args = parser.parse_args()
    if args.drugs:
        print(f"[OK] Open Targets drug enrichment: {enrich_drugs_from_opentargets(Path(args.db))}")
    res = enrich_from_opentargets(Path(args.db), top_k=args.top_k, min_score=args.min_score)
    print(f"[OK] Open Targets target-disease enrichment complete: {res}")


if __name__ == "__main__":
    main()
