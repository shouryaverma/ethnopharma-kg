"""End-to-end verification tests for the EthnoPharma Knowledge Graph."""

import json
import re
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from api.main import app
from db.init_db import init_database
from etl.common import get_conn, is_valid_inchikey, normalize_formula, normalize_kingdom, resolve_or_create_organism
from etl.deduplicate import deduplicate_database, deduplicate_seed
from etl.export_graph import export_neo4j_cypher, export_postgres_sql
from query_engine.deterministic_queries import EthnoPharmaStore
from query_engine.llm_bridge import GroundedEthnoAssistant
from query_engine.sql_guard import UnsafeSQLError, execute_sandboxed_sql
from training.build_training_dataset import build_dataset


class TestEthnoPharmaKG(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.TemporaryDirectory()
        cls.db_path = Path(cls.tmpdir.name) / "test_ethnopharma.db"
        init_database(cls.db_path, reset=True)
        cls.store = EthnoPharmaStore(cls.db_path)

    @classmethod
    def tearDownClass(cls):
        cls.tmpdir.cleanup()

    def test_seed_counts_full_tradition_names_and_all_four_kingdoms(self):
        stats = self.store.get_summary_stats()
        self.assertGreaterEqual(stats["organisms"], 385)
        self.assertGreaterEqual(stats["ayurveda_dravyaguna"], 100)
        self.assertGreaterEqual(stats["compounds"], 360)
        self.assertGreaterEqual(stats["formulations"], 510)
        self.assertGreaterEqual(stats["protein_targets"], 60)
        self.assertGreaterEqual(stats["diseases"], 25)
        self.assertGreaterEqual(stats["cross_cultural_organisms"], 95)

        expected_traditions = (
            "Ayurveda",
            "Traditional Chinese Medicine",
            "African Traditional Medicine",
            "South American Traditional Medicine",
            "Australian Aboriginal Traditional Medicine",
            "Māori Traditional Medicine (Rongoā Māori)",
            "Oceania and Pacific Island Traditional Medicine",
            "Unani Medicine",
            "Siddha Medicine",
            "Tibetan Medicine",
            "Japanese Kampo Medicine",
            "European Herbal Medicine",
        )
        for trad in expected_traditions:
            self.assertIn(trad, stats["traditions"])
            rows = self.store.search_remedies("", tradition=trad, limit=600)
            self.assertGreaterEqual(len(rows), 13, f"Expected at least 13 formulations in {trad}, found {len(rows)}")
        self.assertNotIn("TCM", stats["traditions"])

        for kingdom, min_cnt in (("plant", 350), ("animal", 9), ("fungus", 6), ("mineral", 3)):
            rows = execute_sandboxed_sql(self.db_path, f"SELECT COUNT(*) AS cnt FROM organisms WHERE kingdom = '{kingdom}'")
            self.assertGreaterEqual(rows[0]["cnt"], min_cnt, f"Expected at least {min_cnt} organisms in kingdom '{kingdom}'")

    def test_no_tcm_short_form_in_database_or_ui(self):
        tcm_rows = execute_sandboxed_sql(
            self.db_path,
            "SELECT formulation_id FROM formulations WHERE tradition = 'TCM' OR name LIKE '% TCM %'",
        )
        self.assertEqual(len(tcm_rows), 0)

        root = Path(__file__).resolve().parent.parent
        for ui_file in ("api/static/index.html", "api/static/app.js", "api/static/styles.css"):
            txt = (root / ui_file).read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"\bTCM\b", txt), f"Short form 'TCM' found in {ui_file}")

    def test_no_em_dashes_and_no_horizontal_scroll_in_ui(self):
        em_dash = "\u2014"
        root = Path(__file__).resolve().parent.parent
        for rel in (
            "api/static/index.html",
            "api/static/styles.css",
            "api/static/app.js",
            "api/static/static_engine.js",
            "api/main.py",
            "etl/deduplicate.py",
            "etl/ingest_tcm_excel.py",
            "scripts/build_static_site.py",
            "data/seed_ethnopharma.json",
            "training/build_training_dataset.py",
            "README.md",
        ):
            txt = (root / rel).read_text(encoding="utf-8")
            self.assertNotIn(em_dash, txt, f"Em dash found in {rel}")

        css = (root / "api/static/styles.css").read_text(encoding="utf-8")
        self.assertNotIn("overflow-x: auto", css)
        self.assertNotIn("overflow-x: scroll", css)

        html = (root / "api/static/index.html").read_text(encoding="utf-8")
        self.assertIn('id="traditionPills"', html)
        self.assertIn('class="nav-list"', html)
        self.assertNotIn("themeToggleMobile", html)

    def test_ayurveda_dravyaguna_dashamoola_and_shodhana(self):
        all_dg = self.store.list_ayurveda_materia_medica()
        self.assertGreaterEqual(len(all_dg), 90)

        dashamoola = self.store.list_ayurveda_materia_medica(therapeutic_class="Dashamoola")
        self.assertEqual(len(dashamoola), 10)

        medhya = self.store.list_ayurveda_materia_medica(therapeutic_class="Medhya")
        names = {r["sanskrit_name"] for r in medhya}
        self.assertIn("Brahmi", names)
        self.assertIn("Mandukaparni", names)
        self.assertIn("Shankhapushpi", names)

        shodhana_herbs = self.store.list_ayurveda_materia_medica(shodhana_only=True)
        shodhana_names = {r["sanskrit_name"] for r in shodhana_herbs}
        for required in ("Kupilu", "Vatsanabha", "Bhallataka", "Dhattura", "Gunja", "Guggulu", "Shilajatu", "Langali", "Karavira", "Arka", "Vijaya"):
            self.assertIn(required, shodhana_names)

        shodhana_forms = self.store.search_remedies(shodhana_only=True)
        self.assertGreaterEqual(len(shodhana_forms), 12)

    def test_cross_cultural_translation_concordance_and_oceania(self):
        # Searching Ashwagandha OR its Chinese, Zulu, Unani, or Tamil Siddha name returns ALL 5 traditions for Withania somnifera!
        for alias in ("Ashwagandha", "Nan Fei Zui Jia", "Ubuvimbha", "Asgandh", "Amukkara"):
            rems = self.store.search_remedies(alias)
            trads = {r["tradition"] for r in rems}
            self.assertIn("Ayurveda", trads, f"Missing Ayurveda when searching {alias}")
            self.assertIn("Traditional Chinese Medicine", trads, f"Missing Traditional Chinese Medicine when searching {alias}")
            self.assertIn("Unani Medicine", trads, f"Missing Unani Medicine when searching {alias}")
            self.assertIn("African Traditional Medicine", trads, f"Missing African Traditional Medicine when searching {alias}")
            self.assertIn("Siddha Medicine", trads, f"Missing Siddha Medicine when searching {alias}")

        cc = self.store.find_cross_cultural_organisms("Ashwagandha")
        self.assertEqual(len(cc), 1)
        self.assertEqual(cc[0]["scientific_name"], "Withania somnifera")
        self.assertEqual(cc[0]["tradition_count"], 5)
        self.assertGreaterEqual(len(cc[0]["vernacular_translations"]), 6)
        self.assertEqual(len(cc[0]["tradition_uses"]), 5)

        # Verify Oceania / Hawaiian / Maori / Australian Aboriginal records
        olena = self.store.find_cross_cultural_organisms("Olena")
        self.assertEqual(len(olena), 1)
        self.assertEqual(olena[0]["scientific_name"], "Curcuma longa")
        self.assertGreaterEqual(olena[0]["tradition_count"], 4)

        manuka = self.store.search_remedies("Manuka")
        self.assertGreaterEqual(len(manuka), 1)
        self.assertEqual(manuka[0]["tradition"], "Māori Traditional Medicine (Rongoā Māori)")

        kava = self.store.search_remedies("Kava")
        self.assertGreaterEqual(len(kava), 1)
        self.assertEqual(kava[0]["tradition"], "Oceania and Pacific Island Traditional Medicine")

        pituri = self.store.search_remedies("Pituri")
        self.assertEqual(len(pituri), 1)
        self.assertEqual(pituri[0]["tradition"], "Australian Aboriginal Traditional Medicine")

        aus_all = self.store.search_remedies("", tradition="Australian Aboriginal Traditional Medicine", limit=100)
        self.assertGreaterEqual(len(aus_all), 40)
        aus_names = {r["scientific_name"] for r in aus_all}
        for sp in (
            "Eremophila alternifolia",
            "Pittosporum angustifolium",
            "Pterocaulon sphacelatum",
            "Tinospora smilacina",
            "Alphitonia excelsa",
            "Alstonia constricta",
            "Duboisia myoporoides",
            "Cycas media",
            "Dromaius novaehollandiae",
            "Tetragonula carbonaria",
            "Corymbia calophylla",
        ):
            self.assertIn(sp, aus_names)

    def test_cross_tradition_inchikey_unification(self):
        shared = self.store.find_cross_tradition_compounds(primary_only=True)
        names = {r["compound_name"]: r for r in shared}
        self.assertIn("Berberine", names)
        self.assertGreaterEqual(names["Berberine"]["tradition_count"], 4)
        self.assertEqual(names["Berberine"]["inchikey"], "YBHILYKTIRIUTE-UHFFFAOYSA-N")
        self.assertIn("Reserpine", names)
        self.assertIn("Glycyrrhizin", names)
        self.assertIn("Baicalein", names)
        self.assertIn("Lapachol", names)
        self.assertIn("Puerarin", names)
        self.assertIn("Thymol", names)
        self.assertGreaterEqual(len(shared), 25)

    def test_repurposing_engine(self):
        res = self.store.find_repurposing_candidates("Tardive dyskinesia")
        self.assertGreaterEqual(len(res), 1)
        self.assertEqual(res[0]["active_compound"], "Reserpine")
        self.assertEqual(res[0]["gene_symbol"], "SLC18A2")

        park = self.store.find_repurposing_candidates("Parkinson")
        self.assertGreaterEqual(len(park), 1)
        self.assertTrue(any(r["active_compound"] == "Levodopa" and r["organism"] == "Mucuna pruriens" for r in park))

        gout = self.store.find_repurposing_candidates("Gout")
        self.assertTrue(any(r["active_compound"] == "Colchicine" and r["organism"] == "Gloriosa superba" for r in gout))

    def test_remedy_search_and_preparation_rules(self):
        qinghao = self.store.search_remedies("Qinghao")
        self.assertEqual(len(qinghao), 1)
        self.assertIn("DO NOT BOIL", qinghao[0]["processing_required"])
        self.assertEqual(qinghao[0]["tradition"], "Traditional Chinese Medicine")

        ashwa = self.store.search_remedies("Ashwagandha")
        self.assertGreaterEqual(len(ashwa), 1)
        self.assertEqual(ashwa[0]["sanskrit_name"], "Ashwagandha")

    def test_compound_and_organism_dossiers(self):
        c_dos = self.store.get_compound_dossier("YBHILYKTIRIUTE-UHFFFAOYSA-N")
        self.assertIsNotNone(c_dos)
        self.assertEqual(c_dos["compound"]["preferred_name"], "Berberine")
        self.assertGreaterEqual(len(c_dos["organisms"]), 3)
        self.assertGreaterEqual(len(c_dos["targets_and_repurposing"]), 2)

        o_dos = self.store.get_organism_dossier("ORG_BACOPA_MONNIERI")
        self.assertIsNotNone(o_dos)
        self.assertEqual(o_dos["ayurveda_dravyaguna"]["sanskrit_name"], "Brahmi")
        self.assertGreaterEqual(len(o_dos["formulations"]), 1)

    def test_sql_guard_blocks_mutations_and_allows_safe_functions(self):
        for bad_sql in [
            "DROP TABLE organisms",
            "DELETE FROM compounds",
            "INSERT INTO organisms VALUES ('x','y','plant',NULL,NULL,NULL,NULL,NULL)",
            "REPLACE INTO organisms (organism_id, scientific_name, kingdom) VALUES ('x','y','plant')",
            "SELECT * FROM organisms; DROP TABLE organisms",
            "PRAGMA table_info(organisms)",
        ]:
            with self.assertRaises(UnsafeSQLError):
                execute_sandboxed_sql(self.db_path, bad_sql)

        rows = execute_sandboxed_sql(
            self.db_path,
            "SELECT REPLACE(scientific_name, ' ', '_') AS slug FROM organisms LIMIT 3",
        )
        self.assertEqual(len(rows), 3)
        self.assertIn("_", rows[0]["slug"])

    def test_deterministic_assistant_fallback_and_ayurveda_routing(self):
        assistant = GroundedEthnoAssistant(self.db_path)
        assistant.base_url = ""
        out_cross = assistant.ask("Which compounds are shared across traditions?")
        self.assertEqual(out_cross["mode"], "deterministic_db_only")
        self.assertGreaterEqual(out_cross["row_count"], 5)

        out_shodhana = assistant.ask("Which Ayurvedic herbs require Shodhana detoxification?")
        self.assertEqual(out_shodhana["mode"], "deterministic_db_only")
        self.assertGreaterEqual(out_shodhana["row_count"], 10)

        out_dg = assistant.ask("Show Medhya Rasayana herbs in Ayurveda")
        self.assertEqual(out_dg["mode"], "deterministic_db_only")
        self.assertGreaterEqual(out_dg["row_count"], 3)

        # Typo-tolerant disease search ('diabeter' -> 'diabetes') must surface diseases_and_indications + organism_id
        out_typo = assistant.ask("diabeter")
        self.assertEqual(out_typo["mode"], "deterministic_db_only")
        self.assertGreaterEqual(out_typo["row_count"], 5)
        self.assertIn("diabeter", out_typo.get("fuzzy_corrections", {}))
        first_row = out_typo["rows"][0]
        self.assertIn("diseases_and_indications", first_row)
        self.assertIn("organism_id", first_row)
        self.assertIn("formulation_name", first_row)
        self.assertTrue(
            "diabet" in first_row["diseases_and_indications"].lower()
            or "glycem" in first_row["diseases_and_indications"].lower()
            or "prameha" in first_row["diseases_and_indications"].lower()
        )

        # Organism dossier lookup works by ID, exact scientific name, synonym prefix, and vernacular name
        self.assertIsNotNone(self.store.get_organism_dossier("Curcuma longa"))
        self.assertIsNotNone(self.store.get_organism_dossier("Eclipta prostrata"))
        self.assertIsNotNone(self.store.get_organism_dossier("Ashwagandha"))

    def test_etl_helpers_and_exporters(self):
        self.assertTrue(is_valid_inchikey("YBHILYKTIRIUTE-UHFFFAOYSA-N"))
        self.assertEqual(normalize_formula("C₁₀H₁₈O"), "C10H18O")
        self.assertEqual(normalize_kingdom("Fungi"), "fungus")
        self.assertEqual(normalize_kingdom("Animalia"), "animal")

        conn = get_conn(self.db_path)
        oid = resolve_or_create_organism(conn, "Annickia chlorantha")
        self.assertEqual(oid, "ORG_ENANTIA_CHLORANTHA")
        conn.close()

        pg_out = Path(self.tmpdir.name) / "export_pg.sql"
        neo_out = Path(self.tmpdir.name) / "export_neo4j.cypher"
        self.assertGreater(export_postgres_sql(self.db_path, pg_out), 400)
        self.assertGreater(export_neo4j_cypher(self.db_path, neo_out), 400)

    def test_training_dataset_builder_tradition_consistency(self):
        out_jsonl = Path(self.tmpdir.name) / "train.jsonl"
        n = build_dataset(self.db_path, out_jsonl)
        self.assertGreaterEqual(n, 500)

        lines = [json.loads(line) for line in out_jsonl.read_text(encoding="utf-8").splitlines() if line.strip()]
        tasks = {ex["task"] for ex in lines}
        self.assertIn("text_to_sql", tasks)
        self.assertIn("grounded_synthesis", tasks)
        self.assertIn("structured_etl_extraction", tasks)
        self.assertIn("grounded_abstention", tasks)

        sql_examples = [ex for ex in lines if ex["task"] == "text_to_sql"]
        for ex in sql_examples[:35]:
            content = ex["messages"][2]["content"]
            sql = content.replace("```sql", "").replace("```", "").strip()
            rows = execute_sandboxed_sql(self.db_path, sql)
            self.assertGreaterEqual(len(rows), 1, f"Generated SQL returned 0 rows: {sql}")

    def test_streaming_ask_endpoint_and_token_bridge(self):
        # 1. Offline deterministic SSE stream via FastAPI TestClient
        from api.main import assistant as api_assistant

        orig_url = api_assistant.base_url
        api_assistant.base_url = ""
        try:
            client = TestClient(app)
            resp = client.post("/api/ask/stream", json={"question": "Which Ayurvedic herbs require Shodhana detoxification?"})
            self.assertEqual(resp.status_code, 200)
            self.assertIn("text/event-stream", resp.headers.get("content-type", ""))
            events = [
                json.loads(line[5:].strip())
                for line in resp.text.splitlines()
                if line.startswith("data:") and line[5:].strip() != "[DONE]"
            ]
            event_types = [e["type"] for e in events]
            self.assertIn("meta", event_types)
            self.assertIn("delta", event_types)
            self.assertEqual(event_types[-1], "done")
            self.assertNotIn("\u2014", resp.text)
        finally:
            api_assistant.base_url = orig_url

        # 2. Mocked autoregressive OpenAI SSE token streaming through GroundedEthnoAssistant.ask_stream
        from unittest.mock import patch

        class _MockSSEResponse:
            def __init__(self, lines):
                self._lines = lines

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def raise_for_status(self):
                return None

            def iter_lines(self, chunk_size=1, decode_unicode=True):
                yield from self._lines

        mock_sse = [
            'data: {"choices":[{"delta":{"role":"assistant"}}]}',
            'data: {"choices":[{"delta":{"content":"<thi"}}]}',
            'data: {"choices":[{"delta":{"content":"nk>internal</think>\\n**Brahmi** "}}]}',
            'data: {"choices":[{"delta":{"content":"(*Bacopa monnieri*) \u2014 Medhya Rasayana."}}]}',
            "data: [DONE]",
        ]

        stream_assistant = GroundedEthnoAssistant(self.db_path)
        stream_assistant.base_url = "http://127.0.0.1:8001/v1"
        stream_assistant.model = "ethnopharma"

        with patch.object(
            stream_assistant,
            "_call_llm",
            return_value="```sql\nSELECT sanskrit_name FROM ayurveda_dravyaguna WHERE sanskrit_name = 'Brahmi';\n```",
        ), patch("query_engine.llm_bridge.requests.post", return_value=_MockSSEResponse(mock_sse)):
            # Default use_llm=False must stay instant deterministic even when base_url is configured
            default_events = list(stream_assistant.ask_stream("Tell me about Brahmi"))
            default_meta = next(e for e in default_events if e["type"] == "meta")
            self.assertEqual(default_meta["mode"], "deterministic_db_only")

            # Explicit use_llm=True runs live autoregressive streaming
            streamed = list(stream_assistant.ask_stream("Tell me about Brahmi", use_llm=True))

        types = [e["type"] for e in streamed]
        self.assertIn("status", types)
        self.assertIn("meta", types)
        self.assertEqual(types[-1], "done")
        meta = next(e for e in streamed if e["type"] == "meta")
        self.assertEqual(meta["mode"], "llm_text_to_sql_grounded")
        self.assertEqual(meta["row_count"], 1)
        full_text = "".join(e["content"] for e in streamed if e["type"] == "delta")
        self.assertIn("**Brahmi**", full_text)
        self.assertNotIn("<think>", full_text)
        self.assertNotIn("internal", full_text)
        self.assertNotIn("\u2014", full_text)

        # 3. Verify strict deterministic rescue rescues cross-tradition molecules while preserving abstention for fictional entities
        rescued_cross = stream_assistant._deterministic_strict_rescue(
            "Which compounds are shared across Ayurveda, Traditional Chinese Medicine, and African Traditional Medicine?"
        )
        self.assertIsNotNone(rescued_cross)
        self.assertGreaterEqual(len(rescued_cross[1]), 1)

        rescued_fictional = stream_assistant._deterministic_strict_rescue(
            "Show verified clinical safety data for Martian blue moss in Ayurveda."
        )
        self.assertIsNone(rescued_fictional)

    def test_llm_status_and_static_site_builder(self):
        client = TestClient(app)
        status_resp = client.get("/api/llm/status")
        self.assertEqual(status_resp.status_code, 200)
        body = status_resp.json()
        self.assertIn("available", body)
        self.assertIn("configured", body)

        from scripts.build_static_site import build_static_site

        out_dir = Path(self.tmpdir.name) / "gh_pages_site"
        build_static_site(out_dir, db_path=self.db_path)
        self.assertTrue((out_dir / ".nojekyll").exists())
        self.assertTrue((out_dir / "data" / "ethnopharma.db").exists())
        self.assertTrue((out_dir / "static_engine.js").exists())
        built_html = (out_dir / "index.html").read_text(encoding="utf-8")
        self.assertIn('content="static"', built_html)
        self.assertIn('src="./static_engine.js?v=', built_html)
        self.assertIn('src="./app.js?v=', built_html)
        self.assertIn('name="ethnopharma-db-url"', built_html)
        self.assertIn('id="initialLoader"', built_html)
        self.assertIn('id="scrollTopBtn"', built_html)
        self.assertNotIn("/static/", built_html)
        self.assertNotIn('href="/docs"', built_html)
        self.assertNotIn("\u2014", built_html)

    def test_smart_same_culture_deduplication_and_cross_culture_preservation(self):
        # 1. In-memory seed deduplication: same-culture duplicates merge; different cultures stay separate; synonyms collapse
        sample_seed = {
            "sources": [{"source_id": "SRC_1", "title": "Test Source", "source_type": "pharmacopoeia"}],
            "organisms": [
                {"organism_id": "ORG_VERONICA", "scientific_name": "Veronica stricta", "kingdom": "plant", "native_regions": ["New Zealand"], "description": "Koromiko"},
                {"organism_id": "ORG_HEBE_DUP", "scientific_name": "Hebe stricta", "kingdom": "plant", "native_regions": ["Aotearoa"], "description": "Synonym entry"},
            ],
            "compounds": [
                {"inchikey": "YBHILYKTIRIUTE-UHFFFAOYSA-N", "preferred_name": "Berberine", "canonical_smiles": "COc1ccc2cc3[n+]4ccc5cc6OCOc6cc5c4cc3c2c1OC", "max_clinical_phase": 1},
                {"inchikey": "YBHILYKTIRIUTE-UHFFFAOYSA-N", "preferred_name": "Berberine", "canonical_smiles": "COc1ccc2cc3[n+]4ccc5cc6OCOc6cc5c4cc3c2c1OC", "chembl_id": "CHEMBL1201187", "max_clinical_phase": 3},
            ],
            "vernacular_names": [
                {"organism_id": "ORG_VERONICA", "tradition": "Māori Traditional Medicine (Rongoā Māori)", "language": "Te Reo Maori", "vernacular_name": "Koromiko"},
                {"organism_id": "ORG_HEBE_DUP", "tradition": "Māori Traditional Medicine (Rongoā Māori)", "language": "Maori", "vernacular_name": "koromiko"},
            ],
            "organism_compounds": [
                {"organism_id": "ORG_VERONICA", "inchikey": "YBHILYKTIRIUTE-UHFFFAOYSA-N", "part_used": "Leaf", "is_primary_active": 0, "evidence_tier": "in_vitro", "source_id": "SRC_1"},
                {"organism_id": "ORG_HEBE_DUP", "inchikey": "YBHILYKTIRIUTE-UHFFFAOYSA-N", "part_used": "leaf", "is_primary_active": 1, "evidence_tier": "human_clinical", "source_id": "SRC_1"},
            ],
            "formulations": [
                {
                    "formulation_id": "F1",
                    "name": "Koromiko Leaf Decoction",
                    "tradition": "Māori Traditional Medicine (Rongoā Māori)",
                    "organism_id": "ORG_VERONICA",
                    "part_used": "Young leaf shoots",
                    "preparation_method": "Boiled in water",
                    "route": "Oral",
                    "traditional_indication": "Acute diarrhea and dysentery",
                    "modern_symptom_mapping": "Antidiarrheal astringency",
                    "safety_severity": "low",
                    "toxicity_and_contraindications": "Maintain hydration",
                    "evidence_tier": "classical_text",
                    "source_id": "SRC_1",
                },
                {
                    "formulation_id": "F2",
                    "name": "Hebe Stricta Shoot Tea",
                    "tradition": "Māori Traditional Medicine (Rongoā Māori)",
                    "organism_id": "ORG_HEBE_DUP",
                    "part_used": "Tender leaf tips",
                    "preparation_method": "Hot water steep for stomach upset",
                    "route": "Oral",
                    "traditional_indication": "Dysentery and stomach cramping",
                    "modern_symptom_mapping": "Antispasmodic relief",
                    "safety_severity": "moderate",
                    "toxicity_and_contraindications": "Avoid excessive chronic tannin intake",
                    "evidence_tier": "human_clinical",
                    "source_id": "SRC_1",
                },
                {
                    "formulation_id": "F3_OTHER_CULTURE",
                    "name": "European Koromiko Tincture",
                    "tradition": "European Herbal Medicine",
                    "organism_id": "ORG_VERONICA",
                    "part_used": "Young leaf shoots",
                    "preparation_method": "Hydroethanolic tincture",
                    "route": "Oral",
                    "traditional_indication": "Acute diarrhea and dysentery",
                    "modern_symptom_mapping": "Antidiarrheal astringency",
                    "safety_severity": "low",
                    "toxicity_and_contraindications": "Standard caution",
                    "evidence_tier": "ethnobotanical_survey",
                    "source_id": "SRC_1",
                },
            ],
        }
        deduped, s_stats = deduplicate_seed(sample_seed)
        self.assertEqual(s_stats["organisms_merged"], 1)
        self.assertEqual(s_stats["compounds_deduped"], 1)
        self.assertEqual(s_stats["vernaculars_deduped"], 1)
        self.assertEqual(s_stats["organism_compounds_deduped"], 1)
        self.assertEqual(s_stats["formulations_merged"], 1)
        self.assertEqual(len(deduped["organisms"]), 1)
        self.assertEqual(len(deduped["formulations"]), 2)
        maori_form = next(f for f in deduped["formulations"] if "Māori" in f["tradition"])
        self.assertEqual(maori_form["safety_severity"], "moderate")
        self.assertEqual(maori_form["evidence_tier"], "human_clinical")
        self.assertIn("stomach cramping", maori_form["traditional_indication"].lower())
        self.assertIn("excessive chronic tannin", maori_form["toxicity_and_contraindications"].lower())

        # 2. Live SQLite database deduplication: same-culture duplicate merges, cross-culture preserved
        dup_db = Path(self.tmpdir.name) / "dedup_test.db"
        init_database(dup_db, reset=True)
        conn = get_conn(dup_db)
        with conn:
            conn.execute(
                """
                INSERT INTO formulations (
                    formulation_id, name, tradition, organism_id, part_used, preparation_method,
                    processing_required, vehicle_anupana, route, administration_timing,
                    traditional_dosage_reference, traditional_indication, modern_symptom_mapping,
                    safety_severity, toxicity_and_contraindications, evidence_tier, source_id
                ) VALUES (
                    'FORM_DUP_ASHWA_AYU', 'Ashwagandha Root Milk Decoction Duplicate', 'Ayurveda',
                    'ORG_WITHANIA_SOMNIFERA', 'Dried root', 'Simmered in warm milk',
                    'Standard drying', 'Warm cow milk', 'Oral', 'Bedtime',
                    '3 grams root powder', 'Stress fatigue and restless sleep', 'Insomnia and cortisol support',
                    'high', 'Extra pharmacovigilance hepatic monitoring note', 'human_clinical', 'SRC_API_AYURVEDA'
                )
                """
            )
        before_ayu = conn.execute(
            "SELECT COUNT(*) FROM formulations WHERE organism_id = 'ORG_WITHANIA_SOMNIFERA' AND tradition = 'Ayurveda'"
        ).fetchone()[0]
        before_total_ashwa = conn.execute(
            "SELECT COUNT(*) FROM formulations WHERE organism_id = 'ORG_WITHANIA_SOMNIFERA'"
        ).fetchone()[0]
        conn.close()
        self.assertEqual(before_ayu, 2)

        db_stats = deduplicate_database(dup_db)
        self.assertGreaterEqual(db_stats["formulations_merged"], 1)

        conn = get_conn(dup_db)
        after_ayu = conn.execute(
            "SELECT safety_severity, toxicity_and_contraindications FROM formulations WHERE organism_id = 'ORG_WITHANIA_SOMNIFERA' AND tradition = 'Ayurveda'"
        ).fetchall()
        after_total_ashwa = conn.execute(
            "SELECT COUNT(DISTINCT tradition) FROM formulations WHERE organism_id = 'ORG_WITHANIA_SOMNIFERA'"
        ).fetchone()[0]
        conn.close()

        self.assertEqual(len(after_ayu), 1)
        self.assertEqual(after_ayu[0]["safety_severity"], "high")
        self.assertIn("Extra pharmacovigilance hepatic monitoring note", after_ayu[0]["toxicity_and_contraindications"])
        # All 5 distinct cultures for Withania somnifera remain completely separate!
        self.assertEqual(after_total_ashwa, 5)
        self.assertEqual(before_total_ashwa - 1, 5)

    def test_excel_ingestion_safety_overrides_and_smart_routing(self):
        # 1. Reynoutria multiflora collapsed all 4 Excel rows into 1 high-risk Traditional Chinese Medicine formulation
        hsw = self.store.search_remedies("He Shou Wu")
        self.assertEqual(len(hsw), 1)
        self.assertEqual(hsw[0]["safety_severity"], "high")
        self.assertIn("hepatotoxicity", hsw[0]["toxicity_and_contraindications"].lower())

        # 2. Areca catechu carries high carcinogenicity override and bridges Ayurveda + Traditional Chinese Medicine
        areca = self.store.search_remedies("Areca catechu")
        self.assertEqual({r["tradition"] for r in areca}, {"Ayurveda", "Traditional Chinese Medicine"})
        for r in areca:
            self.assertEqual(r["safety_severity"], "high")
            self.assertIn("carcinogen", r["toxicity_and_contraindications"].lower())

        # 3. Gloydius halys is animal kingdom with critical_toxic_raw; Sodium Sulfate is mineral kingdom
        viper = self.store.search_remedies("Gloydius halys")
        self.assertEqual(len(viper), 1)
        self.assertEqual(viper[0]["kingdom"], "animal")
        self.assertEqual(viper[0]["safety_severity"], "critical_toxic_raw")

        mang = self.store.search_remedies("Mang Xiao")
        self.assertEqual(len(mang), 1)
        self.assertEqual(mang[0]["kingdom"], "mineral")

        # 4. Indian-only Ayurvedic herbs were NOT falsely duplicated into Traditional Chinese Medicine
        bacopa = self.store.search_remedies("Bacopa monnieri")
        self.assertEqual({r["tradition"] for r in bacopa}, {"Ayurveda"})
        rasna = self.store.search_remedies("Pluchea lanceolata")
        self.assertEqual({r["tradition"] for r in rasna}, {"Ayurveda"})
        self.assertEqual(rasna[0]["safety_severity"], "moderate")
        musli = self.store.search_remedies("Chlorophytum borivilianum")
        self.assertEqual({r["tradition"] for r in musli}, {"Ayurveda"})

        # 5. Zero same-culture duplicate formulations anywhere in the seeded database
        dups = execute_sandboxed_sql(
            self.db_path,
            "SELECT organism_id, tradition, COUNT(*) AS cnt FROM formulations GROUP BY organism_id, tradition HAVING cnt > 1",
        )
        self.assertEqual(len(dups), 0)

    def test_fastapi_endpoints_and_ui(self):
        client = TestClient(app)
        self.assertEqual(client.get("/").status_code, 200)
        self.assertEqual(client.get("/static/styles.css").status_code, 200)
        self.assertEqual(client.get("/static/app.js").status_code, 200)
        self.assertEqual(client.get("/api/stats").status_code, 200)
        self.assertEqual(client.get("/api/ayurveda?shodhana_only=true").status_code, 200)
        rem_all = client.get("/api/remedies?limit=1500")
        self.assertEqual(rem_all.status_code, 200)
        self.assertGreaterEqual(rem_all.json()["count"], 510)
        self.assertEqual(client.get("/api/remedies?tradition=Ayurveda").status_code, 200)
        self.assertEqual(client.get("/api/remedies?tradition=Traditional%20Chinese%20Medicine").status_code, 200)
        self.assertEqual(client.get("/api/cross-cultural?q=Ashwagandha").status_code, 200)
        self.assertEqual(client.get("/api/cross-tradition?primary_only=true").status_code, 200)
        self.assertEqual(client.get("/api/repurposing?q=Parkinson").status_code, 200)
        self.assertEqual(client.get("/api/compound/Berberine").status_code, 200)
        self.assertEqual(client.get("/api/organism/ORG_BACOPA_MONNIERI").status_code, 200)
        self.assertEqual(client.get("/api/organism/Curcuma%20longa").status_code, 200)
        self.assertEqual(client.get("/api/organism/Eclipta%20prostrata").status_code, 200)
        self.assertEqual(client.get("/api/organism/Ashwagandha").status_code, 200)
        self.assertEqual(client.post("/api/sql", json={"sql": "DROP TABLE organisms"}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
