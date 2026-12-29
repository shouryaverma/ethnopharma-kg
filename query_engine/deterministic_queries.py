"""
Pre-validated, 100% deterministic parameterized SQL queries for EthnoPharma-KG.
Zero hallucination: every response comes directly from typed relational records with provenance.
"""

import json
import sqlite3
from pathlib import Path
from typing import Any


class EthnoPharmaStore:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def get_summary_stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            counts: dict[str, Any] = {}
            for tbl in [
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
                "sources",
            ]:
                exists = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)
                ).fetchone()
                counts[tbl] = conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0] if exists else 0

            counts["cross_tradition_compounds"] = conn.execute(
                "SELECT COUNT(*) FROM v_cross_tradition_compounds"
            ).fetchone()[0]
            has_cc = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='view' AND name='v_cross_cultural_organisms'"
            ).fetchone()
            counts["cross_cultural_organisms"] = (
                conn.execute("SELECT COUNT(*) FROM v_cross_cultural_organisms").fetchone()[0]
                if has_cc
                else 0
            )

            tradition_rows = conn.execute(
                "SELECT tradition, COUNT(*) AS cnt FROM formulations GROUP BY tradition ORDER BY cnt DESC, tradition"
            ).fetchall()
            counts["traditions"] = [r["tradition"] for r in tradition_rows]
            counts["tradition_counts"] = {r["tradition"]: r["cnt"] for r in tradition_rows}

            counts["kingdom_counts"] = {
                r["kingdom"]: r["cnt"]
                for r in conn.execute("SELECT kingdom, COUNT(*) AS cnt FROM organisms GROUP BY kingdom").fetchall()
            }
            counts["safety_counts"] = {
                r["safety_severity"]: r["cnt"]
                for r in conn.execute(
                    "SELECT safety_severity, COUNT(*) AS cnt FROM formulations GROUP BY safety_severity"
                ).fetchall()
            }
            return counts

    def search_remedies(
        self,
        query: str = "",
        tradition: str | None = None,
        safety: str | None = None,
        shodhana_only: bool = False,
        kingdom: str | None = None,
        limit: int = 250,
    ) -> list[dict]:
        """Search across scientific names, vernacular names, Dravyaguna properties, ailments, formulations, and active compounds."""
        q_clean = query.strip()
        sql = """
            SELECT
                f.formulation_id,
                f.name AS formulation_name,
                f.tradition,
                o.organism_id,
                o.scientific_name,
                o.kingdom,
                o.family,
                o.conservation_status,
                f.part_used,
                f.preparation_method,
                f.processing_required,
                f.vehicle_anupana,
                f.route,
                f.administration_timing,
                f.traditional_dosage_reference,
                f.traditional_indication,
                f.modern_symptom_mapping,
                f.safety_severity,
                f.toxicity_and_contraindications,
                f.evidence_tier,
                s.title AS source_title,
                s.url_or_doi AS source_ref,
                dg.sanskrit_name,
                dg.rasa,
                dg.guna,
                dg.virya,
                dg.vipaka,
                dg.dosha_karma,
                dg.therapeutic_class AS ayurveda_class,
                COALESCE(dg.shodhana_required, 0) AS shodhana_required,
                dg.api_reference,
                (
                    SELECT GROUP_CONCAT(DISTINCT vn.vernacular_name || ' (' || vn.language || ')')
                    FROM vernacular_names vn
                    WHERE vn.organism_id = o.organism_id
                ) AS vernacular_names,
                (
                    SELECT GROUP_CONCAT(val, '; ')
                    FROM (
                        SELECT DISTINCT c2.preferred_name || ' [' || c2.inchikey || ']' AS val
                        FROM organism_compounds oc2
                        JOIN compounds c2 ON c2.inchikey = oc2.inchikey
                        WHERE oc2.organism_id = o.organism_id AND oc2.is_primary_active = 1
                    )
                ) AS active_compounds,
                (
                    SELECT COUNT(DISTINCT oc3.inchikey)
                    FROM organism_compounds oc3
                    WHERE oc3.organism_id = o.organism_id
                ) AS total_compound_count,
                (
                    SELECT COUNT(DISTINCT f2.tradition)
                    FROM formulations f2
                    WHERE f2.organism_id = o.organism_id
                ) AS organism_tradition_count,
                (
                    SELECT GROUP_CONCAT(DISTINCT f3.tradition)
                    FROM formulations f3
                    WHERE f3.organism_id = o.organism_id
                ) AS all_organism_traditions
            FROM formulations f
            JOIN organisms o ON o.organism_id = f.organism_id
            JOIN sources s ON s.source_id = f.source_id
            LEFT JOIN ayurveda_dravyaguna dg ON dg.organism_id = o.organism_id
            WHERE 1 = 1
        """
        params: list[Any] = []
        if q_clean:
            q = f"%{q_clean}%"
            sql += """
              AND (
                  o.scientific_name LIKE ?
                  OR f.name LIKE ?
                  OR f.traditional_indication LIKE ?
                  OR f.modern_symptom_mapping LIKE ?
                  OR f.preparation_method LIKE ?
                  OR f.processing_required LIKE ?
                  OR f.vehicle_anupana LIKE ?
                  OR dg.sanskrit_name LIKE ?
                  OR dg.therapeutic_class LIKE ?
                  OR dg.dosha_karma LIKE ?
                  OR dg.rasa LIKE ?
                  OR EXISTS (
                      SELECT 1 FROM vernacular_names vn
                      WHERE vn.organism_id = o.organism_id
                        AND (vn.vernacular_name LIKE ? OR vn.transliteration LIKE ?)
                  )
                  OR EXISTS (
                      SELECT 1 FROM organism_compounds oc
                      JOIN compounds c ON c.inchikey = oc.inchikey
                      WHERE oc.organism_id = o.organism_id
                        AND (c.preferred_name LIKE ? OR c.inchikey LIKE ?)
                  )
              )
            """
            params.extend([q] * 15)
        if tradition and tradition.lower() != "all":
            sql += " AND LOWER(f.tradition) = LOWER(?)"
            params.append(tradition.strip())
        if safety and safety.lower() != "all":
            sql += " AND LOWER(f.safety_severity) = LOWER(?)"
            params.append(safety.strip())
        if kingdom and kingdom.lower() != "all":
            sql += " AND LOWER(o.kingdom) = LOWER(?)"
            params.append(kingdom.strip())
        if shodhana_only:
            sql += " AND (COALESCE(dg.shodhana_required, 0) = 1 OR f.safety_severity = 'critical_toxic_raw' OR LOWER(COALESCE(f.processing_required, '')) LIKE '%shodhana%')"
        sql += " ORDER BY CASE WHEN f.tradition = 'Ayurveda' THEN 0 ELSE 1 END, f.tradition, o.scientific_name LIMIT ?"
        params.append(int(limit))

        with self._connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def list_ayurveda_materia_medica(
        self,
        query: str = "",
        therapeutic_class: str | None = None,
        virya: str | None = None,
        dosha: str | None = None,
        shodhana_only: bool = False,
        limit: int = 200,
    ) -> list[dict]:
        """Dedicated Ayurvedic Dravyaguna Materia Medica browser (Rasa, Guna, Virya, Vipaka, Dosha Karma, Shodhana)."""
        q_clean = query.strip()
        sql = """
            SELECT
                o.organism_id,
                o.scientific_name,
                o.kingdom,
                o.family,
                o.conservation_status,
                o.description,
                dg.sanskrit_name,
                dg.rasa,
                dg.guna,
                dg.virya,
                dg.vipaka,
                dg.dosha_karma,
                dg.therapeutic_class,
                dg.shodhana_required,
                dg.api_reference,
                s.title AS source_title,
                (
                    SELECT GROUP_CONCAT(DISTINCT vn.vernacular_name || ' (' || vn.language || ')')
                    FROM vernacular_names vn
                    WHERE vn.organism_id = o.organism_id
                ) AS vernacular_names,
                (
                    SELECT GROUP_CONCAT(val, '; ')
                    FROM (
                        SELECT DISTINCT c.preferred_name AS val
                        FROM organism_compounds oc
                        JOIN compounds c ON c.inchikey = oc.inchikey
                        WHERE oc.organism_id = o.organism_id AND oc.is_primary_active = 1
                    )
                ) AS primary_compounds,
                (
                    SELECT COUNT(DISTINCT oc.inchikey)
                    FROM organism_compounds oc
                    WHERE oc.organism_id = o.organism_id
                ) AS total_compound_count,
                (
                    SELECT COUNT(DISTINCT f.formulation_id)
                    FROM formulations f
                    WHERE f.organism_id = o.organism_id
                ) AS formulation_count,
                (
                    SELECT MAX(CASE f.safety_severity
                        WHEN 'critical_toxic_raw' THEN 4
                        WHEN 'high' THEN 3
                        WHEN 'moderate' THEN 2
                        ELSE 1 END)
                    FROM formulations f
                    WHERE f.organism_id = o.organism_id
                ) AS max_safety_rank
            FROM ayurveda_dravyaguna dg
            JOIN organisms o ON o.organism_id = dg.organism_id
            JOIN sources s ON s.source_id = dg.source_id
            WHERE 1 = 1
        """
        params: list[Any] = []
        if q_clean:
            q = f"%{q_clean}%"
            sql += """
              AND (
                  dg.sanskrit_name LIKE ?
                  OR o.scientific_name LIKE ?
                  OR dg.rasa LIKE ?
                  OR dg.guna LIKE ?
                  OR dg.dosha_karma LIKE ?
                  OR dg.therapeutic_class LIKE ?
                  OR dg.api_reference LIKE ?
                  OR o.description LIKE ?
                  OR EXISTS (
                      SELECT 1 FROM vernacular_names vn
                      WHERE vn.organism_id = o.organism_id
                        AND (vn.vernacular_name LIKE ? OR vn.transliteration LIKE ?)
                  )
              )
            """
            params.extend([q] * 10)
        if therapeutic_class and therapeutic_class.lower() != "all":
            sql += " AND LOWER(COALESCE(dg.therapeutic_class, '')) LIKE LOWER(?)"
            params.append(f"%{therapeutic_class.strip()}%")
        if virya and virya.lower() != "all":
            sql += " AND LOWER(COALESCE(dg.virya, '')) LIKE LOWER(?)"
            params.append(f"%{virya.strip()}%")
        if dosha and dosha.lower() != "all":
            sql += " AND LOWER(COALESCE(dg.dosha_karma, '')) LIKE LOWER(?)"
            params.append(f"%{dosha.strip()}%")
        if shodhana_only:
            sql += " AND dg.shodhana_required = 1"

        sql += " ORDER BY dg.shodhana_required DESC, dg.sanskrit_name LIMIT ?"
        params.append(int(limit))
        rank_map = {4: "critical_toxic_raw", 3: "high", 2: "moderate", 1: "low"}
        with self._connect() as conn:
            out = []
            for r in conn.execute(sql, params).fetchall():
                d = dict(r)
                d["max_safety_severity"] = rank_map.get(d.pop("max_safety_rank"), "low")
                out.append(d)
            return out

    def find_cross_tradition_compounds(
        self,
        primary_only: bool = False,
        query: str = "",
        min_traditions: int = 2,
        limit: int = 200,
    ) -> list[dict]:
        """Identify exact molecules (by Standard InChIKey) shared independently across 2+ medical traditions."""
        q = f"%{query.strip()}%"
        primary_clause = "AND oc.is_primary_active = 1" if primary_only else ""
        sql = f"""
            SELECT
                c.inchikey,
                c.preferred_name AS compound_name,
                c.chembl_id,
                c.pubchem_cid,
                c.molecular_formula,
                c.molecular_weight,
                c.chemical_class,
                c.max_clinical_phase,
                MAX(oc.is_primary_active) AS is_primary_active,
                COUNT(DISTINCT f.tradition) AS tradition_count,
                COUNT(DISTINCT o.organism_id) AS organism_count,
                GROUP_CONCAT(DISTINCT f.tradition) AS traditions,
                GROUP_CONCAT(DISTINCT o.scientific_name) AS organisms,
                (
                    SELECT COUNT(DISTINCT ct.target_id)
                    FROM compound_targets ct
                    WHERE ct.inchikey = c.inchikey
                ) AS target_count
            FROM compounds c
            JOIN organism_compounds oc ON oc.inchikey = c.inchikey
            JOIN organisms o ON o.organism_id = oc.organism_id
            JOIN formulations f ON f.organism_id = o.organism_id
            WHERE (
                ? = '%%'
                OR c.preferred_name LIKE ?
                OR c.inchikey LIKE ?
                OR c.chembl_id LIKE ?
                OR c.chemical_class LIKE ?
                OR o.scientific_name LIKE ?
                OR f.tradition LIKE ?
            )
            {primary_clause}
            GROUP BY c.inchikey, c.preferred_name, c.chembl_id, c.pubchem_cid,
                     c.molecular_formula, c.molecular_weight, c.chemical_class, c.max_clinical_phase
            HAVING COUNT(DISTINCT f.tradition) >= ?
            ORDER BY MAX(oc.is_primary_active) DESC, tradition_count DESC, target_count DESC, c.max_clinical_phase DESC, c.preferred_name
            LIMIT ?
        """
        params = [q, q, q, q, q, q, q, int(min_traditions), int(limit)]
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def find_cross_cultural_organisms(
        self,
        query: str = "",
        min_traditions: int = 2,
        limit: int = 120,
    ) -> list[dict]:
        """
        Cross-Cultural Translation & Concordance Engine:
        Unifies the exact same biological species across multiple medical traditions, returning
        all multilingual vernacular translations alongside each tradition's distinct preparation
        and therapeutic function to surface cross-cultural validation and repurposing hypotheses.
        """
        q_clean = query.strip()
        sql = """
            SELECT
                o.organism_id,
                o.scientific_name,
                o.kingdom,
                o.family,
                o.conservation_status,
                o.description,
                COUNT(DISTINCT f.tradition) AS tradition_count,
                GROUP_CONCAT(DISTINCT f.tradition) AS traditions
            FROM organisms o
            JOIN formulations f ON f.organism_id = o.organism_id
            WHERE 1 = 1
        """
        params: list[Any] = []
        if q_clean:
            q = f"%{q_clean}%"
            sql += """
              AND (
                  o.scientific_name LIKE ?
                  OR o.description LIKE ?
                  OR EXISTS (
                      SELECT 1 FROM formulations f2
                      WHERE f2.organism_id = o.organism_id
                        AND (f2.tradition LIKE ? OR f2.name LIKE ? OR f2.traditional_indication LIKE ? OR f2.modern_symptom_mapping LIKE ?)
                  )
                  OR EXISTS (
                      SELECT 1 FROM vernacular_names vn
                      WHERE vn.organism_id = o.organism_id
                        AND (vn.vernacular_name LIKE ? OR vn.transliteration LIKE ? OR vn.language LIKE ?)
                  )
                  OR EXISTS (
                      SELECT 1 FROM organism_compounds oc
                      JOIN compounds c ON c.inchikey = oc.inchikey
                      WHERE oc.organism_id = o.organism_id AND c.preferred_name LIKE ?
                  )
              )
            """
            params.extend([q] * 10)
        sql += """
            GROUP BY o.organism_id, o.scientific_name, o.kingdom, o.family, o.conservation_status, o.description
            HAVING COUNT(DISTINCT f.tradition) >= ?
            ORDER BY tradition_count DESC, o.scientific_name
            LIMIT ?
        """
        params.extend([int(min_traditions), int(limit)])
        with self._connect() as conn:
            base_rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
            results = []
            for row in base_rows:
                oid = row["organism_id"]
                translations = [
                    dict(v)
                    for v in conn.execute(
                        """
                        SELECT tradition, language, vernacular_name, transliteration
                        FROM vernacular_names
                        WHERE organism_id = ?
                        ORDER BY tradition, language, vernacular_name
                        """,
                        (oid,),
                    ).fetchall()
                ]
                uses = [
                    dict(u)
                    for u in conn.execute(
                        """
                        SELECT f.formulation_id, f.tradition, f.name AS formulation_name,
                               f.part_used, f.preparation_method, f.processing_required,
                               f.vehicle_anupana, f.route, f.traditional_indication,
                               f.modern_symptom_mapping, f.safety_severity, f.evidence_tier,
                               s.title AS source_title
                        FROM formulations f
                        JOIN sources s ON s.source_id = f.source_id
                        WHERE f.organism_id = ?
                        ORDER BY CASE WHEN f.tradition = 'Ayurveda' THEN 0 ELSE 1 END, f.tradition, f.name
                        """,
                        (oid,),
                    ).fetchall()
                ]
                primary_compounds = [
                    dict(c)
                    for c in conn.execute(
                        """
                        SELECT c.inchikey, c.preferred_name, c.chembl_id, c.max_clinical_phase,
                               (SELECT COUNT(DISTINCT ct.target_id) FROM compound_targets ct WHERE ct.inchikey = c.inchikey) AS target_count
                        FROM organism_compounds oc
                        JOIN compounds c ON c.inchikey = oc.inchikey
                        WHERE oc.organism_id = ? AND oc.is_primary_active = 1
                        GROUP BY c.inchikey
                        ORDER BY target_count DESC, c.max_clinical_phase DESC, c.preferred_name
                        """,
                        (oid,),
                    ).fetchall()
                ]
                row["vernacular_translations"] = translations
                row["tradition_uses"] = uses
                row["primary_compounds"] = primary_compounds
                results.append(row)
            return results

    def find_repurposing_candidates(
        self,
        disease_query: str = "",
        min_score: float = 0.5,
        primary_only: bool = False,
        therapeutic_area: str | None = None,
        limit: int = 200,
    ) -> list[dict]:
        """
        Deterministic multi-hop drug repurposing query:
        Organism + Tradition -> Active Compound (InChIKey) -> Protein Target -> Modern Disease
        """
        q = f"%{disease_query.strip()}%"
        primary_clause = "AND oc.is_primary_active = 1" if primary_only else ""
        area_clause = ""
        params: list[Any] = [min_score, q, q, q, q, q, q, q]
        if therapeutic_area and therapeutic_area.lower() != "all":
            area_clause = "AND LOWER(COALESCE(d.therapeutic_area, '')) LIKE LOWER(?)"
            params.append(f"%{therapeutic_area.strip()}%")
        params.append(int(limit))

        sql = f"""
            SELECT
                d.disease_id,
                d.disease_name,
                d.therapeutic_area,
                MAX(td.association_score) AS association_score,
                MAX(td.clinical_phase) AS target_disease_phase,
                MAX(td.repurposing_rationale) AS repurposing_rationale,
                pt.target_id,
                pt.gene_symbol,
                pt.target_name,
                GROUP_CONCAT(DISTINCT ct.action_type) AS action_type,
                MAX(ct.mechanism_of_action) AS mechanism_of_action,
                MIN(ct.potency_nm) AS potency_nm,
                MAX(ct.evidence_tier) AS target_evidence_tier,
                c.inchikey,
                c.preferred_name AS active_compound,
                c.chembl_id,
                c.max_clinical_phase,
                c.cyp_interactions,
                MAX(oc.is_primary_active) AS is_primary_active,
                o.organism_id,
                o.scientific_name AS organism,
                GROUP_CONCAT(DISTINCT f.tradition) AS traditions,
                GROUP_CONCAT(DISTINCT f.safety_severity) AS safety_levels,
                GROUP_CONCAT(DISTINCT s_td.title) AS evidence_source
            FROM target_diseases td
            JOIN diseases d ON d.disease_id = td.disease_id
            JOIN protein_targets pt ON pt.target_id = td.target_id
            JOIN compound_targets ct ON ct.target_id = pt.target_id
            JOIN compounds c ON c.inchikey = ct.inchikey
            JOIN organism_compounds oc ON oc.inchikey = c.inchikey
            JOIN organisms o ON o.organism_id = oc.organism_id
            LEFT JOIN formulations f ON f.organism_id = o.organism_id
            JOIN sources s_td ON s_td.source_id = td.source_id
            WHERE td.association_score >= ?
              AND (
                  ? = '%%'
                  OR d.disease_name LIKE ?
                  OR d.therapeutic_area LIKE ?
                  OR pt.target_name LIKE ?
                  OR pt.gene_symbol LIKE ?
                  OR c.preferred_name LIKE ?
                  OR o.scientific_name LIKE ?
              )
              {primary_clause}
              {area_clause}
            GROUP BY d.disease_id, pt.target_id, c.inchikey, o.organism_id
            ORDER BY MAX(oc.is_primary_active) DESC, MAX(td.association_score) DESC, c.preferred_name
            LIMIT ?
        """
        with self._connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    def get_compound_dossier(self, inchikey_or_name: str) -> dict[str, Any] | None:
        """Full provenance dossier for a single compound by InChIKey, ChEMBL ID, or name."""
        key = inchikey_or_name.strip()
        with self._connect() as conn:
            comp = conn.execute(
                """
                SELECT * FROM compounds
                WHERE UPPER(inchikey) = UPPER(?)
                   OR LOWER(preferred_name) = LOWER(?)
                   OR UPPER(COALESCE(chembl_id, '')) = UPPER(?)
                LIMIT 1
                """,
                (key, key, key),
            ).fetchone()
            if not comp:
                return None
            ik = comp["inchikey"]
            organisms = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT o.organism_id, o.scientific_name, o.kingdom, o.family,
                           dg.sanskrit_name, oc.part_used, oc.concentration_notes,
                           oc.is_primary_active, oc.evidence_tier, s.title AS source_title,
                           GROUP_CONCAT(DISTINCT f.tradition) AS traditions
                    FROM organism_compounds oc
                    JOIN organisms o ON o.organism_id = oc.organism_id
                    JOIN sources s ON s.source_id = oc.source_id
                    LEFT JOIN ayurveda_dravyaguna dg ON dg.organism_id = o.organism_id
                    LEFT JOIN formulations f ON f.organism_id = o.organism_id
                    WHERE oc.inchikey = ?
                    GROUP BY o.organism_id, oc.part_used
                    ORDER BY oc.is_primary_active DESC, o.scientific_name
                    """,
                    (ik,),
                ).fetchall()
            ]
            formulations = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT DISTINCT f.formulation_id, f.name, f.tradition, o.scientific_name,
                           f.preparation_method, f.processing_required, f.vehicle_anupana,
                           f.safety_severity, f.evidence_tier
                    FROM organism_compounds oc
                    JOIN organisms o ON o.organism_id = oc.organism_id
                    JOIN formulations f ON f.organism_id = o.organism_id
                    WHERE oc.inchikey = ?
                    ORDER BY f.tradition, f.name
                    LIMIT 30
                    """,
                    (ik,),
                ).fetchall()
            ]
            targets = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT pt.target_id, pt.gene_symbol, pt.target_name, pt.target_organism,
                           ct.action_type, ct.mechanism_of_action, ct.potency_nm, ct.evidence_tier,
                           d.disease_id, d.disease_name, d.therapeutic_area,
                           td.association_score, td.repurposing_rationale
                    FROM compound_targets ct
                    JOIN protein_targets pt ON pt.target_id = ct.target_id
                    LEFT JOIN target_diseases td ON td.target_id = pt.target_id
                    LEFT JOIN diseases d ON d.disease_id = td.disease_id
                    WHERE ct.inchikey = ?
                    ORDER BY td.association_score DESC, pt.gene_symbol
                    LIMIT 80
                    """,
                    (ik,),
                ).fetchall()
            ]
            return {
                "compound": dict(comp),
                "organisms": organisms,
                "formulations": formulations,
                "targets_and_repurposing": targets,
            }

    def get_organism_dossier(self, organism_id_or_name: str) -> dict[str, Any] | None:
        """Full dossier for a single organism by organism_id, scientific name (exact or prefix), or vernacular name."""
        key = organism_id_or_name.strip()
        if not key:
            return None
        with self._connect() as conn:
            org = conn.execute(
                """
                SELECT * FROM organisms
                WHERE UPPER(organism_id) = UPPER(?)
                   OR LOWER(scientific_name) = LOWER(?)
                   OR LOWER(scientific_name) LIKE LOWER(?)
                ORDER BY
                    CASE
                        WHEN UPPER(organism_id) = UPPER(?) THEN 0
                        WHEN LOWER(scientific_name) = LOWER(?) THEN 1
                        ELSE 2
                    END,
                    LENGTH(scientific_name)
                LIMIT 1
                """,
                (key, key, f"{key} (%", key, key),
            ).fetchone()
            if not org:
                org = conn.execute(
                    """
                    SELECT o.* FROM organisms o
                    JOIN vernacular_names vn ON vn.organism_id = o.organism_id
                    WHERE LOWER(vn.vernacular_name) = LOWER(?)
                       OR LOWER(COALESCE(vn.transliteration, '')) = LOWER(?)
                    LIMIT 1
                    """,
                    (key, key),
                ).fetchone()
            if not org:
                return None
            oid = org["organism_id"]
            org_dict = dict(org)
            try:
                org_dict["native_regions"] = json.loads(org_dict.get("native_regions") or "[]")
            except json.JSONDecodeError:
                org_dict["native_regions"] = []

            dg = conn.execute(
                """
                SELECT dg.*, s.title AS source_title
                FROM ayurveda_dravyaguna dg
                JOIN sources s ON s.source_id = dg.source_id
                WHERE dg.organism_id = ?
                """,
                (oid,),
            ).fetchone()

            vernaculars = [
                dict(r)
                for r in conn.execute(
                    "SELECT tradition, language, vernacular_name, transliteration FROM vernacular_names WHERE organism_id = ? ORDER BY tradition, language",
                    (oid,),
                ).fetchall()
            ]
            formulations = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT f.*, s.title AS source_title, s.url_or_doi AS source_ref
                    FROM formulations f
                    JOIN sources s ON s.source_id = f.source_id
                    WHERE f.organism_id = ?
                    ORDER BY f.tradition, f.name
                    """,
                    (oid,),
                ).fetchall()
            ]
            compounds = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT c.inchikey, c.preferred_name, c.chembl_id, c.pubchem_cid,
                           c.molecular_formula, c.molecular_weight, c.chemical_class,
                           c.max_clinical_phase, oc.part_used, oc.concentration_notes,
                           oc.is_primary_active, oc.evidence_tier, s.title AS source_title,
                           (SELECT COUNT(DISTINCT ct.target_id) FROM compound_targets ct WHERE ct.inchikey = c.inchikey) AS target_count
                    FROM organism_compounds oc
                    JOIN compounds c ON c.inchikey = oc.inchikey
                    JOIN sources s ON s.source_id = oc.source_id
                    WHERE oc.organism_id = ?
                    ORDER BY oc.is_primary_active DESC, target_count DESC, c.max_clinical_phase DESC, c.preferred_name
                    LIMIT 100
                    """,
                    (oid,),
                ).fetchall()
            ]
            return {
                "organism": org_dict,
                "ayurveda_dravyaguna": dict(dg) if dg else None,
                "vernacular_names": vernaculars,
                "formulations": formulations,
                "compounds": compounds,
            }
