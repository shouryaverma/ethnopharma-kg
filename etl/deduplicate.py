#!/usr/bin/env python3
"""
Smart Same-Culture Deduplication and Merge Engine for the EthnoPharma Knowledge Graph.

Design principles:
  1. Different medical cultures / traditions for the same species are ALWAYS preserved
     separately so Cross-Cultural Translation and Function Concordance captures each
     culture's distinct naming, preparation, and therapeutic explanation.
  2. Within the SAME (organism, medical tradition), duplicate or overlapping remedies
     covering similar plant parts, routes, or indications are smartly merged into one
     richer canonical formulation without losing safety warnings, Shodhana rules, or
     distinct traditional indications.
  3. Safety severity ALWAYS upgrades to the strictest risk tier (never downgrades);
     evidence tier ALWAYS upgrades to the strongest verified tier.
  4. Taxonomic synonym organisms, duplicate vernacular names, and redundant
     organism-compound rows are normalized and merged cleanly.
"""

import argparse
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

SAFETY_RANK = {
    "low": 1,
    "moderate": 2,
    "high": 3,
    "critical_toxic_raw": 4,
}

EVIDENCE_RANK = {
    "classical_text": 1,
    "ethnobotanical_survey": 2,
    "phytochemical_isolation": 3,
    "in_vitro": 4,
    "in_vivo_animal": 5,
    "human_clinical": 6,
    "approved_mechanism": 7,
}

# Known botanical synonym -> canonical lowercase binomial
SPECIES_SYNONYMS = {
    "enantia chlorantha": "annickia chlorantha",
    "hebe stricta": "veronica stricta",
    "macropiper excelsum": "piper excelsum",
    "sutherlandia frutescens": "lessertia frutescens",
    "tabebuia impetiginosa": "handroanthus impetiginosus",
    "matricaria recutita": "matricaria chamomilla",
    "eclipta alba": "eclipta prostrata",
    "cassia angustifolia": "senna alexandrina",
    "cassia senna": "senna alexandrina",
    "ocimum sanctum": "ocimum tenuiflorum",
    "adhatoda vasica": "justicia adhatoda",
    "tinospora malabarica": "tinospora cordifolia",
    "eucalyptus citriodora": "corymbia citriodora",
    "poria cocos": "wolfiporia extensa",
    "wolfiporia cocos": "wolfiporia extensa",
    "saussurea lappa": "dolomiaea costus",
    "saussurea costus": "dolomiaea costus",
    "aucklandia lappa": "dolomiaea costus",
    "vetiveria zizanioides": "chrysopogon zizanioides",
    "phyllanthus niruri": "phyllanthus amarus",
    "pueraria lobata": "pueraria montana",
    "eugenia caryophyllata": "syzygium aromaticum",
    "psoralea corylifolia": "cullen corylifolium",
    "ferula asafoetida": "ferula assa-foetida",
    "acanthopanax senticosus": "eleutherococcus senticosus",
    "astragalus propinquus": "astragalus membranaceus",
    "astragalus mongholicus": "astragalus membranaceus",
    "bergenia ligulata": "bergenia ciliata",
    "cordyceps sinensis": "ophiocordyceps sinensis",
    "swertia chirata": "swertia chirayita",
    "valeriana wallichii": "valeriana jatamansi",
    "convolvulus pluricaulis": "convolvulus prostratus",
    "polygonum multiflorum": "reynoutria multiflora",
    "fallopia multiflora": "reynoutria multiflora",
    "polygonum cuspidatum": "reynoutria japonica",
    "isatis indigotica": "isatis tinctoria",
    "epimedium brevicornum": "epimedium brevicornu",
    "dioscorea opposita": "dioscorea polystachya",
    "dioscorea oppositifolia": "dioscorea polystachya",
    "dolichos lablab": "lablab purpureus",
    "hedyotis diffusa": "oldenlandia diffusa",
    "scleromitrion diffusum": "oldenlandia diffusa",
    "ostrea gigas": "magallana gigas",
    "crassostrea gigas": "magallana gigas",
    "agkistrodon halys": "gloydius halys",
    "caesalpinia sappan": "biancaea sappan",
    "daemonorops draco": "calamus draco",
    "quisqualis indica": "combretum indicum",
    "cimicifuga heracleifolia": "actaea heracleifolia",
    "sterculia lychnophora": "scaphium affine",
    "amomum villosum": "wurfbainia villosa",
    "alisma orientale": "alisma plantago-aquatica",
    "morinda officinalis": "gynochthodes officinalis",
    "mentha haplocalyx": "mentha canadensis",
    "ziziphus spinosa": "ziziphus jujuba",
    "apis cerana": "apis mellifera",
    "mel": "apis mellifera",
    "borneolum": "dryobalanops aromatica",
    "borneolum syntheticum": "dryobalanops aromatica",
}

TEXT_STOP_WORDS = {
    "the", "and", "for", "with", "from", "that", "this", "used", "use", "into",
    "water", "warm", "fresh", "dried", "extract", "infusion", "decoction", "powder",
    "traditional", "classical", "medicine", "herbal", "formula", "remedy", "tonic",
    "support", "relief", "treatment", "oral", "topical", "external", "internal",
}


def canonical_species_key(scientific_name: str) -> str:
    """Normalize a botanical/zoological name to its canonical lowercase binomial key."""
    s = re.sub(r"\([^)]*\)", " ", str(scientific_name or ""))
    s = re.sub(r"\b(syn\.?|var\.?|subsp\.?|ssp\.?)\b.*$", "", s, flags=re.IGNORECASE)
    parts = [p for p in re.findall(r"[A-Za-z\-]+", s) if p]
    if len(parts) >= 2:
        key = f"{parts[0].lower()} {parts[1].lower()}"
    else:
        key = " ".join(p.lower() for p in parts)
    return SPECIES_SYNONYMS.get(key, key)


def _tokens(text: str | None) -> set[str]:
    if not text:
        return set()
    raw = re.findall(r"[a-zA-Z0-9\u0900-\u097F\u4e00-\u9fff]{3,}", str(text).lower())
    return {t for t in raw if t not in TEXT_STOP_WORDS}


CORE_PLANT_PARTS = {
    "leaf", "root", "rhizome", "bark", "seed", "fruit", "flower", "floret",
    "berry", "stem", "resin", "oleoresin", "latex", "oil", "gum", "sap",
    "tuber", "bulb", "herb", "aerial", "pod", "peel", "pericarp", "wood",
    "heartwood", "sclerotium", "calyx", "honey", "nectar", "nut", "kernel",
    "fat", "mineral", "gall", "thorn", "twig", "branch", "vine",
}


def _part_tokens(text: str | None) -> set[str]:
    if not text:
        return set()
    # Keep part-of-plant terms (root, leaf, bark, seed, fruit, flower, resin, oil, stem, tuber, aerial, rhizome)
    raw = re.findall(r"[a-z]{3,}", str(text).lower())
    drop = {
        "and", "the", "dried", "fresh", "raw", "whole", "inner", "outer", "young",
        "mature", "only", "used", "tender", "green", "ripe", "peeled", "sliced",
        "crushed", "powdered", "processed", "cultivated", "aromatic", "bitter",
        "sweet", "small", "large", "clean", "warmed", "cooked", "roasted",
        "standard", "standardized", "extract", "tips", "tip", "shoots", "shoot",
    }
    norm = set()
    for w in raw:
        if w in drop:
            continue
        if w.endswith("ies") and len(w) > 4:
            w = w[:-3] + "y"
        elif w.endswith("ves") and len(w) > 4:
            w = w[:-3] + "f"
        elif w.endswith("s") and len(w) > 3:
            w = w[:-1]
        if w == "leaflet":
            w = "leaf"
        elif w in ("capitula", "blossom", "petal"):
            w = "flower"
        norm.add(w)
    return norm


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a | b)
    return inter / union if union else 0.0


def _overlap(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def _merge_prose(primary: str | None, secondary: str | None, sep: str = "; ") -> str | None:
    p = (primary or "").replace("\u2014", "; ").strip()
    s = (secondary or "").replace("\u2014", "; ").strip()
    if not p:
        return s or None
    if not s:
        return p
    p_low = p.lower()
    s_low = s.lower()
    if s_low in p_low:
        return p
    if p_low in s_low:
        return s
    # Split secondary clauses so only genuinely new facts are appended
    clauses = [c.strip() for c in re.split(r"[;|]+", s) if c.strip()]
    new_clauses = []
    for cl in clauses:
        cl_toks = _tokens(cl)
        p_toks = _tokens(p)
        if cl.lower() in p_low:
            continue
        if cl_toks and p_toks and (len(cl_toks & p_toks) / len(cl_toks)) >= 0.78:
            continue
        new_clauses.append(cl)
    if not new_clauses:
        return p
    p_clean = p.rstrip(".; ")
    joined = "; ".join(new_clauses)
    return f"{p_clean}{sep}{joined}"


def _route_tokens(text: str | None) -> set[str]:
    if not text:
        return set()
    return set(re.findall(r"[a-z]{3,}", str(text).lower()))


def are_same_culture_formulations_similar(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """
    Determine whether two formulations for the SAME organism and SAME medical culture
    cover the same or closely overlapping remedy and should be smartly merged.
    """
    if a.get("organism_id") != b.get("organism_id"):
        return False
    if str(a.get("tradition", "")).strip().lower() != str(b.get("tradition", "")).strip().lower():
        return False

    name_a = re.sub(r"\s+", " ", str(a.get("name", "")).strip().lower())
    name_b = re.sub(r"\s+", " ", str(b.get("name", "")).strip().lower())
    if name_a == name_b:
        return True

    rt_a = _route_tokens(a.get("route"))
    rt_b = _route_tokens(b.get("route"))
    same_route = bool(rt_a and rt_b and (rt_a & rt_b))
    parts_a = _part_tokens(a.get("part_used"))
    parts_b = _part_tokens(b.get("part_used"))
    core_overlap = bool((parts_a & CORE_PLANT_PARTS) & (parts_b & CORE_PLANT_PARTS))
    part_sim = max(_jaccard(parts_a, parts_b), _overlap(parts_a, parts_b) * 0.75)
    name_sim = _jaccard(_tokens(a.get("name")), _tokens(b.get("name")))
    ind_a = _tokens(f"{a.get('traditional_indication', '')} {a.get('modern_symptom_mapping', '')}")
    ind_b = _tokens(f"{b.get('traditional_indication', '')} {b.get('modern_symptom_mapping', '')}")
    ind_sim = _jaccard(ind_a, ind_b)

    if same_route and (core_overlap or part_sim >= 0.35 or ind_sim >= 0.20 or name_sim >= 0.45):
        return True
    if (core_overlap or part_sim >= 0.50) and ind_sim >= 0.14:
        return True
    if name_sim >= 0.65:
        return True
    return False


def merge_two_formulations(primary: dict[str, Any], secondary: dict[str, Any]) -> dict[str, Any]:
    """Merge secondary same-culture formulation into primary without losing provenance, indications, or safety rules."""
    merged = dict(primary)

    # Upgrade safety severity to strictest tier
    sev_a = primary.get("safety_severity") or "low"
    sev_b = secondary.get("safety_severity") or "low"
    merged["safety_severity"] = sev_a if SAFETY_RANK.get(sev_a, 0) >= SAFETY_RANK.get(sev_b, 0) else sev_b

    # Upgrade evidence tier to highest verified tier
    ev_a = primary.get("evidence_tier") or "classical_text"
    ev_b = secondary.get("evidence_tier") or "classical_text"
    merged["evidence_tier"] = ev_a if EVIDENCE_RANK.get(ev_a, 0) >= EVIDENCE_RANK.get(ev_b, 0) else ev_b

    # Merge descriptive clinical fields cleanly without repeating identical text
    for field in (
        "part_used",
        "route",
        "preparation_method",
        "processing_required",
        "vehicle_anupana",
        "administration_timing",
        "traditional_dosage_reference",
        "traditional_indication",
        "modern_symptom_mapping",
        "toxicity_and_contraindications",
    ):
        sep = " / " if field == "route" else "; "
        merged[field] = _merge_prose(primary.get(field), secondary.get(field), sep=sep)

    # Preserve stronger name (keep longer descriptive title)
    if len(str(secondary.get("name") or "")) > len(str(primary.get("name") or "")) + 15:
        if str(primary.get("name", "")).lower() in str(secondary.get("name", "")).lower():
            merged["name"] = secondary["name"]

    return merged


def deduplicate_seed(seed: dict[str, Any]) -> tuple[dict[str, Any], dict[str, int]]:
    """Run smart same-culture deduplication on a seed dictionary in memory."""
    stats = {
        "sources_deduped": 0,
        "compounds_deduped": 0,
        "organisms_merged": 0,
        "formulations_merged": 0,
        "vernaculars_deduped": 0,
        "organism_compounds_deduped": 0,
    }

    # 0. Deduplicate sources by source_id and compounds by Standard InChIKey
    src_map: dict[str, dict[str, Any]] = {}
    for s in seed.get("sources", []):
        sid = s["source_id"]
        if sid in src_map:
            stats["sources_deduped"] += 1
            cur = src_map[sid]
            for k, v in s.items():
                if not cur.get(k) and v:
                    cur[k] = v
        else:
            src_map[sid] = dict(s)
    seed["sources"] = list(src_map.values())

    comp_map: dict[str, dict[str, Any]] = {}
    for c in seed.get("compounds", []):
        ik = c["inchikey"]
        if ik in comp_map:
            stats["compounds_deduped"] += 1
            cur = comp_map[ik]
            for k in ("chembl_id", "pubchem_cid", "coconut_id", "imppat_id", "chemical_class", "molecular_formula", "molecular_weight"):
                if not cur.get(k) and c.get(k):
                    cur[k] = c[k]
            cur["max_clinical_phase"] = max(int(cur.get("max_clinical_phase") or 0), int(c.get("max_clinical_phase") or 0))
            cur["bioavailability_notes"] = _merge_prose(cur.get("bioavailability_notes"), c.get("bioavailability_notes"))
            cur["cyp_interactions"] = _merge_prose(cur.get("cyp_interactions"), c.get("cyp_interactions"))
        else:
            comp_map[ik] = dict(c)
    seed["compounds"] = list(comp_map.values())

    # 1. Deduplicate organisms by canonical binomial key
    key_to_canon_id: dict[str, str] = {}
    id_remap: dict[str, str] = {}
    canon_orgs: dict[str, dict[str, Any]] = {}

    for o in seed.get("organisms", []):
        oid = o["organism_id"]
        ckey = canonical_species_key(o["scientific_name"])
        if ckey in key_to_canon_id:
            target_id = key_to_canon_id[ckey]
            id_remap[oid] = target_id
            stats["organisms_merged"] += 1
            existing = canon_orgs[target_id]
            # Merge native_regions & richer description
            regions = list(dict.fromkeys((existing.get("native_regions") or []) + (o.get("native_regions") or [])))
            existing["native_regions"] = regions
            existing["description"] = _merge_prose(existing.get("description"), o.get("description"))
            if not existing.get("family") and o.get("family"):
                existing["family"] = o["family"]
        else:
            key_to_canon_id[ckey] = oid
            id_remap[oid] = oid
            canon_orgs[oid] = dict(o)

    seed["organisms"] = list(canon_orgs.values())

    # Remap organism_ids across dependent tables
    for tbl in ("vernacular_names", "ayurveda_dravyaguna", "organism_compounds", "formulations"):
        for row in seed.get(tbl, []):
            if row.get("organism_id") in id_remap:
                row["organism_id"] = id_remap[row["organism_id"]]

    # 2. Deduplicate vernacular_names on (organism_id, lower(tradition), lower(vernacular_name))
    vn_map: dict[tuple[str, str, str], dict[str, Any]] = {}
    for v in seed.get("vernacular_names", []):
        key = (v["organism_id"], v["tradition"].strip().lower(), v["vernacular_name"].strip().lower())
        if key in vn_map:
            stats["vernaculars_deduped"] += 1
            cur = vn_map[key]
            if not cur.get("transliteration") and v.get("transliteration"):
                cur["transliteration"] = v["transliteration"]
        else:
            vn_map[key] = dict(v)
    seed["vernacular_names"] = list(vn_map.values())

    # 3. Deduplicate organism_compounds on (organism_id, inchikey, lower(part_used))
    oc_map: dict[tuple[str, str, str], dict[str, Any]] = {}
    for oc in seed.get("organism_compounds", []):
        key = (oc["organism_id"], oc["inchikey"], str(oc.get("part_used") or "").strip().lower())
        if key in oc_map:
            stats["organism_compounds_deduped"] += 1
            cur = oc_map[key]
            cur["is_primary_active"] = max(int(cur.get("is_primary_active", 0)), int(oc.get("is_primary_active", 0)))
            cur["concentration_notes"] = _merge_prose(cur.get("concentration_notes"), oc.get("concentration_notes"))
            if EVIDENCE_RANK.get(oc.get("evidence_tier", ""), 0) > EVIDENCE_RANK.get(cur.get("evidence_tier", ""), 0):
                cur["evidence_tier"] = oc["evidence_tier"]
        else:
            oc_map[key] = dict(oc)
    seed["organism_compounds"] = list(oc_map.values())

    # 4. Smart same-culture formulation merge (NEVER merges across different traditions!)
    kept_formulations: list[dict[str, Any]] = []
    for form in seed.get("formulations", []):
        merged_into_existing = False
        for i, existing in enumerate(kept_formulations):
            if are_same_culture_formulations_similar(existing, form):
                kept_formulations[i] = merge_two_formulations(existing, form)
                stats["formulations_merged"] += 1
                merged_into_existing = True
                break
        if not merged_into_existing:
            kept_formulations.append(dict(form))
    seed["formulations"] = kept_formulations

    return seed, stats


def deduplicate_database(db_path: str | Path) -> dict[str, int]:
    """Run smart same-culture deduplication directly on a SQLite EthnoPharma Knowledge Graph."""
    stats = {
        "organisms_merged": 0,
        "formulations_merged": 0,
        "vernaculars_deduped": 0,
        "organism_compounds_deduped": 0,
    }
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")

    with conn:
        # 1. Organism synonym deduplication
        orgs = [dict(r) for r in conn.execute("SELECT * FROM organisms ORDER BY organism_id").fetchall()]
        canon_by_key: dict[str, dict[str, Any]] = {}
        for o in orgs:
            ckey = canonical_species_key(o["scientific_name"])
            if ckey not in canon_by_key:
                canon_by_key[ckey] = o
                continue
            target = canon_by_key[ckey]
            src_id = o["organism_id"]
            dst_id = target["organism_id"]
            if src_id == dst_id:
                continue

            # Re-point child tables safely
            conn.execute("UPDATE OR IGNORE vernacular_names SET organism_id = ? WHERE organism_id = ?", (dst_id, src_id))
            conn.execute("DELETE FROM vernacular_names WHERE organism_id = ?", (src_id,))
            conn.execute("UPDATE OR IGNORE ayurveda_dravyaguna SET organism_id = ? WHERE organism_id = ?", (dst_id, src_id))
            conn.execute("DELETE FROM ayurveda_dravyaguna WHERE organism_id = ?", (src_id,))
            conn.execute("UPDATE OR IGNORE organism_compounds SET organism_id = ? WHERE organism_id = ?", (dst_id, src_id))
            conn.execute("DELETE FROM organism_compounds WHERE organism_id = ?", (src_id,))
            conn.execute("UPDATE formulations SET organism_id = ? WHERE organism_id = ?", (dst_id, src_id))

            merged_desc = _merge_prose(target.get("description"), o.get("description"))
            conn.execute("UPDATE organisms SET description = ? WHERE organism_id = ?", (merged_desc, dst_id))
            conn.execute("DELETE FROM organisms WHERE organism_id = ?", (src_id,))
            stats["organisms_merged"] += 1

        # 2. Smart same-culture formulation deduplication & merge
        groups = conn.execute(
            """
            SELECT organism_id, LOWER(tradition) AS trad_low, COUNT(*) AS cnt
            FROM formulations
            GROUP BY organism_id, LOWER(tradition)
            HAVING cnt > 1
            """
        ).fetchall()

        for g in groups:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM formulations WHERE organism_id = ? AND LOWER(tradition) = ? ORDER BY formulation_id",
                    (g["organism_id"], g["trad_low"]),
                ).fetchall()
            ]
            kept: list[dict[str, Any]] = []
            to_delete: list[str] = []
            modified_ids: set[str] = set()

            for row in rows:
                matched = False
                for i, existing in enumerate(kept):
                    if are_same_culture_formulations_similar(existing, row):
                        kept[i] = merge_two_formulations(existing, row)
                        modified_ids.add(kept[i]["formulation_id"])
                        to_delete.append(row["formulation_id"])
                        stats["formulations_merged"] += 1
                        matched = True
                        break
                if not matched:
                    kept.append(row)

            for fid in to_delete:
                conn.execute("DELETE FROM formulations WHERE formulation_id = ?", (fid,))
            for f in kept:
                if f["formulation_id"] in modified_ids:
                    conn.execute(
                        """
                        UPDATE formulations
                        SET name = ?, part_used = ?, route = ?, preparation_method = ?, processing_required = ?,
                            vehicle_anupana = ?, administration_timing = ?, traditional_dosage_reference = ?,
                            traditional_indication = ?, modern_symptom_mapping = ?, safety_severity = ?,
                            toxicity_and_contraindications = ?, evidence_tier = ?
                        WHERE formulation_id = ?
                        """,
                        (
                            f["name"], f["part_used"], f["route"], f["preparation_method"], f["processing_required"],
                            f["vehicle_anupana"], f["administration_timing"], f["traditional_dosage_reference"],
                            f["traditional_indication"], f["modern_symptom_mapping"], f["safety_severity"],
                            f["toxicity_and_contraindications"], f["evidence_tier"], f["formulation_id"],
                        ),
                    )

        # 3. Vernacular duplicates (case-insensitive within same organism and tradition)
        vn_dups = conn.execute(
            """
            SELECT MIN(id) AS keep_id, organism_id, LOWER(tradition) AS t_low, LOWER(TRIM(vernacular_name)) AS v_low, COUNT(*) AS cnt
            FROM vernacular_names
            GROUP BY organism_id, LOWER(tradition), LOWER(TRIM(vernacular_name))
            HAVING cnt > 1
            """
        ).fetchall()
        for vd in vn_dups:
            cur = conn.execute(
                """
                DELETE FROM vernacular_names
                WHERE organism_id = ? AND LOWER(tradition) = ? AND LOWER(TRIM(vernacular_name)) = ? AND id != ?
                """,
                (vd["organism_id"], vd["t_low"], vd["v_low"], vd["keep_id"]),
            )
            stats["vernaculars_deduped"] += cur.rowcount

        # 4. Organism-compound duplicates (same organism + inchikey + case-insensitive part_used)
        oc_dups = conn.execute(
            """
            SELECT organism_id, inchikey, LOWER(TRIM(part_used)) AS p_low, COUNT(*) AS cnt
            FROM organism_compounds
            GROUP BY organism_id, inchikey, LOWER(TRIM(part_used))
            HAVING cnt > 1
            """
        ).fetchall()
        for od in oc_dups:
            oc_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT * FROM organism_compounds
                    WHERE organism_id = ? AND inchikey = ? AND LOWER(TRIM(part_used)) = ?
                    ORDER BY is_primary_active DESC, id ASC
                    """,
                    (od["organism_id"], od["inchikey"], od["p_low"]),
                ).fetchall()
            ]
            keeper = oc_rows[0]
            best_primary = max(int(r.get("is_primary_active") or 0) for r in oc_rows)
            best_ev = max(oc_rows, key=lambda r: EVIDENCE_RANK.get(r.get("evidence_tier") or "", 0))["evidence_tier"]
            merged_notes = keeper.get("concentration_notes")
            for extra in oc_rows[1:]:
                merged_notes = _merge_prose(merged_notes, extra.get("concentration_notes"))
                conn.execute("DELETE FROM organism_compounds WHERE id = ?", (extra["id"],))
                stats["organism_compounds_deduped"] += 1
            conn.execute(
                """
                UPDATE organism_compounds
                SET is_primary_active = ?, evidence_tier = ?, concentration_notes = ?
                WHERE id = ?
                """,
                (best_primary, best_ev, merged_notes, keeper["id"]),
            )

    conn.execute("ANALYZE")
    conn.commit()
    conn.close()
    return stats


def main():
    parser = argparse.ArgumentParser(description="Run smart same-culture deduplication on EthnoPharma Knowledge Graph.")
    parser.add_argument("--db", default="data/ethnopharma.db")
    parser.add_argument("--seed", default="", help="Optional path to seed_ethnopharma.json to also deduplicate in place.")
    args = parser.parse_args()

    if args.seed:
        seed_path = Path(args.seed)
        seed = json.loads(seed_path.read_text(encoding="utf-8"))
        deduped, s_stats = deduplicate_seed(seed)
        seed_path.write_text(json.dumps(deduped, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"[OK] Deduplicated seed {seed_path}: {s_stats}")

    db_stats = deduplicate_database(args.db)
    print(f"[OK] Deduplicated SQLite database {args.db}: {db_stats}")


if __name__ == "__main__":
    main()
