/* EthnoPharma Knowledge Graph Modern Web Explorer */

const VIEW_METADATA = {
  remedies: {
    title: "Classical Formulations",
    subtitle: "Explore provenance-backed preparations across twelve global medical traditions, linked to canonical molecules, preparation protocols, and safety rules.",
  },
  ayurveda: {
    title: "Ayurveda Materia Medica (Dravyaguna Vijnana)",
    subtitle: "Classical monographs mapped to Rasa (taste), Guna (qualities), Virya (potency), Vipaka (post-digestive effect), Dosha action, pharmacopoeial volumes, and mandatory Shodhana purification rules.",
  },
  concordance: {
    title: "Cross-Cultural Translation and Function Concordance",
    subtitle: "Search any species by its local name in Sanskrit, Hindi, Mandarin, Pinyin, Zulu, Yoruba, Māori, Hawaiian, Quechua, Urdu, Tibetan, Japanese, or English to compare translated names and divergent therapeutic uses.",
  },
  cross: {
    title: "Cross-Tradition Unified Molecules",
    subtitle: "Exact chemical structures unified by 27-character Standard International Chemical Identifier Key independently used across two or more medical traditions.",
  },
  repurposing: {
    title: "Multi-Hop Drug Repurposing Engine",
    subtitle: "Deterministic pathways linking traditional organisms and canonical molecules to validated protein targets and modern disease associations from ChEMBL and Open Targets.",
  },
  lab: {
    title: "Grounded Query and Database Sandbox",
    subtitle: "Ask natural-language ethnopharmacology questions or execute read-only database queries protected by a three-second timeout and mutation blocklist.",
  },
};

const state = {
  activeTab: "remedies",
  loadedTabs: new Set(),
  selectedTradition: "all",
  selectedKingdom: "all",
  selectedAyurClass: "all",
  selectedAyurVirya: "all",
  drawerHistory: [],
  currentDrawerEntry: null,
  askAbortController: null,
  llmAvailable: false,
  staticMode: document.querySelector('meta[name="ethnopharma-mode"]')?.content === "static",
  remedyIndex: null,
  remedyLoadPromise: null,
  remedySearchSeq: 0,
  ayurIndex: null,
  ayurLoadPromise: null,
  progressiveRenderers: {},
};

const INITIAL_BATCH_SIZE = 8;
const SCROLL_BATCH_SIZE = 12;
const _domTemplate = document.createElement("template");

function createCardNode(html) {
  _domTemplate.innerHTML = html.trim();
  return _domTemplate.content.firstElementChild;
}

function getCachedCardNode(idx, rowIdx, renderHtmlFn) {
  let node = idx.nodeCache[rowIdx];
  if (!node) {
    node = createCardNode(renderHtmlFn(idx.rows[rowIdx]));
    idx.nodeCache[rowIdx] = node;
  }
  return node;
}

function renderLoadingHtml(title, subtitle = "") {
  return `
    <div class="loading-card" role="status" aria-live="polite">
      <div class="spinner" aria-hidden="true"></div>
      <div class="loading-title">${esc(title)}</div>
      ${subtitle ? `<div class="loading-sub">${esc(subtitle)}</div>` : ""}
    </div>
  `;
}

function mountProgressiveList(containerId, items, renderItem, emptyHtml) {
  const el = document.getElementById(containerId);
  const existing = state.progressiveRenderers[containerId];
  if (existing && existing.observer) {
    existing.observer.disconnect();
  }
  if (existing && existing.rafId) {
    cancelAnimationFrame(existing.rafId);
  }
  const existingBar = document.getElementById(`${containerId}-more`);
  if (existingBar) existingBar.remove();

  if (!items || !items.length) {
    el.innerHTML = emptyHtml;
    state.progressiveRenderers[containerId] = null;
    return;
  }

  let renderedCount = 0;
  const total = items.length;
  const ctrl = { observer: null, rafId: 0 };

  const moreBar = document.createElement("div");
  moreBar.id = `${containerId}-more`;
  moreBar.className = "load-more-bar hidden";

  const appendBatch = (batchCount, replaceExisting = false) => {
    if (renderedCount >= total) return;
    const end = Math.min(total, renderedCount + batchCount);
    const frag = document.createDocumentFragment();
    let htmlBuffer = "";

    for (let i = renderedCount; i < end; i += 1) {
      const rendered = renderItem(items[i], i);
      if (rendered instanceof Node) {
        frag.appendChild(rendered);
      } else {
        htmlBuffer += rendered;
      }
    }

    if (htmlBuffer) {
      _domTemplate.innerHTML = htmlBuffer;
      frag.appendChild(_domTemplate.content);
    }

    if (replaceExisting) {
      el.replaceChildren(frag);
    } else {
      el.appendChild(frag);
    }
    renderedCount = end;

    if (renderedCount >= total) {
      moreBar.classList.add("hidden");
      if (ctrl.observer) ctrl.observer.disconnect();
    } else {
      const remaining = total - renderedCount;
      moreBar.classList.remove("hidden");
      moreBar.innerHTML = `
        <span>Showing ${renderedCount} of ${total}</span>
        <button type="button" class="btn-ghost btn-compact" data-more-next>Load Next ${Math.min(SCROLL_BATCH_SIZE, remaining)}</button>
        <button type="button" class="btn-ghost btn-compact" data-more-all>Show All ${total}</button>
      `;
    }
  };

  moreBar.addEventListener("click", (e) => {
    if (e.target.closest("[data-more-next]")) {
      appendBatch(SCROLL_BATCH_SIZE, false);
    } else if (e.target.closest("[data-more-all]")) {
      appendBatch(total - renderedCount, false);
    }
  });

  el.insertAdjacentElement("afterend", moreBar);
  appendBatch(INITIAL_BATCH_SIZE, true);

  if (renderedCount < total && "IntersectionObserver" in window) {
    ctrl.rafId = requestAnimationFrame(() => {
      ctrl.observer = new IntersectionObserver(
        (entries) => {
          if (entries.some((entry) => entry.isIntersecting)) {
            appendBatch(SCROLL_BATCH_SIZE, false);
          }
        },
        { rootMargin: "320px 0px" }
      );
      ctrl.observer.observe(moreBar);
    });
  }
  state.progressiveRenderers[containerId] = ctrl;
}

const SAFETY_ENUM = { low: 1, moderate: 2, high: 3, critical_toxic_raw: 4 };
const KINGDOM_ENUM = { plant: 1, fungus: 2, mineral: 3, animal: 4 };

function buildRemedyVectorIndex(rows) {
  const n = rows.length;
  const tradMap = new Map();
  let nextTradId = 1;
  const tradCodes = new Uint16Array(n);
  const safetyCodes = new Uint8Array(n);
  const kingdomCodes = new Uint8Array(n);
  const shodhanaFlags = new Uint8Array(n);
  const searchBlobs = new Array(n);
  const nodeCache = new Array(n).fill(null);

  for (let i = 0; i < n; i += 1) {
    const r = rows[i];
    const tKey = String(r.tradition || "").toLowerCase();
    let tid = tradMap.get(tKey);
    if (!tid) {
      tid = nextTradId;
      nextTradId += 1;
      tradMap.set(tKey, tid);
    }
    tradCodes[i] = tid;
    safetyCodes[i] = SAFETY_ENUM[String(r.safety_severity || "").toLowerCase()] || 0;
    kingdomCodes[i] = KINGDOM_ENUM[String(r.kingdom || "").toLowerCase()] || 0;
    const isShodhana =
      Number(r.shodhana_required) === 1 ||
      r.safety_severity === "critical_toxic_raw" ||
      String(r.processing_required || "").toLowerCase().includes("shodhana");
    shodhanaFlags[i] = isShodhana ? 1 : 0;
    searchBlobs[i] = [
      r.formulation_name,
      r.scientific_name,
      r.tradition,
      r.vernacular_names,
      r.sanskrit_name,
      r.ayurveda_class,
      r.dosha_karma,
      r.rasa,
      r.active_compounds,
      r.traditional_indication,
      r.modern_symptom_mapping,
      r.preparation_method,
      r.processing_required,
      r.vehicle_anupana,
    ]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
  }

  return { rows, tradMap, tradCodes, safetyCodes, kingdomCodes, shodhanaFlags, searchBlobs, nodeCache };
}

function buildAyurvedaVectorIndex(rows) {
  const n = rows.length;
  const viryaCodes = new Uint8Array(n);
  const shodhanaFlags = new Uint8Array(n);
  const classLower = new Array(n);
  const doshaLower = new Array(n);
  const searchBlobs = new Array(n);
  const nodeCache = new Array(n).fill(null);

  for (let i = 0; i < n; i += 1) {
    const d = rows[i];
    const vStr = String(d.virya || "").toLowerCase();
    viryaCodes[i] = vStr.includes("ushna") ? 1 : vStr.includes("sheeta") ? 2 : 0;
    shodhanaFlags[i] = Number(d.shodhana_required) === 1 ? 1 : 0;
    classLower[i] = String(d.therapeutic_class || "").toLowerCase();
    doshaLower[i] = String(d.dosha_karma || "").toLowerCase();
    searchBlobs[i] = [
      d.sanskrit_name,
      d.scientific_name,
      d.rasa,
      d.guna,
      d.virya,
      d.vipaka,
      d.dosha_karma,
      d.therapeutic_class,
      d.api_reference,
      d.vernacular_names,
      d.primary_compounds,
      d.description,
    ]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
  }

  return { rows, viryaCodes, shodhanaFlags, classLower, doshaLower, searchBlobs, nodeCache };
}

async function apiGet(path, paramsObj = null) {
  if (state.staticMode && window.EthnoStaticEngine) {
    return routeStaticGet(path, paramsObj || {});
  }
  const qs = paramsObj ? `?${new URLSearchParams(paramsObj)}` : "";
  try {
    const resp = await fetch(`${path}${qs}`);
    if (!resp.ok) {
      if (resp.status === 404 && window.EthnoStaticEngine && !path.startsWith("/api/compound/") && !path.startsWith("/api/organism/")) {
        state.staticMode = true;
        return routeStaticGet(path, paramsObj || {});
      }
      const err = new Error(`Request failed (${resp.status})`);
      err.status = resp.status;
      throw err;
    }
    return await resp.json();
  } catch (err) {
    if (!err.status && window.EthnoStaticEngine) {
      state.staticMode = true;
      return routeStaticGet(path, paramsObj || {});
    }
    throw err;
  }
}

async function routeStaticGet(path, paramsObj) {
  const eng = window.EthnoStaticEngine;
  if (path === "/api/stats") return eng.getStats();
  if (path === "/api/remedies") return eng.getRemedies(paramsObj);
  if (path === "/api/ayurveda") return eng.getAyurveda(paramsObj);
  if (path === "/api/cross-cultural") return eng.getCrossCultural(paramsObj);
  if (path === "/api/cross-tradition") return eng.getCrossTradition(paramsObj);
  if (path === "/api/repurposing") return eng.getRepurposing(paramsObj);
  if (path === "/api/llm/status") return eng.getLlmStatus();
  if (path.startsWith("/api/compound/")) {
    const id = decodeURIComponent(path.slice("/api/compound/".length));
    const res = await eng.getCompound(id);
    if (!res) {
      const err = new Error("Compound not found");
      err.status = 404;
      throw err;
    }
    return res;
  }
  if (path.startsWith("/api/organism/")) {
    const id = decodeURIComponent(path.slice("/api/organism/".length));
    const res = await eng.getOrganism(id);
    if (!res) {
      const err = new Error("Organism not found");
      err.status = 404;
      throw err;
    }
    return res;
  }
  throw new Error(`Unsupported static path: ${path}`);
}

function cleanText(value) {
  if (value === null || value === undefined) return "";
  return String(value).replace(/\u2014/g, "; ");
}

function esc(value) {
  return cleanText(value).replace(/[&<>"']/g, (m) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[m]));
}

function orFallback(value, fallback = "Not specified") {
  const txt = cleanText(value).trim();
  return txt ? esc(txt) : fallback;
}

function debounce(fn, ms = 200) {
  let timer;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), ms);
  };
}

function safetyLabel(sev) {
  const map = {
    low: "Low Risk",
    moderate: "Moderate Risk",
    high: "High Risk",
    critical_toxic_raw: "Critical Toxic Raw: Mandatory Shodhana",
  };
  return map[sev] || cleanText(sev) || "Unspecified";
}

function evidenceLabel(tier) {
  const map = {
    human_clinical: "Human Clinical Evidence",
    approved_mechanism: "Approved Clinical Mechanism",
    in_vivo_animal: "In Vivo Animal Studies",
    in_vitro: "In Vitro Studies",
    phytochemical_isolation: "Phytochemical Isolation",
    ethnobotanical_survey: "Ethnobotanical Survey",
    classical_text: "Classical Textual Record",
  };
  return map[tier] || cleanText(tier) || "Unspecified";
}

function modeLabel(mode) {
  const map = {
    deterministic_db_only: "Deterministic Database Retrieval",
    llm_text_to_sql_grounded: "Grounded Language Model Query",
    llm_hybrid_grounded: "Grounded Language Model Query (Verified Store Retrieval)",
  };
  return map[mode] || cleanText(mode);
}

function viryaBadgeClass(virya) {
  const low = cleanText(virya).toLowerCase();
  if (low.includes("ushna")) return "b-warm";
  if (low.includes("sheeta")) return "b-cool";
  return "b-neutral";
}

function parseCompoundChips(raw) {
  if (!raw) return "";
  const sep = raw.includes(";") ? ";" : ",";
  return raw
    .split(sep)
    .map((item) => item.trim())
    .filter(Boolean)
    .map((item) => {
      const m = item.match(/^(.*)\s+\[([A-Z0-9\-]+)\]$/);
      if (m) {
        const [, name, ik] = m;
        return `<button type="button" class="comp-chip" data-compound="${esc(ik)}">${esc(name)} <code>${esc(ik.slice(0, 14))}</code></button>`;
      }
      return `<button type="button" class="comp-chip" data-compound="${esc(item)}">${esc(item)}</button>`;
    })
    .join("");
}

/* ==================== THEME ==================== */
function applyTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  localStorage.setItem("ethnopharma-theme", theme);
  const icon = theme === "dark" ? "&#9728;" : "&#9790;";
  document.querySelectorAll(".theme-icon-slot").forEach((el) => {
    el.innerHTML = icon;
  });
  const label = document.getElementById("themeLabel");
  if (label) {
    label.textContent = theme === "dark" ? "Light Appearance" : "Dark Appearance";
  }
}

function initTheme() {
  const saved = localStorage.getItem("ethnopharma-theme") || "light";
  applyTheme(saved);
  const toggle = () => {
    const cur = document.documentElement.getAttribute("data-theme");
    applyTheme(cur === "dark" ? "light" : "dark");
  };
  document.getElementById("themeToggle").addEventListener("click", toggle);
}

/* ==================== STATISTICS AND TRADITION PILLS ==================== */
function renderTraditionPills(traditions, counts, totalFormulations) {
  const wrap = document.getElementById("traditionPills");
  const items = [
    { value: "all", label: "All Traditions", count: totalFormulations },
    ...traditions.map((t) => ({ value: t, label: t, count: counts[t] ?? 0 })),
  ];
  wrap.innerHTML = items
    .map(
      (item) => `
      <button type="button" class="filter-pill ${state.selectedTradition === item.value ? "active" : ""}" data-tradition="${esc(item.value)}">
        <span>${esc(item.label)}</span>
        <span class="pill-count">${item.count}</span>
      </button>`
    )
    .join("");
}

async function loadLlmStatus() {
  const checkbox = document.getElementById("askUseLlm");
  const wrap = document.getElementById("askUseLlmWrap");
  const badge = document.getElementById("llmStatusBadge");
  const recheckBtn = document.getElementById("llmRecheckBtn");

  badge.className = "badge b-neutral";
  badge.textContent = "Checking local server status...";

  let info;
  try {
    info = await apiGet("/api/llm/status");
  } catch (_) {
    info = { available: false, static_mode: state.staticMode, reason: "Local Sarvam-M server is not reachable." };
  }

  state.llmAvailable = Boolean(info && info.available && !state.staticMode);
  checkbox.disabled = !state.llmAvailable;
  wrap.classList.toggle("is-disabled", !state.llmAvailable);

  if (!state.llmAvailable) {
    checkbox.checked = false;
  }

  if (state.staticMode || info.static_mode) {
    badge.className = "badge b-neutral";
    badge.textContent = "Static Browser Mode: Deterministic Retrieval Only";
    recheckBtn.classList.add("hidden");
  } else if (state.llmAvailable) {
    badge.className = "badge b-low";
    badge.textContent = `Local Sarvam-M Ready (${cleanText(info.model || "ethnopharma")})`;
    recheckBtn.classList.remove("hidden");
  } else {
    badge.className = "badge b-neutral";
    badge.textContent = "Local Sarvam-M Offline: Deterministic Retrieval Only";
    recheckBtn.classList.remove("hidden");
  }
  wrap.title = cleanText(info.reason || "");
}

async function loadStats() {
  if (state.staticMode) {
    document.getElementById("remedyMeta").textContent = "Loading Knowledge Graph database into browser...";
  }
  const s = await apiGet("/api/stats");
  document.getElementById("mOrganisms").textContent = (s.organisms ?? 0).toLocaleString();
  document.getElementById("mCompounds").textContent = (s.compounds ?? 0).toLocaleString();
  document.getElementById("mTargets").textContent = (s.protein_targets ?? 0).toLocaleString();
  document.getElementById("mDiseases").textContent = (s.diseases ?? 0).toLocaleString();

  document.getElementById("navCountFormulations").textContent = (s.formulations ?? 0).toLocaleString();
  document.getElementById("navCountAyurveda").textContent = (s.ayurveda_dravyaguna ?? 0).toLocaleString();
  document.getElementById("navCountConcordance").textContent = (s.cross_cultural_organisms ?? 0).toLocaleString();
  document.getElementById("navCountCross").textContent = (s.cross_tradition_compounds ?? 0).toLocaleString();
  document.getElementById("navCountTargets").textContent = (s.target_diseases ?? 0).toLocaleString();

  renderTraditionPills(s.traditions || [], s.tradition_counts || {}, s.formulations ?? 0);
}

/* ==================== TAB 1: FORMULATIONS ==================== */
function updateRemedyResetVisibility() {
  const q = document.getElementById("remedyQ").value.trim();
  const safety = document.getElementById("safetySelect").value;
  const shodhana = document.getElementById("shodhanaToggle").checked;
  const active = Boolean(q || state.selectedTradition !== "all" || safety !== "all" || state.selectedKingdom !== "all" || shodhana);
  document.getElementById("remedyResetBtn").classList.toggle("hidden", !active);
  document.getElementById("remedyClearQ").classList.toggle("hidden", !q);
  const kbd = document.getElementById("remedyKbd");
  if (kbd) kbd.classList.toggle("hidden", Boolean(q));
}

function renderRemedyCard(r) {
  const isDanger = r.safety_severity === "high" || r.safety_severity === "critical_toxic_raw";
  const isLow = r.safety_severity === "low";
  const alertClass = isDanger ? "danger" : isLow ? "low-note" : "";

  const dgRibbon = r.sanskrit_name
    ? `<div class="dg-ribbon">
        <span><strong>Sanskrit:</strong> ${esc(r.sanskrit_name)}</span>
        ${r.rasa ? `<span><strong>Rasa:</strong> ${esc(r.rasa)}</span>` : ""}
        ${r.virya ? `<span><strong>Virya:</strong> ${esc(r.virya)}</span>` : ""}
        ${r.dosha_karma ? `<span><strong>Dosha Action:</strong> ${esc(r.dosha_karma)}</span>` : ""}
        ${r.api_reference ? `<span><strong>Pharmacopoeia:</strong> ${esc(r.api_reference)}</span>` : ""}
      </div>`
    : "";

  const primaryCount = r.active_compounds ? r.active_compounds.split(r.active_compounds.includes(";") ? ";" : ",").length : 0;
  const extraCompCount = Math.max(0, (r.total_compound_count || 0) - primaryCount);
  const vehicleParts = [r.vehicle_anupana, r.route, r.administration_timing]
    .map((v) => cleanText(v).trim())
    .filter(Boolean);

  return `
  <article class="card sev-${esc(r.safety_severity)}">
    <div class="card-header">
      <div class="card-title-group">
        <div class="badge-row">
          <button type="button" class="badge b-trad badge-clickable" data-jump-tradition="${esc(r.tradition)}" title="Filter Classical Formulations to ${esc(r.tradition)}">${esc(r.tradition)}</button>
          <span class="badge b-${esc(r.safety_severity)}">${esc(safetyLabel(r.safety_severity))}</span>
          <span class="badge b-neutral">${esc(r.kingdom)}</span>
          ${r.shodhana_required ? `<span class="badge b-high">Mandatory Shodhana</span>` : ""}
          ${(r.organism_tradition_count || 0) >= 2 ? `<button type="button" class="concordance-jump" data-concordance="${esc(r.scientific_name)}">Cross-Cultural (${r.organism_tradition_count} traditions) &rarr;</button>` : ""}
        </div>
        <h3 class="card-title"><button type="button" class="title-link-btn" data-organism="${esc(r.organism_id)}">${esc(r.formulation_name)}</button></h3>
        <div class="card-sub">
          <button type="button" class="link-btn" data-organism="${esc(r.organism_id)}"><em>${esc(r.scientific_name)}</em></button>
          ${r.vernacular_names ? ` &middot; ${esc(r.vernacular_names)}` : ""}
        </div>
      </div>
      <span class="badge b-neutral">${esc(evidenceLabel(r.evidence_tier))}</span>
    </div>

    ${dgRibbon}

    <div class="chip-row">
      ${parseCompoundChips(r.active_compounds)}
      ${extraCompCount > 0 ? `<button type="button" class="comp-chip" data-organism="${esc(r.organism_id)}">+ ${extraCompCount} additional natural products</button>` : ""}
    </div>

    <div class="two-col-body">
      <div class="detail-stack">
        <div class="detail-item">
          <span class="lbl">Traditional Indication</span>
          <span class="val">${orFallback(r.traditional_indication)}</span>
        </div>
        <div class="detail-item">
          <span class="lbl">Modern Clinical Mapping</span>
          <span class="val">${orFallback(r.modern_symptom_mapping)}</span>
        </div>
      </div>
      <div class="detail-stack">
        <div class="detail-item">
          <span class="lbl">Part Used and Preparation</span>
          <span class="val">${esc(r.part_used)}: ${esc(r.preparation_method)}</span>
        </div>
        <div class="detail-item">
          <span class="lbl">Processing and Shodhana Rule</span>
          <span class="val">${orFallback(r.processing_required, "Standard classical preparation")}</span>
        </div>
        <div class="detail-item">
          <span class="lbl">Anupana Vehicle, Route, and Timing</span>
          <span class="val">${vehicleParts.length ? esc(vehicleParts.join(" | ")) : "Not specified"}</span>
        </div>
      </div>
    </div>

    <div class="alert-box ${alertClass}">
      <strong>Safety and Contraindications:</strong> ${orFallback(r.toxicity_and_contraindications)}
    </div>

    <div class="card-foot">
      <span>Source: ${esc(r.source_title)}${r.conservation_status ? ` | Conservation: ${esc(r.conservation_status)}` : ""}</span>
      <button type="button" class="link-btn" data-organism="${esc(r.organism_id)}">Open Organism Monograph &rarr;</button>
    </div>
  </article>`;
}

async function ensureRemedyIndex() {
  if (state.remedyIndex) return state.remedyIndex;
  if (!state.remedyLoadPromise) {
    state.remedyLoadPromise = apiGet("/api/remedies", {
      q: "",
      tradition: "all",
      safety: "all",
      kingdom: "all",
      shodhana_only: "false",
      limit: "1500",
    }).then((data) => {
      state.remedyIndex = buildRemedyVectorIndex(data.results || []);
      return state.remedyIndex;
    });
  }
  return state.remedyLoadPromise;
}

async function loadRemedies() {
  updateRemedyResetVisibility();
  const qRaw = document.getElementById("remedyQ").value.trim();
  const qLower = qRaw.toLowerCase();
  const safety = document.getElementById("safetySelect").value;
  const shodhana = document.getElementById("shodhanaToggle").checked;
  const reqSeq = ++state.remedySearchSeq;

  const idx = await ensureRemedyIndex();
  if (reqSeq !== state.remedySearchSeq) return;

  // Vectorized typed-array pass (< 0.1 ms across all formulations)
  const wantTrad = state.selectedTradition === "all" ? 0 : idx.tradMap.get(state.selectedTradition.toLowerCase()) || -1;
  const wantSafety = safety === "all" ? 0 : SAFETY_ENUM[safety.toLowerCase()] || -1;
  const wantKingdom = state.selectedKingdom === "all" ? 0 : KINGDOM_ENUM[state.selectedKingdom.toLowerCase()] || -1;
  const n = idx.rows.length;
  const matchedIndices = [];

  for (let i = 0; i < n; i += 1) {
    if (wantTrad !== 0 && idx.tradCodes[i] !== wantTrad) continue;
    if (wantSafety !== 0 && idx.safetyCodes[i] !== wantSafety) continue;
    if (wantKingdom !== 0 && idx.kingdomCodes[i] !== wantKingdom) continue;
    if (shodhana && idx.shodhanaFlags[i] !== 1) continue;
    if (qLower && !idx.searchBlobs[i].includes(qLower)) continue;
    matchedIndices.push(i);
  }

  const emptyMsg = `<div class="empty-state">No verified formulations matched your active filters. Try clearing one filter or searching by botanical or local name.</div>`;
  document.getElementById("remedyMeta").textContent = `Showing ${matchedIndices.length} provenance-backed formulation${matchedIndices.length === 1 ? "" : "s"}`;

  mountProgressiveList(
    "remedyResults",
    matchedIndices,
    (rowIdx) => getCachedCardNode(idx, rowIdx, renderRemedyCard),
    emptyMsg
  );

  // If user typed a text query, also query full SQLite index to catch secondary LOTUS compounds/InChIKeys
  if (qLower.length >= 3) {
    const deepData = await apiGet("/api/remedies", {
      q: qRaw,
      tradition: state.selectedTradition,
      safety,
      kingdom: state.selectedKingdom,
      shodhana_only: shodhana ? "true" : "false",
      limit: "250",
    });
    if (reqSeq !== state.remedySearchSeq) return;
    if ((deepData.results || []).length !== matchedIndices.length) {
      document.getElementById("remedyMeta").textContent = `Showing ${deepData.count} provenance-backed formulation${deepData.count === 1 ? "" : "s"}`;
      mountProgressiveList("remedyResults", deepData.results || [], (r) => renderRemedyCard(r), emptyMsg);
    }
  }
}

/* ==================== TAB 2: AYURVEDA DRAVYAGUNA ==================== */
function updateAyurResetVisibility() {
  const q = document.getElementById("ayurQ").value.trim();
  const dosha = document.getElementById("ayurDosha").value;
  const shodhana = document.getElementById("ayurShodhana").checked;
  const active = Boolean(q || state.selectedAyurClass !== "all" || state.selectedAyurVirya !== "all" || dosha !== "all" || shodhana);
  document.getElementById("ayurResetBtn").classList.toggle("hidden", !active);
}

function renderAyurvedaCard(d) {
  return `
  <article class="card sev-${esc(d.shodhana_required ? "critical_toxic_raw" : d.max_safety_severity)}">
    <div class="card-header">
      <div class="card-title-group">
        <div class="badge-row">
          <span class="badge b-trad">${esc(d.therapeutic_class || "Dravyaguna")}</span>
          ${d.shodhana_required ? `<span class="badge b-critical_toxic_raw">Mandatory Shodhana</span>` : `<span class="badge b-${esc(d.max_safety_severity)}">${esc(safetyLabel(d.max_safety_severity))}</span>`}
        </div>
        <h3 class="card-title">
          <button type="button" class="link-btn" data-organism="${esc(d.organism_id)}">${esc(d.sanskrit_name)}</button>
        </h3>
        <div class="card-sub"><em>${esc(d.scientific_name)}</em> &middot; ${esc(d.family || d.kingdom)}</div>
      </div>
      ${d.virya ? `<span class="badge ${viryaBadgeClass(d.virya)}">${esc(d.virya)}</span>` : ""}
    </div>

    <div class="detail-grid">
      <div class="detail-item"><span class="lbl">Rasa (Taste)</span><span class="val">${orFallback(d.rasa)}</span></div>
      <div class="detail-item"><span class="lbl">Guna (Qualities)</span><span class="val">${orFallback(d.guna)}</span></div>
      <div class="detail-item"><span class="lbl">Vipaka (Post-Digestive)</span><span class="val">${orFallback(d.vipaka)}</span></div>
      <div class="detail-item"><span class="lbl">Dosha Action</span><span class="val">${orFallback(d.dosha_karma)}</span></div>
    </div>

    <div class="chip-row">
      ${(d.primary_compounds || "")
        .split((d.primary_compounds || "").includes(";") ? ";" : ",")
        .map((c) => c.trim())
        .filter(Boolean)
        .map((c) => `<button type="button" class="comp-chip" data-compound="${esc(c)}">${esc(c)}</button>`)
        .join("")}
    </div>

    <div class="card-foot">
      <span>${esc(d.api_reference || d.source_title)}</span>
      <button type="button" class="link-btn" data-organism="${esc(d.organism_id)}">${d.formulation_count} formulation${d.formulation_count === 1 ? "" : "s"} &middot; ${d.total_compound_count} molecules &rarr;</button>
    </div>
  </article>`;
}

async function ensureAyurvedaIndex() {
  if (state.ayurIndex) return state.ayurIndex;
  if (!state.ayurLoadPromise) {
    state.ayurLoadPromise = apiGet("/api/ayurveda", {
      q: "",
      therapeutic_class: "all",
      virya: "all",
      dosha: "all",
      shodhana_only: "false",
      limit: "250",
    }).then((data) => {
      state.ayurIndex = buildAyurvedaVectorIndex(data.results || []);
      return state.ayurIndex;
    });
  }
  return state.ayurLoadPromise;
}

async function loadAyurveda() {
  updateAyurResetVisibility();
  const qLower = document.getElementById("ayurQ").value.trim().toLowerCase();
  const classFilter = state.selectedAyurClass === "all" ? "" : state.selectedAyurClass.toLowerCase();
  const viryaCode = state.selectedAyurVirya === "Ushna" ? 1 : state.selectedAyurVirya === "Sheeta" ? 2 : 0;
  const doshaVal = document.getElementById("ayurDosha").value;
  const doshaFilter = doshaVal === "all" ? "" : doshaVal.toLowerCase();
  const shodhana = document.getElementById("ayurShodhana").checked;

  const idx = await ensureAyurvedaIndex();
  const n = idx.rows.length;
  const matchedIndices = [];
  for (let i = 0; i < n; i += 1) {
    if (viryaCode !== 0 && idx.viryaCodes[i] !== viryaCode) continue;
    if (shodhana && idx.shodhanaFlags[i] !== 1) continue;
    if (classFilter && !idx.classLower[i].includes(classFilter)) continue;
    if (doshaFilter && !idx.doshaLower[i].includes(doshaFilter)) continue;
    if (qLower && !idx.searchBlobs[i].includes(qLower)) continue;
    matchedIndices.push(i);
  }

  document.getElementById("ayurMeta").textContent = `Showing ${matchedIndices.length} Ayurveda Dravyaguna monograph${matchedIndices.length === 1 ? "" : "s"}`;
  mountProgressiveList(
    "ayurResults",
    matchedIndices,
    (rowIdx) => getCachedCardNode(idx, rowIdx, renderAyurvedaCard),
    `<div class="empty-state">No Ayurveda Dravyaguna monographs matched your active filters.</div>`
  );
}

/* ==================== TAB 3: CROSS-CULTURAL CONCORDANCE ==================== */
async function loadConcordance() {
  const qVal = document.getElementById("ccQ").value;
  const data = await apiGet("/api/cross-cultural", {
    q: qVal,
    min_traditions: document.getElementById("ccMinTrad").value,
  });
  document.getElementById("ccMeta").textContent = `Showing ${data.count} species cross-referenced across multiple medical traditions`;
  const el = document.getElementById("ccResults");

  if (!data.results.length) {
    el.innerHTML = `<div class="empty-state">No multi-tradition species matched that translation or therapeutic function.</div>`;
    return;
  }

  el.innerHTML = data.results
    .map(
      (item) => `
      <article class="card">
        <div class="card-header">
          <div class="card-title-group">
            <div class="badge-row">
              <span class="badge b-trad">${item.tradition_count} Medical Traditions</span>
              <span class="badge b-neutral">${esc(item.family || item.kingdom)}</span>
            </div>
            <h3 class="card-title">
              <button type="button" class="link-btn" data-organism="${esc(item.organism_id)}"><em>${esc(item.scientific_name)}</em></button>
            </h3>
            <div class="card-sub">${esc(item.description || "")}</div>
          </div>
          <button type="button" class="btn-ghost" data-organism="${esc(item.organism_id)}">Full Monograph</button>
        </div>

        <div class="cc-translations">
          ${(item.vernacular_translations || [])
            .map(
              (v) => `<span class="cc-trans-pill"><strong>${esc(v.vernacular_name)}</strong>${v.transliteration && v.transliteration !== v.vernacular_name ? ` (${esc(v.transliteration)})` : ""} <span class="cc-lang">${esc(v.language)} &middot; ${esc(v.tradition)}</span></span>`
            )
            .join("")}
        </div>

        <div class="cc-uses-grid">
          ${(item.tradition_uses || [])
            .map(
              (u) => `
            <div class="cc-use-box">
              <div class="badge-row">
                <button type="button" class="badge b-trad badge-clickable" data-jump-tradition="${esc(u.tradition)}" data-jump-query="${esc(item.scientific_name)}" title="View in Classical Formulations">${esc(u.tradition)}</button>
                <span class="badge b-${esc(u.safety_severity)}">${esc(safetyLabel(u.safety_severity))}</span>
              </div>
              <h4><button type="button" class="title-link-btn" data-organism="${esc(item.organism_id)}">${esc(u.formulation_name)}</button></h4>
              <div class="cc-use-meta"><strong>Part Used and Route:</strong> ${esc(u.part_used)} (${esc(u.route)})</div>
              <div class="cc-use-meta"><strong>Traditional Function:</strong> ${esc(u.traditional_indication)}</div>
              <div class="cc-use-meta"><strong>Modern Clinical Mapping:</strong> ${orFallback(u.modern_symptom_mapping)}</div>
              <div class="cc-use-meta"><strong>Evidence Tier:</strong> ${esc(evidenceLabel(u.evidence_tier))}</div>
            </div>`
            )
            .join("")}
        </div>

        <div class="card-foot">
          <div class="chip-row" style="margin:0;">
            ${(item.primary_compounds || [])
              .map(
                (c) => `<button type="button" class="comp-chip" data-compound="${esc(c.inchikey)}">${esc(c.preferred_name)}${c.target_count ? ` (${c.target_count} target${c.target_count === 1 ? "" : "s"})` : ""}</button>`
              )
              .join("")}
          </div>
        </div>
      </article>`
    )
    .join("");
}

/* ==================== TAB 4: CROSS-TRADITION MOLECULES ==================== */
async function loadCross() {
  const data = await apiGet("/api/cross-tradition", {
    q: document.getElementById("crossQ").value,
    min_traditions: document.getElementById("crossMinTrad").value,
    primary_only: document.getElementById("crossPrimaryOnly").checked ? "true" : "false",
  });
  document.getElementById("crossMeta").textContent = `Showing ${data.count} canonical molecule${data.count === 1 ? "" : "s"} shared across medical traditions`;
  mountProgressiveList(
    "crossResults",
    data.results || [],
    (r) => `
      <article class="card">
        <div class="card-header">
          <div class="card-title-group">
            <div class="badge-row">
              <span class="badge b-trad">${r.tradition_count} Medical Traditions</span>
              ${r.max_clinical_phase ? `<span class="badge b-low">Clinical Phase ${r.max_clinical_phase}</span>` : ""}
              ${r.target_count ? `<span class="badge b-neutral">${r.target_count} Protein Target${r.target_count === 1 ? "" : "s"}</span>` : ""}
            </div>
            <h3 class="card-title">
              <button type="button" class="link-btn" data-compound="${esc(r.inchikey)}">${esc(r.compound_name)}</button>
            </h3>
            <div class="card-sub"><code>${esc(r.inchikey)}</code>${r.chembl_id ? ` &middot; ${esc(r.chembl_id)}` : ""}</div>
          </div>
        </div>

        <div class="detail-stack">
          <div class="detail-item">
            <span class="lbl">Medical Traditions</span>
            <div class="chip-row" style="margin-top:4px;">${renderTraditionBadges(r.traditions)}</div>
          </div>
          <div class="detail-item">
            <span class="lbl">Source Organisms (${r.organism_count})</span>
            <div class="chip-row" style="margin-top:4px;">${renderOrganismLinks(r.organisms, 8)}</div>
          </div>
        </div>

        <div class="card-foot">
          <span>${esc(r.chemical_class || "Natural Product")}${r.molecular_formula ? ` &middot; ${esc(r.molecular_formula)}` : ""}</span>
          <button type="button" class="link-btn" data-compound="${esc(r.inchikey)}">Inspect Dossier &rarr;</button>
        </div>
      </article>`,
    `<div class="empty-state">No cross-tradition molecules matched your search criteria.</div>`
  );
}

/* ==================== TAB 5: TARGET REPURPOSING ==================== */
async function loadRepurposing() {
  const scoreVal = document.getElementById("repScore").value;
  document.getElementById("repScoreVal").textContent = Number(scoreVal).toFixed(2);
  const data = await apiGet("/api/repurposing", {
    q: document.getElementById("repQ").value,
    min_score: scoreVal,
    primary_only: document.getElementById("repPrimaryOnly").checked ? "true" : "false",
  });
  document.getElementById("repMeta").textContent = `Showing ${data.count} target-validated repurposing pathway${data.count === 1 ? "" : "s"}`;
  mountProgressiveList(
    "repResults",
    data.results || [],
    (r) => {
      const score = Number(r.association_score || 0);
      const pct = Math.max(4, Math.min(100, Math.round(score * 100)));
      return `
      <article class="card">
        <div class="card-header">
          <div class="card-title-group">
            <div class="pathway">
              <button type="button" class="comp-chip" data-organism="${esc(r.organism_id)}"><em>${esc(r.organism)}</em></button>
              <span class="pathway-arrow">&rarr;</span>
              <button type="button" class="comp-chip" data-compound="${esc(r.inchikey)}">${esc(r.active_compound)}</button>
              <span class="pathway-arrow">&rarr;</span>
              <span class="pathway-node pathway-gene">${esc(r.gene_symbol || r.target_id)}</span>
              <span class="pathway-arrow">&rarr;</span>
              <button type="button" class="pathway-node pathway-node-btn" data-jump-repurposing="${esc(r.disease_name)}" title="Filter Target Repurposing to ${esc(r.disease_name)}">${esc(r.disease_name)}</button>
            </div>
            <div class="badge-row">
              ${r.therapeutic_area ? `<span class="badge b-neutral">${esc(r.therapeutic_area)}</span>` : ""}
              <span class="badge b-trad">${esc(r.action_type || "Modulator")}</span>
            </div>
          </div>

          <div class="score-meter" title="Open Targets Association Score">
            <div class="score-bar-track"><div class="score-bar-fill" style="width:${pct}%"></div></div>
            <span class="score-num">${score.toFixed(2)}</span>
          </div>
        </div>

        <div class="two-col-body">
          <div class="detail-stack">
            <div class="detail-item">
              <span class="lbl">Medical Traditions</span>
              <div class="chip-row" style="margin-top:4px;">${r.traditions ? renderTraditionBadges(r.traditions) : `<span class="val">Not listed</span>`}</div>
            </div>
            <div class="detail-item"><span class="lbl">Mechanism of Action</span><span class="val">${esc(r.mechanism_of_action || r.target_name)}${r.potency_nm ? ` (${r.potency_nm} nanomolar)` : ""}</span></div>
          </div>
          <div class="detail-stack">
            <div class="detail-item"><span class="lbl">Repurposing Rationale</span><span class="val">${orFallback(r.repurposing_rationale)}</span></div>
            ${r.cyp_interactions ? `<div class="detail-item"><span class="lbl">Cytochrome P450 and Drug Interactions</span><span class="val">${esc(r.cyp_interactions)}</span></div>` : ""}
          </div>
        </div>

        <div class="card-foot">
          <span>Protein Target: ${esc(r.target_name)} (${esc(r.target_id)})</span>
          <span>Evidence Source: ${esc(r.evidence_source)}</span>
        </div>
      </article>`;
    },
    `<div class="empty-state">No repurposing pathways matched your score threshold or filter terms.</div>`
  );
}

/* ==================== INTERACTIVE LINK HELPERS ==================== */
function renderTraditionBadges(tradStr) {
  if (!tradStr) return "";
  return String(tradStr)
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean)
    .map(
      (t) =>
        `<button type="button" class="badge b-trad badge-clickable" data-jump-tradition="${esc(t)}" title="Explore ${esc(t)} in Classical Formulations">${esc(t)}</button>`
    )
    .join("");
}

function renderOrganismLinks(orgStr, maxItems = 6) {
  if (!orgStr) return "";
  const items = String(orgStr)
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  const shown = items.slice(0, maxItems);
  const extra = items.length - shown.length;
  const chips = shown
    .map((sp) => {
      const cleanSp = sp.replace(/\s*\([^)]*\)\s*/g, " ").trim();
      return `<button type="button" class="comp-chip comp-chip-sm" data-organism="${esc(cleanSp)}" title="Open full monograph for ${esc(sp)}"><em>${esc(sp)}</em></button>`;
    })
    .join("");
  return extra > 0 ? `${chips}<span class="badge b-neutral">+${extra} more</span>` : chips;
}

/* ==================== TAB 6: QUERY AND DATABASE SANDBOX ==================== */
const COLUMN_LABELS = {
  formulation_name: "Formulation",
  name: "Formulation",
  scientific_name: "Organism",
  organism: "Organism",
  sanskrit_name: "Sanskrit Name",
  tradition: "Medical Tradition",
  traditions: "Medical Traditions",
  diseases_and_indications: "Diseases and Indications",
  disease_name: "Disease",
  modern_symptom_mapping: "Modern Clinical Mapping",
  traditional_indication: "Traditional Indication",
  functions_by_tradition: "Functions by Tradition",
  translations: "Multilingual Names",
  active_compounds: "Active Molecules",
  active_compound: "Active Molecule",
  compound_name: "Molecule",
  preferred_name: "Molecule",
  gene_symbol: "Target Gene",
  association_score: "Score",
  safety_severity: "Safety",
  evidence_tier: "Evidence",
  repurposing_rationale: "Repurposing Rationale",
  therapeutic_class: "Therapeutic Class",
  dosha_karma: "Dosha Action",
  tradition_count: "Traditions",
  organisms: "Source Organisms",
};

const COLUMN_PRIORITY = [
  "formulation_name",
  "name",
  "disease_name",
  "sanskrit_name",
  "scientific_name",
  "organism",
  "compound_name",
  "active_compound",
  "preferred_name",
  "tradition",
  "traditions",
  "diseases_and_indications",
  "modern_symptom_mapping",
  "traditional_indication",
  "functions_by_tradition",
  "repurposing_rationale",
  "therapeutic_class",
  "active_compounds",
  "gene_symbol",
  "association_score",
  "translations",
  "organisms",
  "safety_severity",
  "evidence_tier",
  "dosha_karma",
  "virya",
  "shodhana_required",
  "tradition_count",
];

function colWidthClass(col) {
  if (
    [
      "diseases_and_indications",
      "traditional_indication",
      "modern_symptom_mapping",
      "functions_by_tradition",
      "repurposing_rationale",
      "translations",
    ].includes(col)
  ) {
    return "col-wide";
  }
  if (["safety_severity", "evidence_tier", "association_score", "tradition_count", "gene_symbol", "virya"].includes(col)) {
    return "col-compact";
  }
  return "";
}

function renderInteractiveCell(row, col) {
  const raw = row[col];
  if (raw === null || raw === undefined || String(raw).trim() === "") {
    return `<span class="muted-cell">Not listed</span>`;
  }
  const txt = cleanText(raw);
  const orgTarget = row.organism_id || row.scientific_name || row.organism || "";
  const compTarget = row.inchikey || row.chembl_id || row.active_compound || row.compound_name || row.preferred_name || "";

  if (col === "scientific_name" || col === "organism") {
    return `<button type="button" class="table-link" data-organism="${esc(orgTarget || txt)}" title="Open Organism Monograph"><em>${esc(txt)}</em></button>`;
  }
  if ((col === "formulation_name" || col === "name" || col === "sanskrit_name") && orgTarget) {
    return `<button type="button" class="table-link table-link-strong" data-organism="${esc(orgTarget)}" title="Open Full Sample Monograph">${esc(txt)}</button>`;
  }
  if (col === "active_compound" || col === "compound_name" || col === "preferred_name") {
    return `<button type="button" class="comp-chip comp-chip-sm" data-compound="${esc(compTarget || txt)}" title="Open Compound Dossier">${esc(txt)}</button>`;
  }
  if (col === "inchikey") {
    return `<button type="button" class="table-link mono-link" data-compound="${esc(txt)}" title="Open Compound Dossier"><code>${esc(txt)}</code></button>`;
  }
  if (col === "active_compounds") {
    const items = txt
      .split(txt.includes(";") ? ";" : ",")
      .map((s) => s.trim())
      .filter(Boolean);
    if (!items.length) return `<span class="muted-cell">Not listed</span>`;
    const shown = items.slice(0, 4);
    const extra = items.length - shown.length;
    return `<div class="table-chip-wrap">${shown
      .map((m) => `<button type="button" class="comp-chip comp-chip-sm" data-compound="${esc(m)}" title="Inspect ${esc(m)}">${esc(m)}</button>`)
      .join("")}${extra > 0 ? `<span class="badge b-neutral">+${extra}</span>` : ""}</div>`;
  }
  if (col === "organisms") {
    return `<div class="table-chip-wrap">${renderOrganismLinks(txt, 4)}</div>`;
  }
  if (col === "tradition") {
    return `<button type="button" class="badge b-trad badge-clickable" data-jump-tradition="${esc(txt)}" title="View ${esc(txt)} in Classical Formulations">${esc(txt)}</button>`;
  }
  if (col === "traditions") {
    return `<div class="table-chip-wrap">${renderTraditionBadges(txt)}</div>`;
  }
  if (col === "disease_name") {
    return `<button type="button" class="table-link table-link-strong" data-jump-repurposing="${esc(txt)}" title="Explore all Target Repurposing pathways for ${esc(txt)}">${esc(txt)}</button>`;
  }
  if (col === "safety_severity") {
    return `<span class="badge b-${esc(txt)}">${esc(safetyLabel(txt))}</span>`;
  }
  if (col === "evidence_tier") {
    return `<span class="badge b-neutral">${esc(evidenceLabel(txt))}</span>`;
  }
  if (col === "association_score") {
    const num = Number(raw);
    return Number.isFinite(num) ? `<span class="badge b-low">${num.toFixed(2)}</span>` : esc(txt);
  }
  if (col === "gene_symbol") {
    return `<span class="pathway-node pathway-gene pathway-node-sm">${esc(txt)}</span>`;
  }
  return esc(txt.length > 220 ? `${txt.slice(0, 220)}...` : txt);
}

function renderRowsTable(rows, meta = null) {
  if (!rows || !rows.length) {
    return `<div class="empty-state">Zero rows returned.</div>`;
  }
  const allKeys = Object.keys(rows[0]);
  const hasCompLabel = allKeys.some((k) => ["compound_name", "active_compound", "preferred_name"].includes(k));
  const hiddenIds = new Set(["organism_id", "formulation_id", "disease_id", "target_id"]);
  if (hasCompLabel) hiddenIds.add("inchikey");

  const visibleCandidates = allKeys.filter((k) => !hiddenIds.has(k));
  const cols = visibleCandidates
    .sort((a, b) => {
      const ia = COLUMN_PRIORITY.indexOf(a);
      const ib = COLUMN_PRIORITY.indexOf(b);
      if (ia === -1 && ib === -1) return 0;
      if (ia === -1) return 1;
      if (ib === -1) return -1;
      return ia - ib;
    })
    .slice(0, 7);

  const hasRowAction = rows.some((r) => r.organism_id || r.scientific_name || r.organism || r.inchikey || r.compound_name || r.active_compound || r.preferred_name);

  // Quick cross-tab action bar above query results
  const jumpButtons = [];
  if (meta && meta.suggested_search) {
    jumpButtons.push(
      `<button type="button" class="btn-ghost btn-compact" data-jump-remedy-q="${esc(meta.suggested_search)}">Open in Classical Formulations &rarr;</button>`
    );
    if ((meta.related_repurposing_count || 0) > 0) {
      jumpButtons.push(
        `<button type="button" class="btn-ghost btn-compact" data-jump-repurposing="${esc(meta.suggested_search)}">Explore ${meta.related_repurposing_count} Target Repurposing Pathways &rarr;</button>`
      );
    }
  }
  const toolbar = `
    <div class="table-action-bar">
      <span class="table-hint">Click any formulation, organism, molecule, tradition, or disease below to open its full dossier or jump tabs.</span>
      ${jumpButtons.length ? `<div class="table-jump-group">${jumpButtons.join("")}</div>` : ""}
    </div>
  `;

  const head =
    cols.map((c) => `<th class="${colWidthClass(c)}">${esc(COLUMN_LABELS[c] || c.replace(/_/g, " "))}</th>`).join("") +
    (hasRowAction ? `<th class="col-action">Explore</th>` : "");

  const body = rows
    .slice(0, 40)
    .map((r) => {
      const cells = cols.map((c) => `<td class="${colWidthClass(c)}">${renderInteractiveCell(r, c)}</td>`).join("");
      let actionCell = "";
      if (hasRowAction) {
        const orgId = r.organism_id || r.scientific_name || r.organism;
        const compId = r.inchikey || r.active_compound || r.compound_name || r.preferred_name;
        if (orgId) {
          actionCell = `<td class="col-action"><button type="button" class="btn-table-open" data-organism="${esc(orgId)}">Full Info &rarr;</button></td>`;
        } else if (compId) {
          actionCell = `<td class="col-action"><button type="button" class="btn-table-open" data-compound="${esc(compId)}">Dossier &rarr;</button></td>`;
        } else {
          actionCell = `<td class="col-action"></td>`;
        }
      }
      return `<tr>${cells}${actionCell}</tr>`;
    })
    .join("");

  return `${toolbar}<div class="table-shell"><table class="interactive-table"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
}

function renderStreamMarkdown(rawText, isStreaming) {
  let html = esc(rawText);
  html = html.replace(/`([^`\n]+)`/g, "<code>$1</code>");
  html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  html = html.replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
  return isStreaming ? `${html}<span class="typing-cursor" aria-hidden="true"></span>` : html;
}

async function runAsk() {
  const question = document.getElementById("askQ").value.trim();
  if (!question) return;

  if (state.askAbortController) {
    state.askAbortController.abort();
  }
  const controller = new AbortController();
  state.askAbortController = controller;

  const btn = document.getElementById("askBtn");
  const out = document.getElementById("askOutput");
  btn.disabled = true;
  btn.textContent = "Generating...";

  out.innerHTML = `
    <div class="answer-card">
      <div id="askStreamStatus" class="stream-status">
        <span class="stream-pulse" aria-hidden="true"></span>
        <span id="askStatusText">Connecting to knowledge graph...</span>
      </div>
      <div id="askBadges" class="badge-row" style="margin-bottom:8px;"></div>
      <div id="askStreamAnswer" class="stream-answer"><span class="typing-cursor" aria-hidden="true"></span></div>
      <div id="askSqlWrap"></div>
    </div>
    <div id="askRowsWrap"></div>
  `;

  const statusWrap = document.getElementById("askStreamStatus");
  const statusText = document.getElementById("askStatusText");
  const badgesEl = document.getElementById("askBadges");
  const answerEl = document.getElementById("askStreamAnswer");
  const sqlWrap = document.getElementById("askSqlWrap");
  const rowsWrap = document.getElementById("askRowsWrap");

  const useLlmCheckbox = document.getElementById("askUseLlm");
  const useLlm = Boolean(useLlmCheckbox && useLlmCheckbox.checked && state.llmAvailable && !state.staticMode);

  let accumulatedText = "";

  try {
    if (state.staticMode && window.EthnoStaticEngine) {
      statusText.textContent = "Executing deterministic browser database retrieval...";
      const res = await window.EthnoStaticEngine.runDeterministicAsk(question);
      badgesEl.innerHTML = `
        <span class="badge b-trad">${esc(modeLabel(res.mode))}</span>
        <span class="badge b-neutral">${res.row_count} row${res.row_count === 1 ? "" : "s"} returned</span>
      `;
      sqlWrap.innerHTML = `
        <details class="sql-details">
          <summary>Inspect Executed Read-Only Database Query</summary>
          <pre>${esc(res.executed_sql)}</pre>
        </details>
      `;
      rowsWrap.innerHTML = renderRowsTable(res.rows, res);
      statusWrap.classList.add("hidden");
      answerEl.innerHTML = renderStreamMarkdown(res.answer, false);
      return;
    }

    const resp = await fetch("/api/ask/stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question, use_llm: useLlm }),
      signal: controller.signal,
    });
    if (!resp.ok || !resp.body) {
      throw new Error(`Request failed with status ${resp.status}`);
    }

    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    const handleEvent = (ev) => {
      if (ev.type === "status") {
        statusWrap.classList.remove("hidden");
        statusText.textContent = cleanText(ev.message || "Processing query...");
      } else if (ev.type === "meta") {
        const modelBadge = ev.model ? `<span class="badge b-neutral">${esc(ev.model)}</span>` : "";
        const fallbackBadge = ev.llm_fallback_reason
          ? `<span class="badge b-moderate" title="${esc(ev.llm_fallback_reason)}">Deterministic Fallback</span>`
          : "";
        badgesEl.innerHTML = `
          <span class="badge b-trad">${esc(modeLabel(ev.mode))}</span>
          ${modelBadge}
          <span class="badge b-neutral">${ev.row_count} row${ev.row_count === 1 ? "" : "s"} returned</span>
          ${fallbackBadge}
        `;
        if (ev.llm_fallback_reason) {
          sqlWrap.innerHTML = `<div class="alert-box" style="margin-top:10px;"><strong>Fallback Reason:</strong> ${esc(ev.llm_fallback_reason)}</div>`;
        } else {
          sqlWrap.innerHTML = "";
        }
        if (ev.executed_sql) {
          sqlWrap.innerHTML += `
            <details class="sql-details">
              <summary>Inspect Executed Read-Only Database Query</summary>
              <pre>${esc(ev.executed_sql)}</pre>
            </details>
          `;
        }
        rowsWrap.innerHTML = renderRowsTable(ev.rows, ev);
      } else if (ev.type === "delta") {
        accumulatedText += cleanText(ev.content || "");
        answerEl.innerHTML = renderStreamMarkdown(accumulatedText, true);
      } else if (ev.type === "done") {
        statusWrap.classList.add("hidden");
        answerEl.innerHTML = renderStreamMarkdown(accumulatedText, false);
      }
    };

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const frames = buffer.split("\n\n");
      buffer = frames.pop() || "";
      for (const frame of frames) {
        const lines = frame.split("\n");
        for (const line of lines) {
          if (!line.startsWith("data:")) continue;
          const payload = line.slice(5).trim();
          if (!payload || payload === "[DONE]") continue;
          try {
            handleEvent(JSON.parse(payload));
          } catch (_) {
            // Ignore malformed partial frame
          }
        }
      }
    }

    statusWrap.classList.add("hidden");
    answerEl.innerHTML = renderStreamMarkdown(accumulatedText, false);
  } catch (err) {
    if (err.name === "AbortError") return;
    statusWrap.classList.add("hidden");
    answerEl.innerHTML = `<div class="alert-box danger">${esc(err.message || "Streaming query failed.")}</div>`;
  } finally {
    if (state.askAbortController === controller) {
      state.askAbortController = null;
      btn.disabled = false;
      btn.textContent = "Run Query";
    }
  }
}

async function runSQL() {
  const sql = document.getElementById("sqlInput").value.trim();
  if (!sql) return;
  const status = document.getElementById("sqlStatus");
  const out = document.getElementById("sqlOutput");
  status.textContent = "Executing read-only query...";
  if (state.staticMode && window.EthnoStaticEngine) {
    try {
      const data = await window.EthnoStaticEngine.runReadOnlySql(sql);
      status.textContent = `${data.count} row${data.count === 1 ? "" : "s"} returned`;
      out.innerHTML = renderRowsTable(data.rows);
    } catch (err) {
      status.textContent = "Blocked or Error";
      out.innerHTML = `<div class="alert-box danger">${esc(err.message || "Query execution error")}</div>`;
    }
    return;
  }
  const resp = await fetch("/api/sql", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sql }),
  });
  const data = await resp.json();
  if (!resp.ok) {
    status.textContent = "Blocked or Error";
    out.innerHTML = `<div class="alert-box danger">${esc(data.detail || "Query execution error")}</div>`;
    return;
  }
  status.textContent = `${data.count} row${data.count === 1 ? "" : "s"} returned`;
  out.innerHTML = renderRowsTable(data.rows);
}

/* ==================== SLIDE-OVER DOSSIER DRAWER ==================== */
function renderDrawer(kicker, title, html) {
  document.getElementById("drawerKicker").textContent = cleanText(kicker);
  document.getElementById("drawerTitle").textContent = cleanText(title);
  document.getElementById("drawerBody").innerHTML = html;
  document.getElementById("drawerBackBtn").classList.toggle("hidden", state.drawerHistory.length === 0);
  document.getElementById("drawerBackdrop").classList.remove("hidden");
  document.getElementById("dossierDrawer").classList.remove("hidden");
}

function closeDrawer() {
  state.drawerHistory = [];
  state.currentDrawerEntry = null;
  document.getElementById("drawerBackdrop").classList.add("hidden");
  document.getElementById("dossierDrawer").classList.add("hidden");
}

async function openCompoundDossier(identifier, pushHistory = true) {
  if (pushHistory && state.currentDrawerEntry) {
    state.drawerHistory.push(state.currentDrawerEntry);
  }
  state.currentDrawerEntry = { type: "compound", id: identifier };
  renderDrawer("Compound Provenance Dossier", identifier, renderLoadingHtml("Loading Compound Dossier", "Fetching chemical provenance, organisms, and protein targets..."));

  let d;
  try {
    d = await apiGet(`/api/compound/${encodeURIComponent(identifier)}`);
  } catch (_) {
    renderDrawer("Compound Provenance Dossier", identifier, `<div class="empty-state">Compound not found.</div>`);
    return;
  }
  const c = d.compound;
  const links = [];
  if (c.pubchem_cid) {
    links.push(`<a class="ext-link" href="https://pubchem.ncbi.nlm.nih.gov/compound/${esc(c.pubchem_cid)}" target="_blank" rel="noopener">PubChem Compound ${esc(c.pubchem_cid)} &#8599;</a>`);
  }
  if (c.chembl_id) {
    links.push(`<a class="ext-link" href="https://www.ebi.ac.uk/chembl/compound_report_card/${esc(c.chembl_id)}/" target="_blank" rel="noopener">ChEMBL ${esc(c.chembl_id)} &#8599;</a>`);
  }

  const targetsHtml = (d.targets_and_repurposing || []).length
    ? `<div class="card-stack">
        ${d.targets_and_repurposing
          .map(
            (t) => `
          <div class="drawer-mini-card">
            <div class="badge-row" style="margin-bottom:5px;">
              <span class="badge b-trad">${esc(t.gene_symbol || t.target_id)}</span>
              <span class="badge b-neutral">${esc(t.action_type || "Modulator")}</span>
              ${t.association_score !== null && t.association_score !== undefined ? `<span class="badge b-low">Score ${Number(t.association_score).toFixed(2)}</span>` : ""}
            </div>
            <div style="font-size:0.86rem; font-weight:650;">${esc(t.target_name)}</div>
            <div class="card-sub">Disease Association: ${
              t.disease_name
                ? `<button type="button" class="link-btn" data-jump-repurposing="${esc(t.disease_name)}">${esc(t.disease_name)} &rarr;</button>`
                : "No mapped disease record"
            }</div>
          </div>`
          )
          .join("")}
      </div>`
    : `<p class="muted">No protein targets recorded for this molecule.</p>`;

  const formsHtml = (d.formulations || []).length
    ? `<div class="drawer-section">
        <h4>Classical Formulations Containing This Molecule (${d.formulations.length})</h4>
        <div class="card-stack">
          ${d.formulations
            .map(
              (f) => `
            <div class="drawer-mini-card">
              <div class="badge-row" style="margin-bottom:5px;">
                <button type="button" class="badge b-trad badge-clickable" data-jump-tradition="${esc(f.tradition)}" data-jump-query="${esc(f.scientific_name)}">${esc(f.tradition)}</button>
                <span class="badge b-${esc(f.safety_severity)}">${esc(safetyLabel(f.safety_severity))}</span>
              </div>
              <button type="button" class="link-btn" data-organism="${esc(f.scientific_name)}">${esc(f.name)} (<em>${esc(f.scientific_name)}</em>)</button>
              <div class="card-sub" style="margin-top:3px;">${esc(f.preparation_method || "")}</div>
            </div>`
            )
            .join("")}
        </div>
      </div>`
    : "";

  const html = `
    <div class="drawer-section">
      <div class="badge-row">
        ${c.chemical_class ? `<span class="badge b-trad">${esc(c.chemical_class)}</span>` : ""}
        <span class="badge b-low">Maximum Clinical Phase ${c.max_clinical_phase ?? 0}</span>
        ${c.molecular_formula ? `<span class="badge b-neutral">${esc(c.molecular_formula)}</span>` : ""}
        ${c.molecular_weight ? `<span class="badge b-neutral">${c.molecular_weight} grams per mole</span>` : ""}
      </div>
      <div class="drawer-jump-bar">
        <button type="button" class="btn-ghost btn-compact" data-jump-remedy-q="${esc(c.preferred_name)}">View Formulations &rarr;</button>
        ${(d.targets_and_repurposing || []).length ? `<button type="button" class="btn-ghost btn-compact" data-jump-repurposing="${esc(c.preferred_name)}">View Repurposing Pathways &rarr;</button>` : ""}
      </div>
      ${links.length ? `<div class="chip-row">${links.join("")}</div>` : ""}
    </div>

    <div class="drawer-section">
      <h4>Standard International Chemical Identifier Key and Structure</h4>
      <div class="copy-row">
        <code>${esc(c.inchikey)}</code>
        <button type="button" class="copy-btn" data-copy="${esc(c.inchikey)}">Copy</button>
      </div>
      <div class="copy-row">
        <code>${esc(c.canonical_smiles)}</code>
        <button type="button" class="copy-btn" data-copy="${esc(c.canonical_smiles)}">Copy</button>
      </div>
    </div>

    ${c.bioavailability_notes || c.cyp_interactions ? `
    <div class="drawer-section">
      <h4>Pharmacokinetics and Drug Interactions</h4>
      ${c.bioavailability_notes ? `<p style="font-size:0.86rem;margin:0 0 8px;"><strong>Bioavailability:</strong> ${esc(c.bioavailability_notes)}</p>` : ""}
      ${c.cyp_interactions ? `<div class="alert-box"><strong>Cytochrome P450 and Drug Interactions:</strong> ${esc(c.cyp_interactions)}</div>` : ""}
    </div>` : ""}

    <div class="drawer-section">
      <h4>Source Organisms (${d.organisms.length})</h4>
      <div class="card-stack">
        ${d.organisms
          .map(
            (o) => `
          <div class="drawer-mini-card">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
              <button type="button" class="link-btn" data-organism="${esc(o.organism_id)}"><em>${esc(o.scientific_name)}</em>${o.sanskrit_name ? ` (${esc(o.sanskrit_name)})` : ""}</button>
              <span class="badge ${o.is_primary_active ? "b-trad" : "b-neutral"}">${o.is_primary_active ? "Primary Active" : "Natural Product Occurrence"}</span>
            </div>
            <div class="card-sub">${esc(o.traditions || o.kingdom)} &middot; Part Used: ${esc(o.part_used)}${o.concentration_notes ? ` &middot; ${esc(o.concentration_notes)}` : ""}</div>
          </div>`
          )
          .join("") || `<p class="muted">No organisms linked.</p>`}
      </div>
    </div>

    ${formsHtml}

    <div class="drawer-section">
      <h4>Protein Targets and Repurposing Associations (${d.targets_and_repurposing.length})</h4>
      ${targetsHtml}
    </div>
  `;
  renderDrawer("Compound Provenance Dossier", c.preferred_name, html);
}

async function openOrganismDossier(identifier, pushHistory = true) {
  if (pushHistory && state.currentDrawerEntry) {
    state.drawerHistory.push(state.currentDrawerEntry);
  }
  state.currentDrawerEntry = { type: "organism", id: identifier };
  renderDrawer("Organism Monograph", identifier, renderLoadingHtml("Loading Organism Monograph", "Fetching vernacular translations, formulations, and phytochemicals..."));

  let d;
  try {
    d = await apiGet(`/api/organism/${encodeURIComponent(identifier)}`);
  } catch (_) {
    renderDrawer("Organism Monograph", identifier, `<div class="empty-state">Organism not found.</div>`);
    return;
  }
  const o = d.organism;
  const dg = d.ayurveda_dravyaguna;
  const distinctTraditions = new Set((d.formulations || []).map((f) => f.tradition).filter(Boolean));
  const cleanSciSearch = String(o.scientific_name || "").replace(/\s*\([^)]*\)\s*/g, " ").trim();

  const html = `
    <div class="drawer-section">
      <div class="badge-row">
        <span class="badge b-trad">${esc(o.kingdom)}</span>
        ${o.family ? `<span class="badge b-neutral">${esc(o.family)}</span>` : ""}
        ${o.conservation_status ? `<span class="badge b-neutral">${esc(o.conservation_status)}</span>` : ""}
        ${dg && dg.shodhana_required ? `<span class="badge b-critical_toxic_raw">Mandatory Shodhana</span>` : ""}
      </div>
      <div class="drawer-jump-bar">
        <button type="button" class="btn-ghost btn-compact" data-jump-remedy-q="${esc(cleanSciSearch)}">View in Classical Formulations &rarr;</button>
        ${distinctTraditions.size >= 2 ? `<button type="button" class="btn-ghost btn-compact" data-concordance="${esc(cleanSciSearch)}">Compare Across ${distinctTraditions.size} Cultures &rarr;</button>` : ""}
        ${dg ? `<button type="button" class="btn-ghost btn-compact" data-jump-ayurveda="${esc(dg.sanskrit_name)}">View Ayurveda Dravyaguna &rarr;</button>` : ""}
      </div>
      <p style="font-size:0.88rem;margin:9px 0 0;color:var(--text-secondary);">${esc(o.description || "")}</p>
      ${o.native_regions && o.native_regions.length ? `<p class="card-sub" style="margin-top:6px;">Native Regions: ${esc(o.native_regions.join(", "))}</p>` : ""}
    </div>

    ${dg ? `
    <div class="drawer-section">
      <h4>Ayurveda Dravyaguna Profile (${esc(dg.sanskrit_name)})</h4>
      <div class="detail-grid">
        <div class="detail-item"><span class="lbl">Rasa (Taste)</span><span class="val">${orFallback(dg.rasa)}</span></div>
        <div class="detail-item"><span class="lbl">Guna (Qualities)</span><span class="val">${orFallback(dg.guna)}</span></div>
        <div class="detail-item"><span class="lbl">Virya (Potency)</span><span class="val">${orFallback(dg.virya)}</span></div>
        <div class="detail-item"><span class="lbl">Vipaka (Post-Digestive)</span><span class="val">${orFallback(dg.vipaka)}</span></div>
        <div class="detail-item"><span class="lbl">Dosha Action</span><span class="val">${orFallback(dg.dosha_karma)}</span></div>
        <div class="detail-item"><span class="lbl">Therapeutic Class and Reference</span><span class="val">${orFallback(dg.therapeutic_class)} (${orFallback(dg.api_reference)})</span></div>
      </div>
    </div>` : ""}

    <div class="drawer-section">
      <h4>Multilingual Vernacular Names (${d.vernacular_names.length})</h4>
      <div class="chip-row">
        ${d.vernacular_names
          .map((v) => `<span class="cc-trans-pill"><strong>${esc(v.vernacular_name)}</strong> <span class="cc-lang">${esc(v.language)} &middot; ${esc(v.tradition)}</span></span>`)
          .join("") || `<p class="muted">None recorded.</p>`}
      </div>
    </div>

    <div class="drawer-section">
      <h4>Classical Formulations (${d.formulations.length})</h4>
      <div class="card-stack">
        ${d.formulations
          .map(
            (f) => `
          <div class="drawer-mini-card">
            <div class="badge-row" style="margin-bottom:5px;">
              <button type="button" class="badge b-trad badge-clickable" data-jump-tradition="${esc(f.tradition)}" data-jump-query="${esc(cleanSciSearch)}">${esc(f.tradition)}</button>
              <span class="badge b-${esc(f.safety_severity)}">${esc(safetyLabel(f.safety_severity))}</span>
              <span class="badge b-neutral">${esc(evidenceLabel(f.evidence_tier))}</span>
            </div>
            <strong style="font-size:0.9rem;">${esc(f.name)}</strong>
            <div class="card-sub" style="margin-top:4px;"><strong>Diseases and Clinical Mapping:</strong> ${orFallback(f.modern_symptom_mapping)}</div>
            <div class="card-sub"><strong>Traditional Indication:</strong> ${esc(f.traditional_indication)}</div>
            <div class="card-sub"><strong>Part Used and Preparation:</strong> ${esc(f.part_used)}: ${esc(f.preparation_method)}</div>
            ${f.processing_required ? `<div class="card-sub"><strong>Processing Rule:</strong> ${esc(f.processing_required)}</div>` : ""}
            <div class="card-sub"><strong>Anupana Vehicle and Dosage:</strong> ${orFallback(f.vehicle_anupana)} | ${orFallback(f.traditional_dosage_reference)}</div>
            ${f.toxicity_and_contraindications ? `<div class="alert-box ${f.safety_severity === "high" || f.safety_severity === "critical_toxic_raw" ? "danger" : f.safety_severity === "low" ? "low-note" : ""}" style="margin-top:7px;"><strong>Safety:</strong> ${esc(f.toxicity_and_contraindications)}</div>` : ""}
          </div>`
          )
          .join("") || `<p class="muted">No formulations recorded.</p>`}
      </div>
    </div>

    <div class="drawer-section">
      <h4>Natural Products and Phytochemicals (${d.compounds.length} shown)</h4>
      <div class="chip-row">
        ${d.compounds
          .map(
            (c) => `<button type="button" class="comp-chip" data-compound="${esc(c.inchikey)}">${esc(c.preferred_name)}${c.is_primary_active ? " (Primary)" : ""}${c.target_count ? ` &middot; ${c.target_count} target${c.target_count === 1 ? "" : "s"}` : ""}</button>`
          )
          .join("") || `<p class="muted">No compounds linked.</p>`}
      </div>
    </div>
  `;
  const heading = dg ? `${dg.sanskrit_name} (${o.scientific_name})` : o.scientific_name;
  renderDrawer("Organism Monograph", heading, html);
}

/* ==================== TAB SWITCHING AND EVENTS ==================== */
function switchTab(tabId) {
  state.activeTab = tabId;
  const meta = VIEW_METADATA[tabId] || VIEW_METADATA.remedies;
  document.getElementById("viewTitle").textContent = meta.title;
  document.getElementById("viewSubtitle").textContent = meta.subtitle;

  document.querySelectorAll(".nav-item").forEach((btn) => {
    const active = btn.dataset.tab === tabId;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  });
  document.querySelectorAll(".panel").forEach((p) => {
    p.classList.toggle("active", p.id === `panel-${tabId}`);
  });

  if (window.scrollY > 240) {
    window.scrollTo({ top: 0, behavior: "auto" });
  }

  if (!state.loadedTabs.has(tabId)) {
    state.loadedTabs.add(tabId);
    if (tabId === "remedies") loadRemedies();
    if (tabId === "ayurveda") loadAyurveda();
    if (tabId === "concordance") loadConcordance();
    if (tabId === "cross") loadCross();
    if (tabId === "repurposing") loadRepurposing();
  }
}

document.addEventListener("DOMContentLoaded", () => {
  initTheme();
  if (window.EthnoStaticEngine && typeof window.EthnoStaticEngine.setProgressListener === "function") {
    window.EthnoStaticEngine.setProgressListener((msg) => {
      const sub = document.getElementById("initialLoaderSub");
      if (sub) sub.textContent = msg;
      const meta = document.getElementById("remedyMeta");
      if (meta && !state.remedyIndex) meta.textContent = msg;
    });
  }
  loadStats().then(() => loadLlmStatus());
  switchTab("remedies");

  document.getElementById("llmRecheckBtn").addEventListener("click", loadLlmStatus);

  // Sidebar navigation and coverage stat shortcuts
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  });
  document.querySelectorAll("[data-jump-tab]").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.dataset.jumpTab));
  });

  // Formulations filters
  document.getElementById("remedyQ").addEventListener("input", debounce(loadRemedies));
  document.getElementById("remedyClearQ").addEventListener("click", () => {
    document.getElementById("remedyQ").value = "";
    loadRemedies();
  });
  document.getElementById("remedyResetBtn").addEventListener("click", () => {
    document.getElementById("remedyQ").value = "";
    state.selectedTradition = "all";
    state.selectedKingdom = "all";
    document.getElementById("safetySelect").value = "all";
    document.getElementById("shodhanaToggle").checked = false;
    document.querySelectorAll("#traditionPills .filter-pill").forEach((b) =>
      b.classList.toggle("active", b.dataset.tradition === "all")
    );
    document.querySelectorAll("#kingdomPills .seg-btn").forEach((b) =>
      b.classList.toggle("active", b.dataset.kingdom === "all")
    );
    loadRemedies();
  });

  document.getElementById("traditionPills").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-tradition]");
    if (!btn) return;
    state.selectedTradition = btn.dataset.tradition;
    document.querySelectorAll("#traditionPills .filter-pill").forEach((b) =>
      b.classList.toggle("active", b === btn)
    );
    requestAnimationFrame(() => loadRemedies());
  });

  document.getElementById("kingdomPills").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-kingdom]");
    if (!btn) return;
    state.selectedKingdom = btn.dataset.kingdom;
    document.querySelectorAll("#kingdomPills .seg-btn").forEach((b) =>
      b.classList.toggle("active", b === btn)
    );
    requestAnimationFrame(() => loadRemedies());
  });

  document.getElementById("safetySelect").addEventListener("change", loadRemedies);
  document.getElementById("shodhanaToggle").addEventListener("change", loadRemedies);

  // Ayurveda Dravyaguna filters
  document.getElementById("ayurQ").addEventListener("input", debounce(loadAyurveda));
  document.getElementById("ayurDosha").addEventListener("change", loadAyurveda);
  document.getElementById("ayurShodhana").addEventListener("change", loadAyurveda);
  document.getElementById("ayurClassPills").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-class]");
    if (!btn) return;
    state.selectedAyurClass = btn.dataset.class;
    document.querySelectorAll("#ayurClassPills .filter-pill").forEach((b) =>
      b.classList.toggle("active", b === btn)
    );
    loadAyurveda();
  });
  document.getElementById("ayurViryaPills").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-virya]");
    if (!btn) return;
    state.selectedAyurVirya = btn.dataset.virya;
    document.querySelectorAll("#ayurViryaPills .seg-btn").forEach((b) =>
      b.classList.toggle("active", b === btn)
    );
    loadAyurveda();
  });
  document.getElementById("ayurResetBtn").addEventListener("click", () => {
    document.getElementById("ayurQ").value = "";
    state.selectedAyurClass = "all";
    state.selectedAyurVirya = "all";
    document.getElementById("ayurDosha").value = "all";
    document.getElementById("ayurShodhana").checked = false;
    document.querySelectorAll("#ayurClassPills .filter-pill").forEach((b) =>
      b.classList.toggle("active", b.dataset.class === "all")
    );
    document.querySelectorAll("#ayurViryaPills .seg-btn").forEach((b) =>
      b.classList.toggle("active", b.dataset.virya === "all")
    );
    loadAyurveda();
  });

  // Cross-Cultural Concordance filters
  document.getElementById("ccQ").addEventListener("input", debounce(() => {
    const cur = document.getElementById("ccQ").value.trim().toLowerCase();
    document.querySelectorAll("#ccQuickPills .filter-pill").forEach((b) =>
      b.classList.toggle("active", b.dataset.ccQ.toLowerCase() === cur)
    );
    loadConcordance();
  }));
  document.getElementById("ccMinTrad").addEventListener("change", loadConcordance);
  document.getElementById("ccQuickPills").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-cc-q]");
    if (!btn) return;
    document.getElementById("ccQ").value = btn.dataset.ccQ;
    document.querySelectorAll("#ccQuickPills .filter-pill").forEach((b) =>
      b.classList.toggle("active", b === btn)
    );
    loadConcordance();
  });

  // Cross-tradition molecules filters
  document.getElementById("crossQ").addEventListener("input", debounce(loadCross));
  document.getElementById("crossMinTrad").addEventListener("change", loadCross);
  document.getElementById("crossPrimaryOnly").addEventListener("change", loadCross);

  // Repurposing filters
  document.getElementById("repQ").addEventListener("input", debounce(loadRepurposing));
  document.getElementById("repScore").addEventListener("input", debounce(loadRepurposing, 120));
  document.getElementById("repPrimaryOnly").addEventListener("change", loadRepurposing);

  // Query and Database Sandbox
  document.getElementById("askBtn").addEventListener("click", runAsk);
  document.getElementById("askQ").addEventListener("keydown", (e) => {
    if (e.key === "Enter") runAsk();
  });
  document.getElementById("sqlBtn").addEventListener("click", runSQL);
  document.getElementById("sqlInput").addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") runSQL();
  });
  document.querySelectorAll("#askSamples .filter-pill").forEach((b) =>
    b.addEventListener("click", () => {
      document.getElementById("askQ").value = b.dataset.q;
      runAsk();
    })
  );
  document.querySelectorAll("#sqlSamples .filter-pill").forEach((b) =>
    b.addEventListener("click", () => {
      document.getElementById("sqlInput").value = b.dataset.sql;
      runSQL();
    })
  );

  // Drawer interactions
  document.getElementById("drawerClose").addEventListener("click", closeDrawer);
  document.getElementById("drawerBackdrop").addEventListener("click", closeDrawer);
  document.getElementById("drawerBackBtn").addEventListener("click", () => {
    const prev = state.drawerHistory.pop();
    if (!prev) return;
    if (prev.type === "compound") openCompoundDossier(prev.id, false);
    if (prev.type === "organism") openOrganismDossier(prev.id, false);
  });

  // Keyboard shortcuts: / focuses active search bar, Escape closes drawer
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      closeDrawer();
      return;
    }
    if (e.key === "/" && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) {
      const searchIds = {
        remedies: "remedyQ",
        ayurveda: "ayurQ",
        concordance: "ccQ",
        cross: "crossQ",
        repurposing: "repQ",
        lab: "askQ",
      };
      const target = document.getElementById(searchIds[state.activeTab]);
      if (target) {
        e.preventDefault();
        target.focus();
      }
    }
  });

  // Floating Back-to-Top button across all tabs
  const scrollTopBtn = document.getElementById("scrollTopBtn");
  let scrollBtnShown = false;
  const updateScrollTopBtn = () => {
    const shouldShow = window.scrollY > 320;
    if (shouldShow !== scrollBtnShown) {
      scrollBtnShown = shouldShow;
      scrollTopBtn.classList.toggle("visible", shouldShow);
    }
  };
  window.addEventListener("scroll", updateScrollTopBtn, { passive: true });
  scrollTopBtn.addEventListener("click", () => {
    window.scrollTo({ top: 0, behavior: "smooth" });
  });

  // Cross-tab jump helper functions
  function jumpToFormulations({ query = "", tradition = "all" } = {}) {
    closeDrawer();
    document.getElementById("remedyQ").value = query;
    state.selectedTradition = tradition || "all";
    state.selectedKingdom = "all";
    document.getElementById("safetySelect").value = "all";
    document.getElementById("shodhanaToggle").checked = false;
    document.querySelectorAll("#traditionPills .filter-pill").forEach((b) =>
      b.classList.toggle("active", b.dataset.tradition === state.selectedTradition)
    );
    document.querySelectorAll("#kingdomPills .seg-btn").forEach((b) =>
      b.classList.toggle("active", b.dataset.kingdom === "all")
    );
    state.loadedTabs.add("remedies");
    switchTab("remedies");
    loadRemedies();
  }

  function jumpToAyurveda(query = "") {
    closeDrawer();
    document.getElementById("ayurQ").value = query;
    state.selectedAyurClass = "all";
    state.selectedAyurVirya = "all";
    document.getElementById("ayurDosha").value = "all";
    document.getElementById("ayurShodhana").checked = false;
    document.querySelectorAll("#ayurClassPills .filter-pill").forEach((b) =>
      b.classList.toggle("active", b.dataset.class === "all")
    );
    document.querySelectorAll("#ayurViryaPills .seg-btn").forEach((b) =>
      b.classList.toggle("active", b.dataset.virya === "all")
    );
    state.loadedTabs.add("ayurveda");
    switchTab("ayurveda");
    loadAyurveda();
  }

  function jumpToRepurposing(query = "") {
    closeDrawer();
    document.getElementById("repQ").value = query;
    const slider = document.getElementById("repScore");
    if (slider && Number(slider.value) > 0.45) {
      slider.value = "0.40";
    }
    document.getElementById("repPrimaryOnly").checked = false;
    state.loadedTabs.add("repurposing");
    switchTab("repurposing");
    loadRepurposing();
  }

  // Delegated clicks for dossier jumps, cross-tab filters, concordance jumps, and copy buttons
  document.body.addEventListener("click", (e) => {
    const copyBtn = e.target.closest("[data-copy]");
    if (copyBtn) {
      navigator.clipboard?.writeText(copyBtn.dataset.copy).then(() => {
        const orig = copyBtn.textContent;
        copyBtn.textContent = "Copied";
        setTimeout(() => {
          copyBtn.textContent = orig;
        }, 1200);
      });
      return;
    }
    const jumpTrad = e.target.closest("[data-jump-tradition]");
    if (jumpTrad) {
      jumpToFormulations({
        tradition: jumpTrad.dataset.jumpTradition,
        query: jumpTrad.dataset.jumpQuery || "",
      });
      return;
    }
    const jumpRemQ = e.target.closest("[data-jump-remedy-q]");
    if (jumpRemQ) {
      jumpToFormulations({ query: jumpRemQ.dataset.jumpRemedyQ, tradition: "all" });
      return;
    }
    const jumpAyur = e.target.closest("[data-jump-ayurveda]");
    if (jumpAyur) {
      jumpToAyurveda(jumpAyur.dataset.jumpAyurveda);
      return;
    }
    const jumpRep = e.target.closest("[data-jump-repurposing]");
    if (jumpRep) {
      jumpToRepurposing(jumpRep.dataset.jumpRepurposing);
      return;
    }
    const ccEl = e.target.closest("[data-concordance]");
    if (ccEl) {
      closeDrawer();
      document.getElementById("ccQ").value = ccEl.dataset.concordance;
      document.getElementById("ccMinTrad").value = "2";
      document.querySelectorAll("#ccQuickPills .filter-pill").forEach((b) => b.classList.remove("active"));
      state.loadedTabs.add("concordance");
      switchTab("concordance");
      loadConcordance();
      return;
    }
    const compEl = e.target.closest("[data-compound]");
    if (compEl) {
      openCompoundDossier(compEl.dataset.compound);
      return;
    }
    const orgEl = e.target.closest("[data-organism]");
    if (orgEl) {
      openOrganismDossier(orgEl.dataset.organism);
    }
  });
});
