"""Shared ETL utilities: InChIKey canonicalization, organism resolution, HTTP retry session, SQLite helpers."""

import re
import sqlite3
from pathlib import Path
from typing import Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

try:
    from rdkit import Chem
    from rdkit.Chem.inchi import MolToInchiKey
    HAS_RDKIT = True
except ImportError:
    HAS_RDKIT = False

INCHIKEY_RE = re.compile(r"^[A-Z]{14}-[A-Z]{10}-[A-Z]$")
SUBSCRIPT_TRANS = str.maketrans("₀₁₂₃₄₅₆₇₈₉⁺⁻", "0123456789+-")


def is_valid_inchikey(key: Optional[str]) -> bool:
    if not key:
        return False
    return bool(INCHIKEY_RE.match(key.strip().upper()))


def normalize_formula(formula: Optional[str]) -> Optional[str]:
    if not formula:
        return None
    cleaned = formula.strip().translate(SUBSCRIPT_TRANS)
    return cleaned or None


def normalize_kingdom(raw: Optional[str]) -> str:
    val = (raw or "").strip().lower()
    if any(k in val for k in ("fungi", "fungus", "basidiomycota", "ascomycota")):
        return "fungus"
    if any(k in val for k in ("animal", "metazoa", "insecta", "chordata", "mollusca")):
        return "animal"
    if any(k in val for k in ("mineral", "resin_mineral", "inorganic", "asphaltum")):
        return "mineral"
    return "plant"


def smiles_to_inchikey(smiles: str) -> Optional[str]:
    """Compute Standard InChIKey from SMILES if RDKit is installed."""
    if not HAS_RDKIT or not smiles:
        return None
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        return None
    return MolToInchiKey(mol)


def make_organism_id(scientific_name: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "_", scientific_name.strip().upper()).strip("_")
    return f"ORG_{slug[:60]}"


def resolve_or_create_organism(
    conn: sqlite3.Connection,
    scientific_name: str,
    kingdom: str = "plant",
    family: Optional[str] = None,
) -> str:
    """
    Look up an existing organism by exact or binomial scientific_name so ETL runs
    never silently drop organism_compounds edges due to organism_id mismatch.
    """
    clean_name = scientific_name.strip()
    row = conn.execute(
        "SELECT organism_id FROM organisms WHERE LOWER(scientific_name) = LOWER(?) LIMIT 1",
        (clean_name,),
    ).fetchone()
    if row:
        return row["organism_id"]

    # Match binomial prefix if seed stores e.g. 'Annickia chlorantha (syn. Enantia chlorantha)'
    parts = clean_name.split()
    if len(parts) >= 2:
        binomial = f"{parts[0]} {parts[1]}"
        row = conn.execute(
            """
            SELECT organism_id FROM organisms
            WHERE LOWER(scientific_name) = LOWER(?)
               OR LOWER(scientific_name) LIKE LOWER(?)
               OR LOWER(scientific_name) LIKE LOWER(?)
            LIMIT 1
            """,
            (binomial, f"{binomial} (%", f"%(syn. {binomial})%"),
        ).fetchone()
        if row:
            return row["organism_id"]

    org_id = make_organism_id(clean_name)
    norm_kingdom = normalize_kingdom(kingdom)
    conn.execute(
        """
        INSERT OR IGNORE INTO organisms (organism_id, scientific_name, kingdom, family)
        VALUES (?, ?, ?, ?)
        """,
        (org_id, clean_name, norm_kingdom, family),
    )
    row = conn.execute(
        "SELECT organism_id FROM organisms WHERE organism_id = ? OR LOWER(scientific_name) = LOWER(?) LIMIT 1",
        (org_id, clean_name),
    ).fetchone()
    return row["organism_id"] if row else org_id


def http_session(user_agent: str = "EthnoPharma-KG/2.0 (Open Science Research)") -> requests.Session:
    session = requests.Session()
    retry = Retry(
        total=3,
        backoff_factor=0.6,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET", "POST"),
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({"User-Agent": user_agent})
    return session


def get_conn(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn
