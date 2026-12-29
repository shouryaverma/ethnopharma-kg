/* EthnoPharma Knowledge Graph Browser WebAssembly SQLite Engine (Static GitHub Pages Mode) */

(function () {
  const SQL_JS_CDN = "https://cdn.jsdelivr.net/npm/sql.js@1.11.0/dist/";
  const DB_RELATIVE_PATH =
    document.querySelector('meta[name="ethnopharma-db-url"]')?.content || "./data/ethnopharma.db";

  let progressListener = null;

  function emitProgress(msg) {
    if (typeof progressListener === "function") {
      try {
        progressListener(msg);
      } catch (_) {
        // Ignore progress callback error
      }
    }
  }

  function setProgressListener(fn) {
    progressListener = fn;
  }

  const FORBIDDEN_SQL = /\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|ATTACH|DETACH|PRAGMA|VACUUM|REINDEX|EXEC|EXECUTE|LOAD_EXTENSION)\b|\bREPLACE\s+INTO\b/i;

  const STOP_WORDS = new Set([
    "what", "which", "how", "when", "where", "does", "for", "the", "and", "with", "from", "that",
    "this", "these", "those", "can", "used", "use", "about", "tell", "me", "find", "show", "all",
    "list", "give", "are", "its", "their", "active", "compound", "compounds", "herb", "herbs",
    "plant", "plants", "tradition", "traditions", "traditional", "medicine", "help", "ease",
    "treat", "treatment", "remedy", "remedies", "ayurvedic", "ayurveda", "in", "of", "to", "is",
    "require", "requires", "required", "need", "needs", "safety", "warning", "warnings",
    "detox", "detoxification", "purify", "purification", "purified", "processing", "method",
  ]);

  let dbPromise = null;

  function loadScript(src) {
    return new Promise((resolve, reject) => {
      if (window.initSqlJs) {
        resolve();
        return;
      }
      const script = document.createElement("script");
      script.src = src;
      script.async = true;
      script.onload = resolve;
      script.onerror = () => reject(new Error("Failed to load browser SQLite WebAssembly runtime."));
      document.head.appendChild(script);
    });
  }

  async function fetchDatabaseBytes(url) {
    emitProgress("Downloading Knowledge Graph database...");
    const resp = await fetch(url);
    if (!resp.ok) {
      throw new Error(`Unable to fetch static Knowledge Graph database (${resp.status}).`);
    }
    const contentLength = Number(resp.headers.get("content-length") || 0);
    if (!resp.body || !contentLength) {
      const buf = await resp.arrayBuffer();
      return new Uint8Array(buf);
    }
    const reader = resp.body.getReader();
    const chunks = [];
    let received = 0;
    let lastPct = -1;
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      chunks.push(value);
      received += value.length;
      const pct = Math.min(100, Math.round((received / contentLength) * 100));
      if (pct !== lastPct && (pct === 100 || pct - lastPct >= 5)) {
        lastPct = pct;
        emitProgress(`Downloading Knowledge Graph database (${pct}%)...`);
      }
    }
    const merged = new Uint8Array(received);
    let offset = 0;
    for (const chunk of chunks) {
      merged.set(chunk, offset);
      offset += chunk.length;
    }
    return merged;
  }

  async function getDb() {
    if (!dbPromise) {
      dbPromise = (async () => {
        emitProgress("Loading browser SQLite WebAssembly runtime...");
        await loadScript(`${SQL_JS_CDN}sql-wasm.js`);
        const SQL = await window.initSqlJs({
          locateFile: (file) => `${SQL_JS_CDN}${file}`,
        });
        const bytes = await fetchDatabaseBytes(DB_RELATIVE_PATH);
        emitProgress("Opening in-browser Knowledge Graph and building search index...");
        return new SQL.Database(bytes);
      })();
    }
    return dbPromise;
  }

  function queryAll(db, sql, params = []) {
    const stmt = db.prepare(sql);
    const rows = [];
    try {
      if (params.length) stmt.bind(params);
      while (stmt.step()) {
        rows.push(stmt.getAsObject());
      }
    } finally {
      stmt.free();
    }
    return rows;
  }

  function queryOne(db, sql, params = []) {
    const rows = queryAll(db, sql, params);
    return rows.length ? rows[0] : null;
  }

  function boundedLevenshtein(a, b, maxDist = 2) {
    if (Math.abs(a.length - b.length) > maxDist) return maxDist + 1;
    if (a === b) return 0;
    let prev = new Array(b.length + 1);
    for (let j = 0; j <= b.length; j += 1) prev[j] = j;
    for (let i = 1; i <= a.length; i += 1) {
      const curr = new Array(b.length + 1);
      curr[0] = i;
      let rowMin = i;
      for (let j = 1; j <= b.length; j += 1) {
        const cost = a[i - 1] === b[j - 1] ? 0 : 1;
        const val = Math.min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost);
        curr[j] = val;
        if (val < rowMin) rowMin = val;
      }
      if (rowMin > maxDist) return maxDist + 1;
      prev = curr;
    }
    return prev[b.length];
  }

  const PRIMARY_MATCH_FIELDS = new Set([
    "formulation_name", "name", "scientific_name", "organism", "sanskrit_name",
    "vernacular_names", "translations", "disease_name", "modern_symptom_mapping",
    "traditional_indication", "diseases_and_indications", "functions_by_tradition",
    "active_compounds", "active_compound", "compound_name", "preferred_name",
    "gene_symbol", "target_name", "tradition", "traditions", "therapeutic_class",
  ]);
  const WARNING_ONLY_FIELDS = new Set(["toxicity_and_contraindications", "cyp_interactions", "bioavailability_notes"]);

  function rankRowsByTokensWithMatches(rows, tokens, limit = 30, allowFuzzy = true) {
    if (!tokens.length) return { rows: rows.slice(0, limit), fuzzyCorrections: {} };
    const scored = [];
    const fuzzyCorrections = {};

    const matchInBlob = (t, blob, cache) => {
      if (!blob) return [0, null];
      if (blob.includes(t)) return [2, null];
      if (allowFuzzy && t.length >= 5 && /^[a-z]+$/.test(t)) {
        if (!cache.words) {
          cache.words = Array.from(new Set(blob.match(/[a-z]{4,}/g) || []));
        }
        const maxD = t.length >= 8 ? 2 : 1;
        const prefixLen = t.length >= 7 ? 3 : 2;
        const pref = t.slice(0, prefixLen);
        let bestW = null;
        let bestD = maxD + 1;
        for (const w of cache.words) {
          if (!w.startsWith(pref)) continue;
          const d = boundedLevenshtein(t, w, maxD);
          if (d < bestD) {
            bestD = d;
            bestW = w;
            if (d === 1) break;
          }
        }
        if (bestW) return [1, bestW];
      }
      return [0, null];
    };

    for (const r of rows) {
      const pParts = [];
      const sParts = [];
      const wParts = [];
      for (const [k, v] of Object.entries(r)) {
        if (v === null || v === undefined) continue;
        const str = typeof v === "object" ? JSON.stringify(v) : String(v);
        if (PRIMARY_MATCH_FIELDS.has(k)) pParts.push(str);
        else if (WARNING_ONLY_FIELDS.has(k)) wParts.push(str);
        else sParts.push(str);
      }
      const primaryBlob = pParts.join(" ").toLowerCase();
      const secondaryBlob = sParts.join(" ").toLowerCase();
      const warningBlob = wParts.join(" ").toLowerCase();

      const pCache = { words: null };
      const sCache = { words: null };
      const wCache = { words: null };
      let score = 0;
      let matchedTokens = 0;
      let primaryHits = 0;

      for (const t of tokens) {
        const [hp, cp] = matchInBlob(t, primaryBlob, pCache);
        if (hp) {
          score += hp === 2 ? 10 : 7;
          matchedTokens += 1;
          primaryHits += 1;
          if (cp && !fuzzyCorrections[t]) fuzzyCorrections[t] = cp;
          continue;
        }
        const [hs, cs] = matchInBlob(t, secondaryBlob, sCache);
        if (hs) {
          score += hs === 2 ? 4 : 2;
          matchedTokens += 1;
          if (cs && !fuzzyCorrections[t]) fuzzyCorrections[t] = cs;
          continue;
        }
        const [hw, cw] = matchInBlob(t, warningBlob, wCache);
        if (hw) {
          score += 1;
          matchedTokens += 1;
          if (cw && !fuzzyCorrections[t]) fuzzyCorrections[t] = cw;
        }
      }
      if (matchedTokens > 0) scored.push([matchedTokens, score + primaryHits * 3, r]);
    }
    scored.sort((a, b) => (b[0] - a[0]) || (b[1] - a[1]));
    return { rows: scored.slice(0, limit).map((item) => item[2]), fuzzyCorrections };
  }

  function rankRowsByTokens(rows, tokens, limit = 30) {
    return rankRowsByTokensWithMatches(rows, tokens, limit, true).rows;
  }

  function projectRemedyRows(rows) {
    return rows.map((r) => {
      const mod = String(r.modern_symptom_mapping || "").trim();
      const trad = String(r.traditional_indication || "").trim();
      const treats =
        mod && trad && mod.toLowerCase() !== trad.toLowerCase()
          ? `${mod} | Traditional: ${trad}`
          : mod || trad || "Not listed";
      return {
        organism_id: r.organism_id,
        formulation_name: r.formulation_name || r.name,
        scientific_name: r.scientific_name,
        tradition: r.tradition,
        diseases_and_indications: treats,
        active_compounds: r.active_compounds,
        safety_severity: r.safety_severity,
        evidence_tier: r.evidence_tier,
      };
    });
  }

  function projectRepurposingRows(rows) {
    return rows.map((r) => ({
      organism_id: r.organism_id,
      inchikey: r.inchikey,
      disease_name: r.disease_name,
      organism: r.organism,
      active_compound: r.active_compound,
      gene_symbol: r.gene_symbol,
      association_score: r.association_score,
      traditions: r.traditions,
      repurposing_rationale: r.repurposing_rationale,
    }));
  }

  function projectDravyagunaRows(rows) {
    return rows.map((r) => ({
      organism_id: r.organism_id,
      sanskrit_name: r.sanskrit_name,
      scientific_name: r.scientific_name,
      therapeutic_class: r.therapeutic_class,
      dosha_karma: r.dosha_karma,
      virya: r.virya,
      active_compounds: r.primary_compounds,
      shodhana_required: r.shodhana_required ? "Mandatory Shodhana" : "Standard",
    }));
  }

  async function getStats() {
    const db = await getDb();
    const counts = {};
    const tables = [
      "organisms", "vernacular_names", "ayurveda_dravyaguna", "compounds",
      "organism_compounds", "formulations", "protein_targets", "compound_targets",
      "diseases", "target_diseases", "sources",
    ];
    for (const tbl of tables) {
      const row = queryOne(db, `SELECT COUNT(*) AS cnt FROM ${tbl}`);
      counts[tbl] = row ? row.cnt : 0;
    }
    const crossRow = queryOne(db, "SELECT COUNT(*) AS cnt FROM v_cross_tradition_compounds");
    counts.cross_tradition_compounds = crossRow ? crossRow.cnt : 0;
    const ccRow = queryOne(db, "SELECT COUNT(*) AS cnt FROM v_cross_cultural_organisms");
    counts.cross_cultural_organisms = ccRow ? ccRow.cnt : 0;

    const tradRows = queryAll(
      db,
      "SELECT tradition, COUNT(*) AS cnt FROM formulations GROUP BY tradition ORDER BY cnt DESC, tradition"
    );
    counts.traditions = tradRows.map((r) => r.tradition);
    counts.tradition_counts = {};
    for (const r of tradRows) counts.tradition_counts[r.tradition] = r.cnt;

    counts.kingdom_counts = {};
    for (const r of queryAll(db, "SELECT kingdom, COUNT(*) AS cnt FROM organisms GROUP BY kingdom")) {
      counts.kingdom_counts[r.kingdom] = r.cnt;
    }
    counts.safety_counts = {};
    for (const r of queryAll(db, "SELECT safety_severity, COUNT(*) AS cnt FROM formulations GROUP BY safety_severity")) {
      counts.safety_counts[r.safety_severity] = r.cnt;
    }
    return counts;
  }

  async function getRemedies(paramsObj) {
    const db = await getDb();
    const qClean = (paramsObj.q || "").trim();
    const tradition = paramsObj.tradition || "all";
    const safety = paramsObj.safety || "all";
    const kingdom = paramsObj.kingdom || "all";
    const shodhanaOnly = paramsObj.shodhana_only === "true" || paramsObj.shodhana_only === true;
    const limit = Number(paramsObj.limit || 250);

    let sql = `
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
    `;
    const params = [];
    if (qClean) {
      const q = `%${qClean}%`;
      sql += `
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
      `;
      params.push(...Array(15).fill(q));
    }
    if (tradition && tradition.toLowerCase() !== "all") {
      sql += " AND LOWER(f.tradition) = LOWER(?)";
      params.push(tradition.trim());
    }
    if (safety && safety.toLowerCase() !== "all") {
      sql += " AND LOWER(f.safety_severity) = LOWER(?)";
      params.push(safety.trim());
    }
    if (kingdom && kingdom.toLowerCase() !== "all") {
      sql += " AND LOWER(o.kingdom) = LOWER(?)";
      params.push(kingdom.trim());
    }
    if (shodhanaOnly) {
      sql += " AND (COALESCE(dg.shodhana_required, 0) = 1 OR f.safety_severity = 'critical_toxic_raw' OR LOWER(COALESCE(f.processing_required, '')) LIKE '%shodhana%')";
    }
    sql += " ORDER BY CASE WHEN f.tradition = 'Ayurveda' THEN 0 ELSE 1 END, f.tradition, o.scientific_name LIMIT ?";
    params.push(limit);

    const results = queryAll(db, sql, params);
    return { count: results.length, results };
  }

  async function getAyurveda(paramsObj) {
    const db = await getDb();
    const qClean = (paramsObj.q || "").trim();
    const therapeuticClass = paramsObj.therapeutic_class || "all";
    const virya = paramsObj.virya || "all";
    const dosha = paramsObj.dosha || "all";
    const shodhanaOnly = paramsObj.shodhana_only === "true" || paramsObj.shodhana_only === true;
    const limit = Number(paramsObj.limit || 250);

    let sql = `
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
    `;
    const params = [];
    if (qClean) {
      const q = `%${qClean}%`;
      sql += `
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
      `;
      params.push(...Array(10).fill(q));
    }
    if (therapeuticClass && therapeuticClass.toLowerCase() !== "all") {
      sql += " AND LOWER(COALESCE(dg.therapeutic_class, '')) LIKE LOWER(?)";
      params.push(`%${therapeuticClass.trim()}%`);
    }
    if (virya && virya.toLowerCase() !== "all") {
      sql += " AND LOWER(COALESCE(dg.virya, '')) LIKE LOWER(?)";
      params.push(`%${virya.trim()}%`);
    }
    if (dosha && dosha.toLowerCase() !== "all") {
      sql += " AND LOWER(COALESCE(dg.dosha_karma, '')) LIKE LOWER(?)";
      params.push(`%${dosha.trim()}%`);
    }
    if (shodhanaOnly) {
      sql += " AND dg.shodhana_required = 1";
    }
    sql += " ORDER BY dg.shodhana_required DESC, dg.sanskrit_name LIMIT ?";
    params.push(limit);

    const rankMap = { 4: "critical_toxic_raw", 3: "high", 2: "moderate", 1: "low" };
    const results = queryAll(db, sql, params).map((r) => {
      const copy = { ...r, max_safety_severity: rankMap[r.max_safety_rank] || "low" };
      delete copy.max_safety_rank;
      return copy;
    });
    return { count: results.length, results };
  }

  async function getCrossCultural(paramsObj) {
    const db = await getDb();
    const qClean = (paramsObj.q || "").trim();
    const minTraditions = Number(paramsObj.min_traditions || 2);
    const limit = Number(paramsObj.limit || 120);

    let sql = `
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
    `;
    const params = [];
    if (qClean) {
      const q = `%${qClean}%`;
      sql += `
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
      `;
      params.push(...Array(10).fill(q));
    }
    sql += `
      GROUP BY o.organism_id, o.scientific_name, o.kingdom, o.family, o.conservation_status, o.description
      HAVING COUNT(DISTINCT f.tradition) >= ?
      ORDER BY tradition_count DESC, o.scientific_name
      LIMIT ?
    `;
    params.push(minTraditions, limit);

    const baseRows = queryAll(db, sql, params);

    const results = baseRows.map((row) => {
      const oid = row.organism_id;
      const translations = queryAll(
        db,
        "SELECT tradition, language, vernacular_name, transliteration FROM vernacular_names WHERE organism_id = ? ORDER BY tradition, language, vernacular_name",
        [oid]
      );
      const uses = queryAll(
        db,
        `
        SELECT f.formulation_id, f.tradition, f.name AS formulation_name,
               f.part_used, f.preparation_method, f.processing_required,
               f.vehicle_anupana, f.route, f.traditional_indication,
               f.modern_symptom_mapping, f.safety_severity, f.evidence_tier,
               s.title AS source_title
        FROM formulations f
        JOIN sources s ON s.source_id = f.source_id
        WHERE f.organism_id = ?
        ORDER BY CASE WHEN f.tradition = 'Ayurveda' THEN 0 ELSE 1 END, f.tradition, f.name
        `,
        [oid]
      );
      const primaryCompounds = queryAll(
        db,
        `
        SELECT c.inchikey, c.preferred_name, c.chembl_id, c.max_clinical_phase,
               (SELECT COUNT(DISTINCT ct.target_id) FROM compound_targets ct WHERE ct.inchikey = c.inchikey) AS target_count
        FROM organism_compounds oc
        JOIN compounds c ON c.inchikey = oc.inchikey
        WHERE oc.organism_id = ? AND oc.is_primary_active = 1
        GROUP BY c.inchikey
        ORDER BY target_count DESC, c.max_clinical_phase DESC, c.preferred_name
        `,
        [oid]
      );
      return {
        ...row,
        vernacular_translations: translations,
        tradition_uses: uses,
        primary_compounds: primaryCompounds,
      };
    });
    return { count: results.length, results };
  }

  async function getCrossTradition(paramsObj) {
    const db = await getDb();
    const q = `%${(paramsObj.q || "").trim()}%`;
    const minTraditions = Number(paramsObj.min_traditions || 2);
    const primaryOnly = paramsObj.primary_only === "true" || paramsObj.primary_only === true;
    const limit = Number(paramsObj.limit || 250);
    const primaryClause = primaryOnly ? "AND oc.is_primary_active = 1" : "";

    const results = queryAll(
      db,
      `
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
      ${primaryClause}
      GROUP BY c.inchikey, c.preferred_name, c.chembl_id, c.pubchem_cid,
               c.molecular_formula, c.molecular_weight, c.chemical_class, c.max_clinical_phase
      HAVING COUNT(DISTINCT f.tradition) >= ?
      ORDER BY MAX(oc.is_primary_active) DESC, tradition_count DESC, target_count DESC, c.max_clinical_phase DESC, c.preferred_name
      LIMIT ?
      `,
      [q, q, q, q, q, q, q, minTraditions, limit]
    );
    return { count: results.length, results };
  }

  async function getRepurposing(paramsObj) {
    const db = await getDb();
    const q = `%${(paramsObj.q || "").trim()}%`;
    const minScore = Number(paramsObj.min_score ?? 0.5);
    const primaryOnly = paramsObj.primary_only === "true" || paramsObj.primary_only === true;
    const limit = Number(paramsObj.limit || 250);
    const primaryClause = primaryOnly ? "AND oc.is_primary_active = 1" : "";

    const results = queryAll(
      db,
      `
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
        ${primaryClause}
      GROUP BY d.disease_id, pt.target_id, c.inchikey, o.organism_id
      ORDER BY MAX(oc.is_primary_active) DESC, MAX(td.association_score) DESC, c.preferred_name
      LIMIT ?
      `,
      [minScore, q, q, q, q, q, q, q, limit]
    );
    return { count: results.length, results };
  }

  async function getCompound(identifier) {
    const db = await getDb();
    const key = String(identifier || "").trim();
    const comp = queryOne(
      db,
      `
      SELECT * FROM compounds
      WHERE UPPER(inchikey) = UPPER(?)
         OR LOWER(preferred_name) = LOWER(?)
         OR UPPER(COALESCE(chembl_id, '')) = UPPER(?)
      LIMIT 1
      `,
      [key, key, key]
    );
    if (!comp) return null;
    const ik = comp.inchikey;
    const organisms = queryAll(
      db,
      `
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
      `,
      [ik]
    );
    const formulations = queryAll(
      db,
      `
      SELECT DISTINCT f.formulation_id, f.name, f.tradition, o.scientific_name,
             f.preparation_method, f.processing_required, f.vehicle_anupana,
             f.safety_severity, f.evidence_tier
      FROM organism_compounds oc
      JOIN organisms o ON o.organism_id = oc.organism_id
      JOIN formulations f ON f.organism_id = o.organism_id
      WHERE oc.inchikey = ?
      ORDER BY f.tradition, f.name
      LIMIT 30
      `,
      [ik]
    );
    const targets = queryAll(
      db,
      `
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
      `,
      [ik]
    );
    return { compound: comp, organisms, formulations, targets_and_repurposing: targets };
  }

  async function getOrganism(identifier) {
    const db = await getDb();
    const key = String(identifier || "").trim();
    if (!key) return null;
    let org = queryOne(
      db,
      `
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
      `,
      [key, key, `${key} (%`, key, key]
    );
    if (!org) {
      org = queryOne(
        db,
        `
        SELECT o.* FROM organisms o
        JOIN vernacular_names vn ON vn.organism_id = o.organism_id
        WHERE LOWER(vn.vernacular_name) = LOWER(?)
           OR LOWER(COALESCE(vn.transliteration, '')) = LOWER(?)
        LIMIT 1
        `,
        [key, key]
      );
    }
    if (!org) return null;
    const oid = org.organism_id;
    let nativeRegions = [];
    try {
      nativeRegions = JSON.parse(org.native_regions || "[]");
    } catch (_) {
      nativeRegions = [];
    }
    const dg = queryOne(
      db,
      "SELECT dg.*, s.title AS source_title FROM ayurveda_dravyaguna dg JOIN sources s ON s.source_id = dg.source_id WHERE dg.organism_id = ?",
      [oid]
    );
    const vernacularNames = queryAll(
      db,
      "SELECT tradition, language, vernacular_name, transliteration FROM vernacular_names WHERE organism_id = ? ORDER BY tradition, language",
      [oid]
    );
    const formulations = queryAll(
      db,
      "SELECT f.*, s.title AS source_title, s.url_or_doi AS source_ref FROM formulations f JOIN sources s ON s.source_id = f.source_id WHERE f.organism_id = ? ORDER BY f.tradition, f.name",
      [oid]
    );
    const compounds = queryAll(
      db,
      `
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
      `,
      [oid]
    );
    return {
      organism: { ...org, native_regions: nativeRegions },
      ayurveda_dravyaguna: dg,
      vernacular_names: vernacularNames,
      formulations,
      compounds,
    };
  }

  async function runReadOnlySql(sql) {
    let cleaned = String(sql || "").trim();
    if (cleaned.endsWith(";")) cleaned = cleaned.slice(0, -1).trim();
    if (!cleaned) throw new Error("Empty database query.");
    if (cleaned.includes(";") || cleaned.includes("--") || cleaned.includes("/*")) {
      throw new Error("Stacked statements and comments are prohibited in sandboxed queries.");
    }
    if (!/^(SELECT|WITH)\b/i.test(cleaned)) {
      throw new Error("Only SELECT (or WITH ... SELECT) read-only queries are permitted.");
    }
    if (FORBIDDEN_SQL.test(cleaned)) {
      throw new Error("Query contains forbidden mutating or administrative keywords.");
    }
    const db = await getDb();
    const rows = queryAll(db, cleaned).slice(0, 200);
    return { count: rows.length, rows };
  }

  async function runDeterministicAsk(question) {
    const qLower = String(question || "").toLowerCase();
    const tokens = (qLower.match(/[a-zA-Z0-9\-\u0900-\u097F\u4e00-\u9fff]+/g) || []).filter(
      (t) => t.length > 1 && !STOP_WORDS.has(t)
    );

    if (/(shodhana|purif|visha|upavisha|critical_toxic_raw|toxic raw)/.test(qLower)) {
      const { results } = await getRemedies({ shodhana_only: true, limit: 100 });
      const extra = tokens.filter((t) => !["shodhana", "toxic", "raw", "visha", "upavisha"].includes(t));
      const ranked = rankRowsByTokens(results, extra, 30);
      const rows = projectRemedyRows(ranked.length ? ranked : results.slice(0, 30));
      return {
        mode: "deterministic_db_only",
        executed_sql: "PREVALIDATED: search_remedies(shodhana_only=True)",
        row_count: rows.length,
        rows,
        answer: `Found ${rows.length} verified formulations requiring classical Shodhana detoxification or strict processing rules.`,
      };
    }

    if (/(translat|called|also known|other name|same plant|same herb|different name|different function|cross-cultural|cross cultural|concordance|compare)/.test(qLower)) {
      const { results } = await getCrossCultural({ q: "", min_traditions: 2, limit: 250 });
      const filterTokens = tokens.filter(
        (t) => !["translate", "translation", "translations", "called", "known", "same", "different", "name", "names", "function", "functions", "cross", "cultural", "concordance", "compare"].includes(t)
      );
      const { rows: matched, fuzzyCorrections } = rankRowsByTokensWithMatches(results, filterTokens, 25);
      const picked = matched.length ? matched : results.slice(0, 25);
      const rows = picked.map((r) => ({
        organism_id: r.organism_id,
        scientific_name: r.scientific_name,
        tradition_count: r.tradition_count,
        traditions: r.traditions,
        translations: (r.vernacular_translations || []).map((v) => `${v.vernacular_name} (${v.language}, ${v.tradition})`).join("; "),
        functions_by_tradition: (r.tradition_uses || []).map((u) => `${u.tradition}: ${u.traditional_indication}`).join(" | "),
      }));
      return {
        mode: "deterministic_db_only",
        executed_sql: "PREVALIDATED: find_cross_cultural_organisms()",
        row_count: rows.length,
        rows,
        fuzzy_corrections: fuzzyCorrections,
        answer: `Found ${rows.length} organisms cross-referenced across multiple medical traditions with multilingual translations and comparative therapeutic functions.`,
      };
    }

    if (/(cross|shared|both|overlap|multiple tradition)/.test(qLower)) {
      const primaryOnly = !qLower.includes("lotus") && !qLower.includes("all");
      const { results } = await getCrossTradition({ primary_only: primaryOnly, limit: 250 });
      const filterTokens = tokens.filter((t) => !["cross", "shared", "both", "overlap", "multiple"].includes(t));
      const { rows: matched, fuzzyCorrections } = rankRowsByTokensWithMatches(results, filterTokens, 30);
      const rows = matched.length ? matched : results.slice(0, 30);
      return {
        mode: "deterministic_db_only",
        executed_sql: `PREVALIDATED: find_cross_tradition_compounds(primary_only=${primaryOnly})`,
        row_count: rows.length,
        rows,
        fuzzy_corrections: fuzzyCorrections,
        answer: `Found ${rows.length} canonical molecules unified by Standard International Chemical Identifier Key shared independently across multiple traditional medical systems.`,
      };
    }

    if (/(dravyaguna|rasa|virya|vipaka|dosha|vata|pitta|kapha|rasayana|medhya)/.test(qLower)) {
      const { results } = await getAyurveda({ limit: 200 });
      const { rows: matched, fuzzyCorrections } = rankRowsByTokensWithMatches(results, tokens, 30);
      const rows = projectDravyagunaRows(matched.length ? matched : results.slice(0, 30));
      return {
        mode: "deterministic_db_only",
        executed_sql: "PREVALIDATED: list_ayurveda_materia_medica()",
        row_count: rows.length,
        rows,
        fuzzy_corrections: fuzzyCorrections,
        answer: `Retrieved ${rows.length} Ayurvedic Dravyaguna monographs with pharmacopoeial references.`,
      };
    }

    if (/(repurpos|target|mechanism|gene|pathway|clinical|protein)/.test(qLower)) {
      const { results } = await getRepurposing({ min_score: 0.4, limit: 500 });
      const filterTokens = tokens.filter((t) => !["repurpos", "repurposing", "target", "targets", "mechanism", "pathway", "protein", "disease", "or"].includes(t));
      const { rows: matched, fuzzyCorrections } = rankRowsByTokensWithMatches(results, filterTokens, 30);
      const rows = projectRepurposingRows(matched.length ? matched : results.slice(0, 30));
      return {
        mode: "deterministic_db_only",
        executed_sql: "PREVALIDATED: find_repurposing_candidates()",
        row_count: rows.length,
        rows,
        fuzzy_corrections: fuzzyCorrections,
        answer: `Retrieved ${rows.length} target-validated repurposing pathways linking traditional remedies to modern diseases.`,
      };
    }

    const traditions = [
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
    ];
    let tradFilter = "all";
    for (const t of traditions) {
      if (qLower.includes(t.toLowerCase())) {
        tradFilter = t;
        break;
      }
    }
    if (tradFilter === "all") {
      if (/(maori|māori|rongoa|rongoā|new zealand)/.test(qLower)) tradFilter = "Māori Traditional Medicine (Rongoā Māori)";
      else if (/(aboriginal|australian|bush medicine)/.test(qLower)) tradFilter = "Australian Aboriginal Traditional Medicine";
      else if (/(oceania|pacific|hawaiian|polynesian)/.test(qLower)) tradFilter = "Oceania and Pacific Island Traditional Medicine";
    }

    const { results: remCandidates } = await getRemedies({ tradition: tradFilter, limit: 1500 });
    const { rows: remMatched, fuzzyCorrections: fuzzyRem } = rankRowsByTokensWithMatches(remCandidates, tokens, 30);

    const { results: repCandidates } = await getRepurposing({ min_score: 0.4, limit: 500 });
    const { rows: repMatched, fuzzyCorrections: fuzzyRep } = rankRowsByTokensWithMatches(repCandidates, tokens, 30);

    const fuzzyCorrections = { ...fuzzyRep, ...fuzzyRem };
    const suggestedTerms = tokens.map((t) => fuzzyCorrections[t] || t);
    const suggestedSearch = suggestedTerms.length ? suggestedTerms.join(" ") : String(question || "").trim();
    const fuzzyPairs = Object.entries(fuzzyCorrections).map(([k, v]) => `'${k}' matched '${v}'`);
    const fuzzyNote = fuzzyPairs.length ? ` (Fuzzy spelling match applied: ${fuzzyPairs.join(", ")}.)` : "";

    if (remMatched.length) {
      const rows = projectRemedyRows(remMatched);
      const repNote = repMatched.length
        ? ` Also found ${repMatched.length} target-disease repurposing pathway${repMatched.length === 1 ? "" : "s"} in Open Targets for '${suggestedSearch}'.`
        : "";
      return {
        mode: "deterministic_db_only",
        executed_sql: "PREVALIDATED: search_remedies() [browser SQLite full multi-token and typo-tolerant match]",
        row_count: rows.length,
        rows,
        suggested_search: suggestedSearch,
        related_repurposing_count: repMatched.length,
        fuzzy_corrections: fuzzyCorrections,
        answer: `Retrieved ${rows.length} verified formulation record${rows.length === 1 ? "" : "s"} matching '${suggestedSearch}', showing diseases and indications treated, active molecules, and safety ratings.${fuzzyNote}${repNote} Click any formulation, organism, molecule, or tradition below to open its full dossier.`,
      };
    }

    if (repMatched.length) {
      const rows = projectRepurposingRows(repMatched);
      return {
        mode: "deterministic_db_only",
        executed_sql: "PREVALIDATED: find_repurposing_candidates() [browser SQLite multi-token and typo-tolerant match]",
        row_count: rows.length,
        rows,
        suggested_search: suggestedSearch,
        related_repurposing_count: rows.length,
        fuzzy_corrections: fuzzyCorrections,
        answer: `Retrieved ${rows.length} target-disease repurposing pathway${rows.length === 1 ? "" : "s"} matching '${suggestedSearch}'.${fuzzyNote} Click any disease, organism, or active compound below to inspect its full details.`,
      };
    }

    return {
      mode: "deterministic_db_only",
      executed_sql: "PREVALIDATED: search_remedies() + find_repurposing_candidates() [0 matches]",
      row_count: 0,
      rows: [],
      suggested_search: suggestedSearch,
      related_repurposing_count: 0,
      fuzzy_corrections: {},
      answer: `No verified formulation or disease repurposing records matched '${String(question || "").trim()}'. Try searching a broader condition (for example diabetes, hypertension, asthma, arthritis, malaria, or insomnia), a botanical name, or a compound name.`,
    };
  }

  function getLlmStatus() {
    return {
      configured: false,
      available: false,
      model: null,
      static_mode: true,
      reason: "Static browser hosting runs entirely in deterministic database mode. Run locally on a GPU to enable Sarvam-M language model synthesis.",
    };
  }

  window.EthnoStaticEngine = {
    setProgressListener,
    getStats,
    getRemedies,
    getAyurveda,
    getCrossCultural,
    getCrossTradition,
    getRepurposing,
    getCompound,
    getOrganism,
    runReadOnlySql,
    runDeterministicAsk,
    getLlmStatus,
  };
})();
