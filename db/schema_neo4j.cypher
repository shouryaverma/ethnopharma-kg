// =============================================================================
// EthnoPharma-KG Neo4j 5 Graph Schema & Deterministic Repurposing Queries
// =============================================================================

CREATE CONSTRAINT source_id_unique IF NOT EXISTS
FOR (s:Source) REQUIRE s.source_id IS UNIQUE;

CREATE CONSTRAINT organism_id_unique IF NOT EXISTS
FOR (o:Organism) REQUIRE o.organism_id IS UNIQUE;

CREATE CONSTRAINT compound_inchikey_unique IF NOT EXISTS
FOR (c:Compound) REQUIRE c.inchikey IS UNIQUE;

CREATE CONSTRAINT target_id_unique IF NOT EXISTS
FOR (t:ProteinTarget) REQUIRE t.target_id IS UNIQUE;

CREATE CONSTRAINT disease_id_unique IF NOT EXISTS
FOR (d:Disease) REQUIRE d.disease_id IS UNIQUE;

CREATE CONSTRAINT formulation_id_unique IF NOT EXISTS
FOR (f:Formulation) REQUIRE f.formulation_id IS UNIQUE;

CREATE INDEX vernacular_name_idx IF NOT EXISTS
FOR (v:VernacularName) ON (v.name);

CREATE INDEX organism_shodhana_idx IF NOT EXISTS
FOR (o:Organism) ON (o.shodhana_required);

// Example Multi-Hop Repurposing Query (Cypher):
// MATCH (o:Organism)-[:CONTAINS]->(c:Compound)-[m:MODULATES]->(t:ProteinTarget)-[a:ASSOCIATED_WITH]->(d:Disease)
// WHERE a.association_score >= 0.65
// OPTIONAL MATCH (f:Formulation)-[:USES_ORGANISM]->(o)
// RETURN o.scientific_name AS organism,
//        o.sanskrit_name AS sanskrit_name,
//        collect(DISTINCT f.tradition) AS traditions,
//        c.preferred_name AS active_compound,
//        c.inchikey AS inchikey,
//        m.action_type AS action,
//        t.gene_symbol AS gene_symbol,
//        t.target_name AS protein_target,
//        d.disease_name AS candidate_indication,
//        a.association_score AS score
// ORDER BY a.association_score DESC;
