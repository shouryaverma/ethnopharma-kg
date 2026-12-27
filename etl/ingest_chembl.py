#!/usr/bin/env python3
"""
Live ChEMBL REST API Enricher.
Queries https://www.ebi.ac.uk/chembl/api/data/ by Standard InChIKey to populate:
  - ChEMBL ID & max_clinical_phase
  - Verified mechanisms of action & protein targets (resolved to UniProt accession,
    gene_symbol, real target_name, and target_organism so Open Targets enrichment chains cleanly).
"""

import argparse
import time
from pathlib import Path

import requests

from etl.common import get_conn, http_session

CHEMBL_BASE = "https://www.ebi.ac.uk/chembl/api/data"
HEADERS = {"Accept": "application/json", "User-Agent": "EthnoPharma-KG/2.0"}


def fetch_chembl_molecule(session: requests.Session, inchikey: str, timeout: int = 30) -> dict | None:
    url = f"{CHEMBL_BASE}/molecule.json"
    resp = session.get(
        url,
        params={"molecule_structures__standard_inchi_key": inchikey},
        headers=HEADERS,
        timeout=timeout,
    )
    resp.raise_for_status()
    mols = resp.json().get("molecules", [])
    return mols[0] if mols else None


def fetch_mechanisms(session: requests.Session, chembl_id: str, timeout: int = 30) -> list[dict]:
    url = f"{CHEMBL_BASE}/mechanism.json"
    resp = session.get(url, params={"molecule_chembl_id": chembl_id, "limit": 50}, headers=HEADERS, timeout=timeout)
    resp.raise_for_status()
    return resp.json().get("mechanisms", [])


def fetch_target_details(session: requests.Session, target_chembl_id: str, timeout: int = 30) -> dict | None:
    url = f"{CHEMBL_BASE}/target/{target_chembl_id}.json"
    resp = session.get(url, headers=HEADERS, timeout=timeout)
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    return resp.json()


def resolve_target_metadata(
    session: requests.Session,
    target_chembl_id: str,
    fallback_name: str,
    cache: dict[str, dict],
    timeout: int = 30,
) -> dict:
    if target_chembl_id in cache:
        return cache[target_chembl_id]

    meta = {
        "target_id": target_chembl_id,
        "gene_symbol": None,
        "target_name": fallback_name,
        "target_organism": "Homo sapiens",
        "target_class": "ChEMBL Target",
    }
    try:
        data = fetch_target_details(session, target_chembl_id, timeout=timeout)
        if data:
            meta["target_name"] = data.get("pref_name") or fallback_name
            meta["target_organism"] = data.get("organism") or "Homo sapiens"
            meta["target_class"] = data.get("target_type") or "ChEMBL Target"
            components = data.get("target_components") or []
            if len(components) == 1:
                acc = components[0].get("accession")
                if acc:
                    meta["target_id"] = acc
            for comp in components:
                for syn in comp.get("target_component_synonyms") or []:
                    if syn.get("syn_type") == "GENE_SYMBOL" and syn.get("component_synonym"):
                        meta["gene_symbol"] = syn["component_synonym"]
                        break
                if meta["gene_symbol"]:
                    break
    except requests.RequestException:
        pass

    cache[target_chembl_id] = meta
    return meta


def enrich_from_chembl(
    db_path: Path,
    delay_sec: float = 0.3,
    limit: int = 0,
    only_missing: bool = False,
    timeout: int = 30,
) -> dict:
    conn = get_conn(db_path)
    session = http_session()
    stats = {"checked": 0, "updated_molecules": 0, "added_mechanisms": 0, "errors": 0}
    target_cache: dict[str, dict] = {}

    sql = "SELECT inchikey, preferred_name, chembl_id FROM compounds"
    if only_missing:
        sql += " WHERE chembl_id IS NULL OR inchikey NOT IN (SELECT DISTINCT inchikey FROM compound_targets)"
    sql += " ORDER BY max_clinical_phase DESC, preferred_name"
    if limit and limit > 0:
        sql += f" LIMIT {int(limit)}"
    compounds = conn.execute(sql).fetchall()

    with conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO sources (source_id, title, source_type, url_or_doi, publication_year, license)
            VALUES ('SRC_CHEMBL_API', 'ChEMBL REST API Live Pull', 'open_database',
                    'https://www.ebi.ac.uk/chembl/api/data/', 2026, 'CC BY-SA 3.0')
            """
        )

    for row in compounds:
        stats["checked"] += 1
        ik = row["inchikey"]
        chembl_id = row["chembl_id"]
        try:
            mol = fetch_chembl_molecule(session, ik, timeout=timeout)
            if mol:
                chembl_id = mol.get("molecule_chembl_id") or chembl_id
                max_phase = int(float(mol.get("max_phase") or 0))
                with conn:
                    conn.execute(
                        "UPDATE compounds SET chembl_id = ?, max_clinical_phase = MAX(COALESCE(max_clinical_phase,0), ?) WHERE inchikey = ?",
                        (chembl_id, max_phase, ik),
                    )
                stats["updated_molecules"] += 1

            if chembl_id:
                mechs = fetch_mechanisms(session, chembl_id, timeout=timeout)
                with conn:
                    for m in mechs:
                        t_chembl = m.get("target_chembl_id")
                        if not t_chembl:
                            continue
                        t_meta = resolve_target_metadata(
                            session,
                            t_chembl,
                            m.get("mechanism_of_action") or t_chembl,
                            target_cache,
                            timeout=timeout,
                        )
                        action = (m.get("action_type") or "MODULATOR").upper()
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO protein_targets
                            (target_id, gene_symbol, target_name, target_organism, target_class)
                            VALUES (?, ?, ?, ?, ?)
                            """,
                            (
                                t_meta["target_id"],
                                t_meta["gene_symbol"],
                                t_meta["target_name"],
                                t_meta["target_organism"],
                                t_meta["target_class"],
                            ),
                        )
                        if t_meta["gene_symbol"]:
                            conn.execute(
                                """
                                UPDATE protein_targets
                                SET gene_symbol = COALESCE(gene_symbol, ?),
                                    target_name = CASE WHEN target_class = 'ChEMBL Target' THEN ? ELSE target_name END
                                WHERE target_id = ?
                                """,
                                (t_meta["gene_symbol"], t_meta["target_name"], t_meta["target_id"]),
                            )
                        cur = conn.execute(
                            """
                            INSERT OR IGNORE INTO compound_targets
                            (inchikey, target_id, action_type, mechanism_of_action, potency_nm, evidence_tier, source_id)
                            VALUES (?, ?, ?, ?, NULL, 'approved_mechanism', 'SRC_CHEMBL_API')
                            """,
                            (ik, t_meta["target_id"], action, m.get("mechanism_of_action")),
                        )
                        stats["added_mechanisms"] += cur.rowcount
        except requests.RequestException as exc:
            stats["errors"] += 1
            print(f"[WARN] ChEMBL lookup failed for {row['preferred_name']} ({ik}): {exc}")
        time.sleep(delay_sec)

    conn.close()
    return stats


def main():
    parser = argparse.ArgumentParser(description="Enrich compounds from live ChEMBL REST API.")
    parser.add_argument("--db", default="data/ethnopharma.db")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--only-missing", action="store_true")
    parser.add_argument("--timeout", type=int, default=30)
    args = parser.parse_args()
    res = enrich_from_chembl(Path(args.db), limit=args.limit, only_missing=args.only_missing, timeout=args.timeout)
    print(f"[OK] ChEMBL enrichment complete: {res}")


if __name__ == "__main__":
    main()
