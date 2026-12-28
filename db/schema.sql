-- =============================================================================
-- EthnoPharma-KG Deterministic Relational Schema (SQLite 3)
-- Design Principles:
--   1. Canonical molecule unification via Standard InChIKey (27-char).
--   2. Mandatory provenance (source_id) & evidence_tier on every claim.
--   3. Strict separation between traditional syndromes and modern disease ontologies.
--   4. Explicit preparation_method, anupana/vehicle, Shodhana rules, and safety flags.
--   5. Dedicated Ayurvedic Dravyaguna pharmacology table (Rasa/Guna/Virya/Vipaka).
-- =============================================================================

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS sources (
    source_id        TEXT PRIMARY KEY,
    title            TEXT NOT NULL,
    source_type      TEXT NOT NULL CHECK (source_type IN (
                         'classical_text', 'pharmacopoeia', 'ethnobotanical_survey',
                         'open_database', 'peer_reviewed_paper', 'clinical_trial', 'regulatory'
                     )),
    url_or_doi       TEXT,
    publication_year INTEGER,
    license          TEXT,
    notes            TEXT
);

CREATE TABLE IF NOT EXISTS organisms (
    organism_id         TEXT PRIMARY KEY,
    scientific_name     TEXT NOT NULL UNIQUE,
    kingdom             TEXT NOT NULL CHECK (kingdom IN ('plant', 'animal', 'fungus', 'mineral')),
    family              TEXT,
    ncbi_taxon_id       TEXT,
    native_regions      TEXT, -- JSON array string
    conservation_status TEXT,
    description         TEXT
);

CREATE TABLE IF NOT EXISTS vernacular_names (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    organism_id     TEXT NOT NULL REFERENCES organisms(organism_id) ON DELETE CASCADE,
    tradition       TEXT NOT NULL,
    language        TEXT NOT NULL,
    vernacular_name TEXT NOT NULL,
    transliteration TEXT,
    UNIQUE(organism_id, tradition, language, vernacular_name)
);

CREATE TABLE IF NOT EXISTS ayurveda_dravyaguna (
    organism_id       TEXT PRIMARY KEY REFERENCES organisms(organism_id) ON DELETE CASCADE,
    sanskrit_name     TEXT NOT NULL,
    rasa              TEXT, -- Taste(s): Madhura, Amla, Lavana, Katu, Tikta, Kashaya
    guna              TEXT, -- Qualities: Laghu, Guru, Ruksha, Snigdha, Tikshna, Ushna, etc.
    virya             TEXT, -- Potency: Ushna / Sheeta
    vipaka            TEXT, -- Post-digestive effect: Madhura / Amla / Katu
    dosha_karma       TEXT, -- e.g. Kapha-Vatahara, Tridoshahara, Pitta-Kaphahara
    therapeutic_class TEXT, -- e.g. Medhya Rasayana, Hridya, Deepana-Pachana, Upavisha, Mahavisha
    shodhana_required INTEGER NOT NULL DEFAULT 0,
    api_reference     TEXT, -- Ayurvedic Pharmacopoeia of India volume/monograph reference
    source_id         TEXT NOT NULL REFERENCES sources(source_id)
);

CREATE TABLE IF NOT EXISTS compounds (
    inchikey              TEXT PRIMARY KEY,
    preferred_name        TEXT NOT NULL,
    canonical_smiles      TEXT NOT NULL,
    molecular_formula     TEXT,
    molecular_weight      REAL,
    chembl_id             TEXT,
    pubchem_cid           TEXT,
    coconut_id            TEXT,
    imppat_id             TEXT,
    chemical_class        TEXT,
    max_clinical_phase    INTEGER DEFAULT 0,
    bioavailability_notes TEXT,
    cyp_interactions      TEXT
);

CREATE TABLE IF NOT EXISTS organism_compounds (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    organism_id         TEXT NOT NULL REFERENCES organisms(organism_id) ON DELETE CASCADE,
    inchikey            TEXT NOT NULL REFERENCES compounds(inchikey) ON DELETE CASCADE,
    part_used           TEXT NOT NULL,
    concentration_notes TEXT,
    is_primary_active   INTEGER DEFAULT 1,
    evidence_tier       TEXT NOT NULL CHECK (evidence_tier IN (
                            'classical_text', 'ethnobotanical_survey', 'phytochemical_isolation',
                            'in_vitro', 'in_vivo_animal', 'human_clinical'
                        )),
    source_id           TEXT NOT NULL REFERENCES sources(source_id),
    UNIQUE(organism_id, inchikey, part_used, source_id)
);

CREATE TABLE IF NOT EXISTS formulations (
    formulation_id                 TEXT PRIMARY KEY,
    name                           TEXT NOT NULL,
    tradition                      TEXT NOT NULL,
    organism_id                    TEXT NOT NULL REFERENCES organisms(organism_id) ON DELETE CASCADE,
    part_used                      TEXT NOT NULL,
    preparation_method             TEXT NOT NULL,
    processing_required            TEXT,
    vehicle_anupana                TEXT,
    route                          TEXT NOT NULL,
    administration_timing          TEXT,
    traditional_dosage_reference   TEXT,
    traditional_indication         TEXT NOT NULL,
    modern_symptom_mapping         TEXT,
    safety_severity                TEXT NOT NULL CHECK (safety_severity IN ('low', 'moderate', 'high', 'critical_toxic_raw')),
    toxicity_and_contraindications TEXT NOT NULL,
    evidence_tier                  TEXT NOT NULL CHECK (evidence_tier IN (
                                       'classical_text', 'ethnobotanical_survey', 'phytochemical_isolation',
                                       'in_vitro', 'in_vivo_animal', 'human_clinical'
                                   )),
    source_id                      TEXT NOT NULL REFERENCES sources(source_id)
);

CREATE TABLE IF NOT EXISTS protein_targets (
    target_id       TEXT PRIMARY KEY,
    gene_symbol     TEXT,
    target_name     TEXT NOT NULL,
    target_organism TEXT NOT NULL DEFAULT 'Homo sapiens',
    target_class    TEXT
);

CREATE TABLE IF NOT EXISTS compound_targets (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    inchikey            TEXT NOT NULL REFERENCES compounds(inchikey) ON DELETE CASCADE,
    target_id           TEXT NOT NULL REFERENCES protein_targets(target_id) ON DELETE CASCADE,
    action_type         TEXT NOT NULL,
    mechanism_of_action TEXT,
    potency_nm          REAL,
    evidence_tier       TEXT NOT NULL CHECK (evidence_tier IN (
                            'in_vitro', 'in_vivo_animal', 'human_clinical', 'approved_mechanism'
                        )),
    source_id           TEXT NOT NULL REFERENCES sources(source_id),
    UNIQUE(inchikey, target_id, action_type, source_id)
);

CREATE TABLE IF NOT EXISTS diseases (
    disease_id       TEXT PRIMARY KEY,
    disease_name     TEXT NOT NULL,
    icd10_code       TEXT,
    therapeutic_area TEXT
);

CREATE TABLE IF NOT EXISTS target_diseases (
    id                    INTEGER PRIMARY KEY AUTOINCREMENT,
    target_id             TEXT NOT NULL REFERENCES protein_targets(target_id) ON DELETE CASCADE,
    disease_id            TEXT NOT NULL REFERENCES diseases(disease_id) ON DELETE CASCADE,
    association_score     REAL NOT NULL,
    clinical_phase        INTEGER DEFAULT 0,
    repurposing_rationale TEXT,
    source_id             TEXT NOT NULL REFERENCES sources(source_id),
    UNIQUE(target_id, disease_id, source_id)
);

CREATE INDEX IF NOT EXISTS idx_vernacular_name ON vernacular_names(vernacular_name);
CREATE INDEX IF NOT EXISTS idx_vernacular_tradition ON vernacular_names(tradition);
CREATE INDEX IF NOT EXISTS idx_vernacular_org ON vernacular_names(organism_id);
CREATE INDEX IF NOT EXISTS idx_dravyaguna_class ON ayurveda_dravyaguna(therapeutic_class);
CREATE INDEX IF NOT EXISTS idx_dravyaguna_shodhana ON ayurveda_dravyaguna(shodhana_required);
CREATE INDEX IF NOT EXISTS idx_compounds_name ON compounds(preferred_name);
CREATE INDEX IF NOT EXISTS idx_compounds_chembl ON compounds(chembl_id);
CREATE INDEX IF NOT EXISTS idx_org_comp_inchikey ON organism_compounds(inchikey);
CREATE INDEX IF NOT EXISTS idx_org_comp_primary ON organism_compounds(is_primary_active);
CREATE INDEX IF NOT EXISTS idx_org_comp_org_primary ON organism_compounds(organism_id, is_primary_active, inchikey);
CREATE INDEX IF NOT EXISTS idx_formulations_tradition ON formulations(tradition);
CREATE INDEX IF NOT EXISTS idx_formulations_org ON formulations(organism_id);
CREATE INDEX IF NOT EXISTS idx_formulations_safety ON formulations(safety_severity);
CREATE INDEX IF NOT EXISTS idx_targets_gene ON protein_targets(gene_symbol);
CREATE INDEX IF NOT EXISTS idx_comp_targets_inchikey ON compound_targets(inchikey);
CREATE INDEX IF NOT EXISTS idx_comp_targets_target ON compound_targets(target_id);
CREATE INDEX IF NOT EXISTS idx_diseases_name ON diseases(disease_name);
CREATE INDEX IF NOT EXISTS idx_target_diseases_target ON target_diseases(target_id);

CREATE VIEW IF NOT EXISTS v_cross_tradition_compounds AS
SELECT
    c.inchikey,
    c.preferred_name AS compound_name,
    c.chembl_id,
    COUNT(DISTINCT f.tradition) AS tradition_count,
    GROUP_CONCAT(DISTINCT f.tradition) AS traditions,
    GROUP_CONCAT(DISTINCT o.scientific_name) AS organisms
FROM compounds c
JOIN organism_compounds oc ON oc.inchikey = c.inchikey
JOIN organisms o ON o.organism_id = oc.organism_id
JOIN formulations f ON f.organism_id = o.organism_id
GROUP BY c.inchikey, c.preferred_name, c.chembl_id
HAVING COUNT(DISTINCT f.tradition) >= 2;

CREATE VIEW IF NOT EXISTS v_cross_cultural_organisms AS
SELECT
    o.organism_id,
    o.scientific_name,
    o.kingdom,
    o.family,
    COUNT(DISTINCT f.tradition) AS tradition_count,
    GROUP_CONCAT(DISTINCT f.tradition) AS traditions,
    (
        SELECT GROUP_CONCAT(val, '; ')
        FROM (
            SELECT DISTINCT vn.vernacular_name || ' (' || vn.language || ' · ' || vn.tradition || ')' AS val
            FROM vernacular_names vn
            WHERE vn.organism_id = o.organism_id
        )
    ) AS translated_names
FROM organisms o
JOIN formulations f ON f.organism_id = o.organism_id
GROUP BY o.organism_id, o.scientific_name, o.kingdom, o.family
HAVING COUNT(DISTINCT f.tradition) >= 2;
