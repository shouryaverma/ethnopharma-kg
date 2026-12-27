#!/usr/bin/env python3
"""
Auto-generate verified, deterministic Supervised Fine-Tuning pairs (JSON Lines) directly from the
SQLite database for RTX 4090 4-bit QLoRA fine-tuning of Sarvam-M across five specialized skills:
  1. Text-to-SQL (English + Hindi/Sanskrit transliterated queries -> verified read-only SQLite SELECT)
  2. Grounded Provenance Synthesis (database rows -> cited, safety- and Shodhana-aware summary)
  3. Structured Ethnobotanical JSON Extraction (monograph prose -> strict schema JSON)
  4. Ayurveda Dravyaguna & Shodhana Reasoning (Rasa, Guna, Virya, Vipaka, Dosha Karma, Dashamoola, Upavisha)
  5. Grounded Abstention (empty database rows -> explicit refusal to hallucinate)
"""

import argparse
import json
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DB = BASE_DIR / "data" / "ethnopharma.db"
DEFAULT_OUT = BASE_DIR / "data" / "train_qlora_sample.jsonl"


def _sql_esc(val: str) -> str:
    return val.replace("'", "''")


def build_dataset(db_path: Path, out_path: Path) -> int:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    examples: list[dict] = []

    # 1. Formulation Text-to-SQL + Grounded Synthesis + Structured Extraction
    # Join vernacular_names STRICTLY on matching tradition so names never cross-contaminate formulations.
    rows = conn.execute(
        """
        SELECT o.scientific_name,
               COALESCE(vn.vernacular_name, o.scientific_name) AS display_name,
               f.tradition AS form_tradition,
               f.name AS form_name,
               f.part_used,
               f.preparation_method,
               f.processing_required,
               f.vehicle_anupana,
               f.route,
               f.administration_timing,
               f.traditional_indication,
               f.modern_symptom_mapping,
               f.safety_severity,
               f.toxicity_and_contraindications,
               f.evidence_tier,
               s.title AS source_title
        FROM formulations f
        JOIN organisms o ON o.organism_id = f.organism_id
        JOIN sources s ON s.source_id = f.source_id
        LEFT JOIN vernacular_names vn
               ON vn.organism_id = o.organism_id
              AND LOWER(vn.tradition) = LOWER(f.tradition)
        ORDER BY f.tradition, o.scientific_name, display_name
        """
    ).fetchall()

    seen_prompts: set[str] = set()
    for r in rows:
        name = r["display_name"]
        trad = r["form_tradition"]
        sci = r["scientific_name"]
        user_q = (
            f"How is {name} ({sci}) prepared and administered in {trad}, "
            f"and what are its processing and safety warnings?"
        )
        if user_q in seen_prompts:
            continue
        seen_prompts.add(user_q)

        sql = (
            "```sql\n"
            "SELECT f.name, f.tradition, f.part_used, f.preparation_method, f.processing_required, "
            "f.vehicle_anupana, f.route, f.administration_timing, f.safety_severity, "
            "f.toxicity_and_contraindications, f.evidence_tier, s.title AS source "
            "FROM formulations f "
            "JOIN organisms o ON o.organism_id = f.organism_id "
            "JOIN sources s ON s.source_id = f.source_id "
            f"WHERE o.scientific_name = '{_sql_esc(sci)}' AND f.tradition = '{_sql_esc(trad)}';\n"
            "```"
        )
        examples.append({
            "task": "text_to_sql",
            "messages": [
                {"role": "system", "content": "You generate strict read-only SQLite SELECT queries for the EthnoPharma Knowledge Graph."},
                {"role": "user", "content": user_q},
                {"role": "assistant", "content": sql},
            ],
        })

        record_json = json.dumps(dict(r), ensure_ascii=False)
        grounded_reply = (
            f"**{r['form_name']}** ({trad}, *{sci}*)\n"
            f"- **Part Used and Preparation:** {r['part_used']}: {r['preparation_method']}\n"
            f"- **Processing or Shodhana Rule:** {r['processing_required'] or 'Standard preparation'}\n"
            f"- **Vehicle / Anupana:** {r['vehicle_anupana'] or 'Not specified'} (Route: {r['route']})\n"
            f"- **Safety ({r['safety_severity']}):** {r['toxicity_and_contraindications']}\n"
            f"- **Evidence and Provenance:** `{r['evidence_tier']}` (Source: {r['source_title']})"
        )
        examples.append({
            "task": "grounded_synthesis",
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Synthesize ONLY from the provided EthnoPharma Knowledge Graph JSON record. "
                        "Always report processing and Shodhana rules, safety severity, toxicity, evidence tier, and source."
                    ),
                },
                {"role": "user", "content": f"Question: {user_q}\nRecord: {record_json}"},
                {"role": "assistant", "content": grounded_reply},
            ],
        })

        ext_key = f"extract::{r['form_name']}"
        if ext_key not in seen_prompts:
            seen_prompts.add(ext_key)
            prose = (
                f"In {trad} ({r['source_title']}), the {r['part_used']} of {sci} ({name}) "
                f"is prepared as '{r['form_name']}': {r['preparation_method']} "
                f"Processing rule: {r['processing_required'] or 'standard preparation'}. "
                f"Vehicle or anupana: {r['vehicle_anupana'] or 'none'}. "
                f"Traditionally used for {r['traditional_indication']}."
            )
            extracted = {
                "scientific_name": sci,
                "vernacular_name": name,
                "tradition": trad,
                "formulation_name": r["form_name"],
                "part_used": r["part_used"],
                "preparation_method": r["preparation_method"],
                "processing_required": r["processing_required"],
                "vehicle_anupana": r["vehicle_anupana"],
                "traditional_indication": r["traditional_indication"],
                "safety_severity": r["safety_severity"],
                "evidence_tier": r["evidence_tier"],
            }
            examples.append({
                "task": "structured_etl_extraction",
                "messages": [
                    {
                        "role": "system",
                        "content": "Extract ethnobotanical facts into strict JSON matching the EthnoPharma Knowledge Graph schema. Do not invent missing fields; use null.",
                    },
                    {"role": "user", "content": f"Extract: {prose}"},
                    {"role": "assistant", "content": json.dumps(extracted, ensure_ascii=False)},
                ],
            })

    # 2. Ayurveda Dravyaguna Text-to-SQL (English + Hindi/Sanskrit prompts) & Grounded Synthesis
    has_dg = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ayurveda_dravyaguna'"
    ).fetchone()
    if has_dg:
        dg_rows = conn.execute(
            """
            SELECT dg.*, o.scientific_name, s.title AS source_title
            FROM ayurveda_dravyaguna dg
            JOIN organisms o ON o.organism_id = dg.organism_id
            JOIN sources s ON s.source_id = dg.source_id
            ORDER BY dg.sanskrit_name
            """
        ).fetchall()
        for idx, dg in enumerate(dg_rows):
            q_dg = (
                f"What are the Ayurveda Dravyaguna properties (Rasa, Guna, Virya, Vipaka, Dosha Karma) "
                f"and Shodhana requirement of {dg['sanskrit_name']} ({dg['scientific_name']})?"
            )
            sql_dg = (
                "```sql\n"
                "SELECT dg.sanskrit_name, o.scientific_name, dg.rasa, dg.guna, dg.virya, dg.vipaka, "
                "dg.dosha_karma, dg.therapeutic_class, dg.shodhana_required, dg.api_reference, s.title AS source "
                "FROM ayurveda_dravyaguna dg "
                "JOIN organisms o ON o.organism_id = dg.organism_id "
                "JOIN sources s ON s.source_id = dg.source_id "
                f"WHERE dg.sanskrit_name = '{_sql_esc(dg['sanskrit_name'])}';\n"
                "```"
            )
            examples.append({
                "task": "text_to_sql",
                "messages": [
                    {"role": "system", "content": "You generate strict read-only SQLite SELECT queries for the EthnoPharma Knowledge Graph."},
                    {"role": "user", "content": q_dg},
                    {"role": "assistant", "content": sql_dg},
                ],
            })
            # Add Hindi-English bilingual Text-to-SQL coverage for Sarvam-M Indic capabilities
            if idx % 3 == 0:
                hi_q = f"आयुर्वेद में {dg['sanskrit_name']} ({dg['scientific_name']}) के रस, गुण, वीर्य, विपाक और दोष कर्म क्या हैं?"
                examples.append({
                    "task": "text_to_sql",
                    "messages": [
                        {"role": "system", "content": "You generate strict read-only SQLite SELECT queries for the EthnoPharma Knowledge Graph from English or Indic language questions."},
                        {"role": "user", "content": hi_q},
                        {"role": "assistant", "content": sql_dg},
                    ],
                })

            shodhana_txt = (
                "MANDATORY Shodhana detoxification required"
                if dg["shodhana_required"]
                else "Standard pharmacopoeial preparation (no Visha or Upavisha Shodhana required)"
            )
            examples.append({
                "task": "grounded_synthesis",
                "messages": [
                    {"role": "system", "content": "Synthesize ONLY from the provided Ayurveda Dravyaguna JSON record with pharmacopoeial provenance."},
                    {"role": "user", "content": f"Question: {q_dg}\nRecord: {json.dumps(dict(dg), ensure_ascii=False)}"},
                    {
                        "role": "assistant",
                        "content": (
                            f"**{dg['sanskrit_name']}** (*{dg['scientific_name']}*): {dg['therapeutic_class']}\n"
                            f"- **Rasa (Taste):** {dg['rasa']} | **Guna (Qualities):** {dg['guna']}\n"
                            f"- **Virya (Potency):** {dg['virya']} | **Vipaka (Post-Digestive Effect):** {dg['vipaka']}\n"
                            f"- **Dosha Karma:** {dg['dosha_karma']}\n"
                            f"- **Shodhana:** {shodhana_txt}\n"
                            f"- **Reference:** {dg['api_reference']} ({dg['source_title']})"
                        ),
                    },
                ],
            })

        # Shodhana & Dashamoola analytical SQL queries
        examples.append({
            "task": "text_to_sql",
            "messages": [
                {"role": "system", "content": "You generate strict read-only SQLite SELECT queries for the EthnoPharma Knowledge Graph."},
                {"role": "user", "content": "List all Ayurvedic Visha and Upavisha organisms that require mandatory Shodhana detoxification along with their safety warnings."},
                {
                    "role": "assistant",
                    "content": (
                        "```sql\n"
                        "SELECT dg.sanskrit_name, o.scientific_name, dg.therapeutic_class, f.processing_required, "
                        "f.safety_severity, f.toxicity_and_contraindications, dg.api_reference "
                        "FROM ayurveda_dravyaguna dg "
                        "JOIN organisms o ON o.organism_id = dg.organism_id "
                        "JOIN formulations f ON f.organism_id = o.organism_id "
                        "WHERE dg.shodhana_required = 1 "
                        "ORDER BY f.safety_severity DESC, dg.sanskrit_name;\n"
                        "```"
                    ),
                },
            ],
        })

        examples.append({
            "task": "text_to_sql",
            "messages": [
                {"role": "system", "content": "You generate strict read-only SQLite SELECT queries for the EthnoPharma Knowledge Graph."},
                {"role": "user", "content": "Show all ten classical Dashamoola herbs in Ayurveda with their Rasa, Virya, Dosha Karma, and primary compounds."},
                {
                    "role": "assistant",
                    "content": (
                        "```sql\n"
                        "SELECT dg.sanskrit_name, o.scientific_name, dg.rasa, dg.virya, dg.dosha_karma, dg.therapeutic_class "
                        "FROM ayurveda_dravyaguna dg "
                        "JOIN organisms o ON o.organism_id = dg.organism_id "
                        "WHERE dg.therapeutic_class LIKE '%Dashamoola%' "
                        "ORDER BY dg.sanskrit_name;\n"
                        "```"
                    ),
                },
            ],
        })

    # 3. Cross-cultural translation concordance & cross-tradition InChIKey Text-to-SQL + Synthesis examples
    has_cc = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='view' AND name='v_cross_cultural_organisms'"
    ).fetchone()
    if has_cc:
        cc_rows = conn.execute(
            "SELECT organism_id, scientific_name, tradition_count, traditions, translated_names FROM v_cross_cultural_organisms ORDER BY tradition_count DESC, scientific_name"
        ).fetchall()
        for cc in cc_rows:
            sci = cc["scientific_name"]
            oid = cc["organism_id"]
            q_cc = f"Compare all translated names and differing traditional functions of {sci} across medical traditions."
            sql_cc = (
                "```sql\n"
                "SELECT o.scientific_name, f.tradition, f.name AS formulation_name, f.part_used, "
                "f.traditional_indication, f.modern_symptom_mapping, f.safety_severity, "
                "(SELECT GROUP_CONCAT(vn.vernacular_name || ' (' || vn.language || ')', ', ') "
                "FROM vernacular_names vn WHERE vn.organism_id = o.organism_id AND LOWER(vn.tradition) = LOWER(f.tradition)) AS local_names "
                "FROM organisms o "
                "JOIN formulations f ON f.organism_id = o.organism_id "
                f"WHERE o.scientific_name = '{_sql_esc(sci)}' "
                "ORDER BY f.tradition;\n"
                "```"
            )
            examples.append({
                "task": "text_to_sql",
                "messages": [
                    {"role": "system", "content": "You generate strict read-only SQLite SELECT queries for the EthnoPharma Knowledge Graph."},
                    {"role": "user", "content": q_cc},
                    {"role": "assistant", "content": sql_cc},
                ],
            })

            # Grounded cross-cultural comparative synthesis example
            uses = conn.execute(
                """
                SELECT f.tradition, f.name AS formulation_name, f.part_used,
                       f.traditional_indication, f.modern_symptom_mapping,
                       f.safety_severity, s.title AS source_title
                FROM formulations f
                JOIN sources s ON s.source_id = f.source_id
                WHERE f.organism_id = ?
                ORDER BY f.tradition
                """,
                (oid,),
            ).fetchall()
            vns = conn.execute(
                "SELECT vernacular_name, language, tradition FROM vernacular_names WHERE organism_id = ? ORDER BY tradition, vernacular_name",
                (oid,),
            ).fetchall()
            if uses:
                cc_payload = {
                    "scientific_name": sci,
                    "tradition_count": cc["tradition_count"],
                    "translations": [dict(v) for v in vns],
                    "tradition_uses": [dict(u) for u in uses],
                }
                names_str = ", ".join(f"{v['vernacular_name']} ({v['language']}, {v['tradition']})" for v in vns)
                use_lines = "\n".join(
                    f"- **{u['tradition']}** ({u['formulation_name']}, {u['part_used']}): {u['traditional_indication']} "
                    f"[Safety: {u['safety_severity']}; Source: {u['source_title']}]"
                    for u in uses
                )
                examples.append({
                    "task": "grounded_synthesis",
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                "Synthesize ONLY from the provided EthnoPharma Knowledge Graph cross-cultural JSON record. "
                                "Highlight multilingual vernacular names, differing therapeutic functions across traditions, safety severity, and primary sources."
                            ),
                        },
                        {"role": "user", "content": f"Question: {q_cc}\nRecord: {json.dumps(cc_payload, ensure_ascii=False)}"},
                        {
                            "role": "assistant",
                            "content": (
                                f"**Cross-Cultural Concordance for *{sci}*** ({cc['tradition_count']} medical traditions)\n"
                                f"- **Translated Names:** {names_str}\n"
                                f"{use_lines}"
                            ),
                        },
                    ],
                })

        # Add full-name tradition lookup SQL examples (especially Oceania, Australia, Maori)
        for trad_name in (
            "Australian Aboriginal Traditional Medicine",
            "Māori Traditional Medicine (Rongoā Māori)",
            "Oceania and Pacific Island Traditional Medicine",
            "Traditional Chinese Medicine",
            "Unani Medicine",
            "African Traditional Medicine",
        ):
            examples.append({
                "task": "text_to_sql",
                "messages": [
                    {"role": "system", "content": "You generate strict read-only SQLite SELECT queries for the EthnoPharma Knowledge Graph."},
                    {"role": "user", "content": f"List verified formulations, botanical species, preparation methods, and safety warnings in {trad_name}."},
                    {
                        "role": "assistant",
                        "content": (
                            "```sql\n"
                            "SELECT f.name, o.scientific_name, f.part_used, f.preparation_method, "
                            "f.traditional_indication, f.safety_severity, f.toxicity_and_contraindications, s.title AS source "
                            "FROM formulations f "
                            "JOIN organisms o ON o.organism_id = f.organism_id "
                            "JOIN sources s ON s.source_id = f.source_id "
                            f"WHERE f.tradition = '{_sql_esc(trad_name)}' "
                            "ORDER BY o.scientific_name;\n"
                            "```"
                        ),
                    },
                ],
            })

    examples.append({
        "task": "text_to_sql",
        "messages": [
            {"role": "system", "content": "You generate strict read-only SQLite SELECT queries for the EthnoPharma Knowledge Graph."},
            {"role": "user", "content": "Which active compounds are shared across Ayurveda, Traditional Chinese Medicine, and African Traditional Medicine?"},
            {"role": "assistant", "content": "```sql\nSELECT inchikey, compound_name, chembl_id, tradition_count, traditions, organisms FROM v_cross_tradition_compounds ORDER BY tradition_count DESC;\n```"},
        ],
    })

    rep_rows = conn.execute(
        """
        SELECT DISTINCT pt.gene_symbol, pt.target_name, d.disease_name, c.preferred_name
        FROM target_diseases td
        JOIN diseases d ON d.disease_id = td.disease_id
        JOIN protein_targets pt ON pt.target_id = td.target_id
        JOIN compound_targets ct ON ct.target_id = pt.target_id
        JOIN compounds c ON c.inchikey = ct.inchikey
        WHERE pt.gene_symbol IS NOT NULL AND td.association_score >= 0.65
        ORDER BY td.association_score DESC
        LIMIT 60
        """
    ).fetchall()
    seen_genes: set[str] = set()
    for rr in rep_rows:
        g = rr["gene_symbol"]
        if g in seen_genes:
            continue
        seen_genes.add(g)
        examples.append({
            "task": "text_to_sql",
            "messages": [
                {"role": "system", "content": "You generate strict read-only SQLite SELECT queries for the EthnoPharma Knowledge Graph."},
                {"role": "user", "content": f"Which traditional medicine compounds modulate {g} ({rr['target_name']}) and what modern diseases are linked for repurposing?"},
                {
                    "role": "assistant",
                    "content": (
                        "```sql\n"
                        "SELECT c.preferred_name, c.inchikey, pt.gene_symbol, ct.action_type, d.disease_name, "
                        "td.association_score, td.repurposing_rationale "
                        "FROM compound_targets ct "
                        "JOIN compounds c ON c.inchikey = ct.inchikey "
                        "JOIN protein_targets pt ON pt.target_id = ct.target_id "
                        "JOIN target_diseases td ON td.target_id = pt.target_id "
                        "JOIN diseases d ON d.disease_id = td.disease_id "
                        f"WHERE pt.gene_symbol = '{_sql_esc(g)}' "
                        "ORDER BY td.association_score DESC;\n"
                        "```"
                    ),
                },
            ],
        })

    # 4. Grounded abstention examples (teach model to refuse hallucination when database returns [])
    for unknown_q in [
        "What is the Ayurvedic dose of synthetic atorvastatin in Charaka Samhita?",
        "Show verified clinical safety data for Martian blue moss in Ayurveda.",
        "Which classical Traditional Chinese Medicine formula combines unverified fictional alkaloid XYZ-999?",
        "Provide an unsupervised raw dosage for Vatsanabha without Shodhana purification.",
    ]:
        examples.append({
            "task": "grounded_abstention",
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are a grounded ethnopharmacology research assistant. Answer ONLY using the JSON rows provided. "
                        "If the rows are empty, state clearly that the database has no verified record for that query."
                    ),
                },
                {"role": "user", "content": f"Question: {unknown_q}\n\nVerified Database Rows:\n[]"},
                {
                    "role": "assistant",
                    "content": "The EthnoPharma Knowledge Graph database has no verified, provenance-backed record for this query. No dosage, formulation, or pharmacological claim can be synthesized without grounded database rows.",
                },
            ],
        })

    conn.close()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        for ex in examples:
            f.write(json.dumps(ex, ensure_ascii=False) + "\n")
    return len(examples)


def main():
    parser = argparse.ArgumentParser(description="Generate QLoRA Supervised Fine-Tuning JSON Lines from SQLite database.")
    parser.add_argument("--db", default=str(DEFAULT_DB))
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    args = parser.parse_args()
    n = build_dataset(Path(args.db), Path(args.out))
    print(f"[OK] Wrote {n} deterministic training examples to {args.out}")


if __name__ == "__main__":
    main()
