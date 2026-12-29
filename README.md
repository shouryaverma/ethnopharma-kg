# EthnoPharma Knowledge Graph

A deterministic, provenance-backed **Global Traditional Medicine and Ethnopharmacology Knowledge Graph** paired with a **modern Web Explorer**, **bulk and live open-science pipelines**, and a **4-bit LoRA fine-tuning and local streaming stack for `sarvamai/sarvam-m` on a single NVIDIA RTX 4090 (24 GB VRAM)**.

Instead of asking language model weights to memorize herbs, dosages, and active compounds (which causes hallucinations), this architecture enforces strict separation of concerns:

1. **Deterministic Knowledge Graph Core:** SQLite by default (with PostgreSQL 16 and Neo4j 5 exporters) storing organisms across all four kingdoms (`plant`, `fungus`, `animal`, `mineral`), multilingual vernacular translations, **Ayurveda Dravyaguna monographs** (*Rasa, Guna, Virya, Vipaka, Dosha Karma, Shodhana*, Ayurvedic Pharmacopoeia of India volume references), classical formulations across twelve full-name medical traditions, canonical molecules unified by **Standard International Chemical Identifier Key**, UniProt protein targets, and modern disease associations.
2. **Cross-Cultural Translation and Function Concordance:** Search any organism by its name in Sanskrit, Hindi, Mandarin, Pinyin, Zulu, Yoruba, Māori, Hawaiian, Quechua, Urdu, Tibetan, Japanese, or English to view every culture's translated names, preparation methods, and converging or diverging therapeutic indications for the exact same species.
3. **Modern Local Web Explorer:** Responsive sidebar interface with zero horizontal scrolling, light mode and neutral-gray dark mode with subtle green accents, one-click medical tradition filtering, interactive slide-over Compound and Organism Dossiers, a read-only database query sandbox, and live autoregressive token streaming for natural-language queries.
4. **Grounded Language Model Bridge with Optional Toggle and Autoregressive Streaming:** Runs instant deterministic database retrieval by default (**Sarvam-M Language Model toggle is OFF by default** and stays locked unless your local Sarvam-M GPU server is running on port `8001`). When enabled locally, translates natural language into read-only SQLite `SELECT` queries (enforced by operating-system read-only mode, a mutating-keyword blocklist, and a three-second timeout), displays verified rows immediately, and streams grounded citations live token by token.
5. **Static GitHub Pages (`github.io`) Hosting:** Includes a client-side WebAssembly SQLite (`sql.js`) engine ([api/static/static_engine.js](api/static/static_engine.js)), static site builder ([scripts/build_static_site.py](scripts/build_static_site.py)), and GitHub Actions workflow ([.github/workflows/deploy-pages.yml](.github/workflows/deploy-pages.yml)) so the full deterministic Web Explorer (all 16,766 molecules, 517 formulations, Cross-Cultural Concordance, Target Repurposing, and Read-Only Database Query Sandbox) runs directly in any browser on GitHub Pages with zero backend server.

---

## Pre-Enriched Knowledge Graph Coverage

The repository ships with a verified, pre-enriched SQLite database ([data/ethnopharma.db](data/ethnopharma.db)) built from classical pharmacopoeias plus open-science enrichment from Zenodo LOTUS, Zenodo COCONUT, Wikidata, PubChem, ChEMBL, and Open Targets Platform Version 4:

| Entity | Count | Notes |
| --- | ---: | --- |
| Organisms | 391 | All 4 kingdoms (373 plants, 9 animals, 6 fungi, 3 minerals) |
| Classical Formulations | 517 | 12 full-name medical traditions (213 Traditional Chinese Medicine, 129 Ayurveda, 43 Australian Aboriginal, and 13 to 19 across every other culture) |
| Ayurveda Dravyaguna Monographs | 101 | Includes complete Dashamoola and Visha / Upavisha Shodhana protocols |
| Vernacular Translations | 807 | Multilingual names linked to species and tradition |
| Cross-Cultural Concordance Species | 97 | Organisms documented across 2 to 5 medical traditions |
| Canonical Molecules | 16,766 | Unified by 27-character Standard International Chemical Identifier Key |
| Cross-Tradition Unified Molecules | 8,470 | Exact molecules independently shared across multiple traditions |
| Protein Targets | 187 | Mapped to gene symbols and mechanisms of action |
| Modern Diseases | 913 | Mapped to Experimental Factor Ontology / Mondo identifiers |
| Target-Disease Repurposing Links | 1,701 | Scored associations from Open Targets and curated pharmacology |

**Twelve Medical Traditions Included:**
Ayurveda, Traditional Chinese Medicine, African Traditional Medicine, South American Traditional Medicine, Australian Aboriginal Traditional Medicine, Māori Traditional Medicine (Rongoā Māori), Oceania and Pacific Island Traditional Medicine, Unani Medicine, Siddha Medicine, Tibetan Medicine, Japanese Kampo Medicine, and European Herbal Medicine.

---

## Repository Structure

```text
ethnopharma-kg/
├── api/
│   ├── main.py                      # FastAPI REST endpoints and Server-Sent Events streaming (/api/ask/stream)
│   └── static/                      # Modern Web Explorer (index.html, styles.css, app.js)
├── data/
│   ├── ethnopharma.db               # Pre-enriched SQLite Knowledge Graph (20 MB)
│   ├── seed_ethnopharma.json        # Verified curated seed records across 12 traditions
│   └── train_qlora_sample.jsonl     # 2,326 deterministic fine-tuning examples (English and Hindi)
├── db/
│   ├── init_db.py                   # Idempotent SQLite schema initializer and seed loader
│   ├── schema.sql                   # SQLite relational schema and concordance views
│   ├── schema_postgres.sql          # PostgreSQL 16 schema
│   └── schema_neo4j.cypher          # Neo4j 5 constraints and graph schema
├── etl/                             # Open-science ingestors (LOTUS, COCONUT, Wikidata, PubChem, ChEMBL, Open Targets, CSV/Excel) and smart same-culture deduplication (deduplicate.py)
├── query_engine/
│   ├── deterministic_queries.py     # Parameterized read-only SQLite query store
│   ├── sql_guard.py                 # Operating-system read-only connection, blocklist, and 3-second timeout guard
│   └── llm_bridge.py                # Grounded Text-to-SQL and streaming synthesis bridge
├── training/
│   ├── build_training_dataset.py    # Auto-generates verified JSON Lines training pairs from SQLite
│   ├── finetune_sarvam_4090.py      # 4-bit LoRA fine-tuning script for sarvamai/sarvam-m on 24 GB VRAM
│   ├── serve_local_4090.py          # OpenAI-compatible 4-bit LoRA streaming server (port 8001)
│   └── serve_vllm_4090.sh           # Launcher script (vLLM or serve_local_4090.py)
├── tests/
│   └── test_smoke.py                # 18 end-to-end verification tests
├── docker-compose.yml               # Optional PostgreSQL 16 and Neo4j 5 stack
├── requirements.txt                 # Core web explorer and query engine dependencies
├── requirements-train-4090.txt      # GPU fine-tuning and local serving dependencies
└── .env.example                     # Configuration template for local language model serving
```

---

## Quickstart: Web Explorer (Offline Deterministic Mode, No GPU Required)

You can run the full Web Explorer immediately using the bundled pre-enriched [data/ethnopharma.db](data/ethnopharma.db) without any GPU or language model:

```bash
# 1. Clone the repository
git clone https://github.com/<your-username>/ethnopharma-kg.git
cd ethnopharma-kg

# 2. Create and activate a Python 3.10+ virtual environment
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate

# 3. Install core dependencies
pip install -r requirements.txt

# 4. Run the verification test suite (18 tests)
python -m unittest discover -s tests -v

# 5. Launch the Web Explorer
uvicorn api.main:app --host 127.0.0.1 --port 8000
```

Open **http://127.0.0.1:8000** in your browser (interactive OpenAPI documentation is available at **http://127.0.0.1:8000/docs**).

> **Note:** If you want to rebuild the database from only the curated seed file (without the 7,000+ LOTUS/COCONUT/Open Targets molecules), run `python db/init_db.py --reset`.

---

## Complete Guide: Download `sarvamai/sarvam-m`, Fine-Tune with 4-Bit LoRA, and Stream Locally (RTX 4090)

This walkthrough downloads the open-weights **Sarvam-M** 24-billion-parameter model (`sarvamai/sarvam-m`, Apache 2.0, non-gated), fine-tunes a 177 MB LoRA adapter on the EthnoPharma Knowledge Graph using a single 24 GB GPU, and connects live autoregressive token streaming to the Web Explorer.

### Hardware and Disk Requirements
- **GPU:** Single NVIDIA RTX 4090 (24 GB VRAM) or equivalent Ampere/Ada/Hopper GPU with >= 24 GB VRAM
- **Driver:** NVIDIA CUDA 12.x driver (verified on Driver 575 / CUDA 12.9)
- **Disk Space:** ~50 GB free (~38.5 GB for cached `sarvamai/sarvam-m` safetensors + ~1.3 GB for LoRA epoch checkpoints)

### Step 1: Install CUDA-Matched PyTorch and Training Dependencies

Make sure your PyTorch CUDA wheel matches your installed NVIDIA driver (`nvidia-smi` shows your maximum supported CUDA version). For CUDA 12.x drivers, install the `cu128` wheels explicitly so PyPI does not pull a CUDA 13 build:

```bash
source .venv/bin/activate

# Install PyTorch for CUDA 12.x drivers
pip install torch==2.9.1 torchvision==0.24.1 torchaudio==2.9.1 --index-url https://download.pytorch.org/whl/cu128

# Install Transformers, PEFT, TRL, BitsAndBytes, Accelerate, and Datasets
pip install -r requirements-train-4090.txt

# Verify CUDA and 4-bit quantization detect your RTX 4090
python -c "import torch; print(torch.__version__, torch.cuda.is_available(), torch.cuda.get_device_name(0))"
```

### Step 2: Get the `sarvamai/sarvam-m` Base Model Weights

`sarvamai/sarvam-m` is publicly hosted on Hugging Face under the **Apache 2.0** license and is **not gated** (no Hugging Face access token is required).

- **Option A (Automatic):** Step 4 automatically downloads and caches `sarvamai/sarvam-m` (~38.5 GB) into `~/.cache/huggingface/hub` on first run.
- **Option B (Explicit Pre-Download):** Pre-download the weights ahead of time (optionally set `export HF_HOME=/path/to/large/disk` first if you want a custom cache location):

```bash
python -c "
from huggingface_hub import snapshot_download
path = snapshot_download('sarvamai/sarvam-m')
print('Downloaded sarvamai/sarvam-m to:', path)
"
```

### Step 3: Build (or Refresh) the Deterministic Fine-Tuning Dataset

[data/train_qlora_sample.jsonl](data/train_qlora_sample.jsonl) already contains **2,326** verified training conversations. Whenever you add new herbs, formulations, or open datasets to SQLite, regenerate it with:

```bash
python training/build_training_dataset.py \
  --db data/ethnopharma.db \
  --out data/train_qlora_sample.jsonl
```

This generates verified prompt-completion pairs across five tasks:
1. English and Hindi (Devanagari) Text-to-SQL against the exact SQLite schema and concordance views
2. Grounded provenance synthesis (preparation, Shodhana rules, safety severity, evidence tier, and citations)
3. Cross-Cultural Translation and Function Concordance comparisons
4. Structured ethnobotanical JSON extraction
5. Grounded empty-result abstention (refusing to fabricate facts when SQLite returns zero rows)

### Step 4: Run 4-Bit LoRA Fine-Tuning on Your RTX 4090

```bash
PYTORCH_ALLOC_CONF=expandable_segments:True \
python training/finetune_sarvam_4090.py \
  --model sarvamai/sarvam-m \
  --dataset data/train_qlora_sample.jsonl \
  --output-dir outputs/sarvam-m-ethnopharma-lora \
  --epochs 3 \
  --max-seq-len 1536
```

**What the training script configures automatically:**
- 4-bit NormalFloat4 double quantization (`bfloat16` compute) + LoRA (`r=16`, `alpha=32`, all attention and MLP projections) + `paged_adamw_8bit` + gradient checkpointing (~20 GB peak VRAM on RTX 4090)
- `sarvamai/sarvam-m` chat template alignment (`enable_thinking=False`, `fix_mistral_regex=True`, single `<s>` token handling, and completion-only loss masking)
- Runtime: ~40 minutes for 3 epochs (186 optimizer steps) on an RTX 4090 after initial download; saves the final 177 MB LoRA adapter to `outputs/sarvam-m-ethnopharma-lora/`

### Step 5: Configure `.env` and Start Both Local Servers

Create `.env` from [.env.example](.env.example):

```bash
cp .env.example .env
```

Edit `.env` so it points to your local fine-tuned model server:

```env
ETHNOPHARMA_DB_PATH=data/ethnopharma.db
LLM_BASE_URL=http://127.0.0.1:8001/v1
LLM_API_KEY=local-no-key-needed
LLM_MODEL=ethnopharma
```

Now launch the two servers in **two separate terminals**:

**Terminal 1: Start the fine-tuned Sarvam-M LoRA streaming server (port 8001)**
```bash
cd ethnopharma-kg
unset CUDA_VISIBLE_DEVICES LD_LIBRARY_PATH
bash training/serve_vllm_4090.sh
```
Wait ~25 seconds until you see:
`[OK] Serving 'ethnopharma' (sarvamai/sarvam-m + LoRA) on cuda:0 (~14.6 GB VRAM).`

> **Technical Note:** [training/serve_local_4090.py](training/serve_local_4090.py) pins the 4-bit model strictly to `cuda:0` (refusing silent CPU fallback), enables key-value caching (`use_cache=True`, overriding upstream `sarvamai/sarvam-m`'s default `use_cache: false` for fast ~13 tokens/sec generation), and streams tokens via OpenAI-compatible Server-Sent Events (`TextIteratorStreamer`). Verify GPU health anytime with `curl http://127.0.0.1:8001/health`.

**Terminal 2: Start the EthnoPharma Web Explorer (port 8000)**
```bash
cd ethnopharma-kg
.venv/bin/uvicorn api.main:app --host 127.0.0.1 --port 8000
```

Open **http://127.0.0.1:8000**, click **Query and Database Sandbox**, flip **Use Local Sarvam-M Language Model Synthesis** ON (it defaults to OFF for instant deterministic queries and automatically unlocks when port `8001` is detected), and ask any grounded question in English or Hindi to see verified SQL rows appear immediately while Sarvam-M autoregressively types the cited answer.

---

## Host the Deterministic Web Explorer on GitHub Pages (`github.io`)

You can publish the entire deterministic Web Explorer as a static GitHub Pages website with zero backend server. The browser loads `data/ethnopharma.db` (~20 MB raw, ~5 MB gzipped) directly into in-browser WebAssembly SQLite (`sql.js`), supporting all six views (including live Read-Only Database Queries) while locking the Sarvam-M Language Model switch OFF.

### Option 1: Automatic GitHub Actions Deployment (Recommended)
1. Push this repository to GitHub (`main` branch).
2. Open your repository on GitHub and go to **Settings -> Pages**.
3. Under **Build and deployment -> Source**, select **GitHub Actions**.
4. Push any commit to `main` (or run **Actions -> Deploy Deterministic Web Explorer to GitHub Pages -> Run workflow**).
5. Your live deterministic site will be published automatically at `https://<your-username>.github.io/<your-repo-name>/`.

### Option 2: Preview the Static Build Locally
```bash
python scripts/build_static_site.py --out _site
python -m http.server --directory _site 8080
```
Then open **http://127.0.0.1:8080** in your browser to test the 100% static WebAssembly SQLite version locally.

---

## Bulk Open Datasets and Live Scientific Enrichment

To expand the database further from open scientific repositories:

```bash
# 1. Ingest bulk LOTUS Creative Commons Zero frozen metadata (Zenodo record 7534071)
python -m etl.ingest_lotus --file path/to/230106_frozen_metadata.csv.gz --match-existing-organisms

# 2. Backfill COCONUT identifiers and NPClassifier chemical classes (Zenodo record 10629838)
python -m etl.ingest_coconut --file path/to/coconut_predictions.zip

# 3. Run live Wikidata ChEMBL resolution + batched Open Targets drug mechanisms and target-disease links
python -m etl.run_pipeline --enrich-all

# Optional individual enrichers:
python -m etl.run_pipeline --enrich-wikidata --per-species 40
python -m etl.run_pipeline --enrich-pubchem --pubchem-limit 200
python -m etl.run_pipeline --enrich-chembl

# 4. Ingest regional tabular exports (IMPPAT CSV or cross-Asian Excel workbooks)
python -m etl.ingest_imppat_csv --file path/to/export.csv --tradition Ayurveda
python -m etl.ingest_tcm_excel --file List_OF_TCM_R.xlsx --seed data/seed_ethnopharma.json --db data/ethnopharma.db

# 5. Smart same-culture deduplication and merge (automatically invoked by etl.run_pipeline; preserves separate cultures!)
python -m etl.deduplicate --db data/ethnopharma.db --seed data/seed_ethnopharma.json
```

---

## Scaling Up to PostgreSQL 16 and Neo4j 5

```bash
# Start PostgreSQL 16 (loads db/schema_postgres.sql automatically) and Neo4j 5
docker compose up -d

# Export your enriched SQLite database into PostgreSQL SQL or Neo4j Cypher
python -m etl.export_graph --format postgres --out data/export_postgres.sql
python -m etl.export_graph --format neo4j --out data/export_neo4j.cypher
```

---

## Disclaimer

This software is a **research database and informatics framework** for ethnopharmacology and computational drug repurposing. It is **not** a clinical medical device and must not be used for self-diagnosis, prescribing, or unsupervised treatment, especially for *Visha* and *Upavisha* raw-toxic organisms requiring formal pharmaceutical *Shodhana* detoxification.
