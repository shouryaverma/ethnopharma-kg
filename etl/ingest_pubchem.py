#!/usr/bin/env python3
"""
Live PubChem PUG-REST Verifier & Enricher.
Backfills canonical SMILES, molecular formula, molecular weight, PubChem CID,
and ChEMBL ID (from PubChem synonyms) by Standard InChIKey.
"""

import argparse
import re
import time
from pathlib import Path

import requests

from etl.common import get_conn, http_session

PUBCHEM_BASE = "https://pubchem.ncbi.nlm.nih.gov/rest/pug"
CHEMBL_RE = re.compile(r"^CHEMBL\d+$")


def fetch_pubchem_properties(session: requests.Session, inchikey: str) -> dict | None:
    url = (
        f"{PUBCHEM_BASE}/compound/inchikey/{inchikey}"
        "/property/InChIKey,CanonicalSMILES,ConnectivitySMILES,IsomericSMILES,MolecularFormula,MolecularWeight/JSON"
    )
    resp = session.get(url, timeout=15)
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    props = resp.json().get("PropertyTable", {}).get("Properties", [])
    return props[0] if props else None


def fetch_pubchem_chembl_id(session: requests.Session, cid: str | int) -> str | None:
    url = f"{PUBCHEM_BASE}/compound/cid/{cid}/synonyms/JSON"
    resp = session.get(url, timeout=15)
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    infos = resp.json().get("InformationList", {}).get("Information", [])
    if not infos:
        return None
    for syn in infos[0].get("Synonym") or []:
        if CHEMBL_RE.match(str(syn).strip()):
            return str(syn).strip()
    return None


def enrich_from_pubchem(db_path: Path, limit: int = 100, delay_sec: float = 0.25) -> dict:
    conn = get_conn(db_path)
    session = http_session()
    stats = {"checked": 0, "updated": 0, "chembl_linked": 0}

    sql = """
        SELECT inchikey, preferred_name, canonical_smiles, molecular_formula, molecular_weight, pubchem_cid, chembl_id
        FROM compounds
        WHERE pubchem_cid IS NULL
           OR chembl_id IS NULL
           OR molecular_formula IS NULL
           OR molecular_weight IS NULL
           OR canonical_smiles = 'UNKNOWN'
        ORDER BY CASE WHEN chembl_id IS NULL THEN 0 ELSE 1 END, preferred_name
    """
    if limit and limit > 0:
        sql += f" LIMIT {int(limit)}"
    rows = conn.execute(sql).fetchall()

    for r in rows:
        stats["checked"] += 1
        ik = r["inchikey"]
        try:
            props = fetch_pubchem_properties(session, ik)
            if not props:
                continue
            cid = str(props.get("CID") or r["pubchem_cid"] or "") or None
            smiles = (
                props.get("IsomericSMILES")
                or props.get("CanonicalSMILES")
                or props.get("ConnectivitySMILES")
                or r["canonical_smiles"]
            )
            formula = props.get("MolecularFormula") or r["molecular_formula"]
            mw = float(props["MolecularWeight"]) if props.get("MolecularWeight") else r["molecular_weight"]

            chembl_id = r["chembl_id"]
            if not chembl_id and cid:
                chembl_id = fetch_pubchem_chembl_id(session, cid)
                if chembl_id:
                    stats["chembl_linked"] += 1

            with conn:
                conn.execute(
                    """
                    UPDATE compounds
                    SET canonical_smiles = COALESCE(NULLIF(canonical_smiles, 'UNKNOWN'), ?),
                        molecular_formula = COALESCE(molecular_formula, ?),
                        molecular_weight = COALESCE(molecular_weight, ?),
                        pubchem_cid = COALESCE(pubchem_cid, ?),
                        chembl_id = COALESCE(chembl_id, ?)
                    WHERE inchikey = ?
                    """,
                    (smiles, formula, mw, cid, chembl_id, ik),
                )
            stats["updated"] += 1
        except requests.RequestException as exc:
            print(f"[WARN] PubChem lookup failed for {r['preferred_name']} ({ik}): {exc}")
        time.sleep(delay_sec)

    conn.close()
    return stats


def main():
    parser = argparse.ArgumentParser(description="Verify & enrich compounds via PubChem PUG-REST API.")
    parser.add_argument("--db", default="data/ethnopharma.db")
    parser.add_argument("--limit", type=int, default=100)
    args = parser.parse_args()
    res = enrich_from_pubchem(Path(args.db), limit=args.limit)
    print(f"[OK] PubChem enrichment complete: {res}")


if __name__ == "__main__":
    main()
