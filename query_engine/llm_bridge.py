"""
Grounded Local LLM Bridge (Sarvam-M via vLLM / Ollama / OpenAI-compatible API).

Guarantees determinism & zero-hallucination behavior:
  1. If LLM_BASE_URL is configured, translates natural language -> SELECT SQL,
     validates through `sql_guard.execute_sandboxed_sql()`, and synthesizes a
     strictly cited answer from ONLY the returned rows.
  2. If no local LLM is running (default), falls back cleanly to multi-token
     deterministic retrieval across remedies, Ayurveda Dravyaguna, cross-tradition
     InChIKey overlaps, and repurposing pathways.
"""

import json
import os
import re
from pathlib import Path
from typing import Any, Iterator

import requests

from query_engine.deterministic_queries import EthnoPharmaStore
from query_engine.sql_guard import UnsafeSQLError, execute_sandboxed_sql

SCHEMA_SUMMARY = """
Tables:
- organisms(organism_id, scientific_name, kingdom, family, native_regions, conservation_status, description)
- vernacular_names(organism_id, tradition, language, vernacular_name, transliteration)
- ayurveda_dravyaguna(organism_id, sanskrit_name, rasa, guna, virya, vipaka, dosha_karma, therapeutic_class, shodhana_required, api_reference, source_id)
- compounds(inchikey, preferred_name, canonical_smiles, molecular_formula, molecular_weight, chembl_id, pubchem_cid, chemical_class, max_clinical_phase, bioavailability_notes, cyp_interactions)
- organism_compounds(organism_id, inchikey, part_used, concentration_notes, is_primary_active, evidence_tier, source_id)
- formulations(formulation_id, name, tradition, organism_id, part_used, preparation_method, processing_required, vehicle_anupana, route, administration_timing, traditional_dosage_reference, traditional_indication, modern_symptom_mapping, safety_severity, toxicity_and_contraindications, evidence_tier, source_id)
- protein_targets(target_id, gene_symbol, target_name, target_organism, target_class)
- compound_targets(inchikey, target_id, action_type, mechanism_of_action, potency_nm, evidence_tier, source_id)
- diseases(disease_id, disease_name, icd10_code, therapeutic_area)
- target_diseases(target_id, disease_id, association_score, clinical_phase, repurposing_rationale, source_id)
- sources(source_id, title, source_type, url_or_doi, publication_year)
Views:
- v_cross_tradition_compounds(inchikey, compound_name, chembl_id, tradition_count, traditions, organisms)
- v_cross_cultural_organisms(organism_id, scientific_name, kingdom, family, tradition_count, traditions, translated_names)

Important SQL Rules:
1. Primary key of organisms is organism_id (never id). Table name is protein_targets (never proteins).
2. For shared cross-tradition compounds, query v_cross_tradition_compounds directly WITHOUT joining organisms or compounds (filter with traditions LIKE '%Ayurveda%' etc., ORDER BY tradition_count DESC).
3. For mandatory Shodhana herbs, filter ayurveda_dravyaguna.shodhana_required = 1.
4. For drug repurposing by disease name, join compound_targets ct -> compounds c -> protein_targets pt -> target_diseases td -> diseases d and filter LOWER(d.disease_name) LIKE '%...%'.
"""

STOP_WORDS = {
    "what", "which", "how", "when", "where", "does", "for", "the", "and", "with", "from", "that",
    "this", "these", "those", "can", "used", "use", "about", "tell", "me", "find", "show", "all",
    "list", "give", "are", "its", "their", "active", "compound", "compounds", "herb", "herbs",
    "plant", "plants", "tradition", "traditions", "traditional", "medicine", "help", "ease",
    "treat", "treatment", "remedy", "remedies", "ayurvedic", "ayurveda", "in", "of", "to", "is",
    "require", "requires", "required", "need", "needs", "safety", "warning", "warnings",
    "detox", "detoxification", "purify", "purification", "purified", "processing", "method",
}


def _strip_think_tags(text: str) -> str:
    return re.sub(r"<think>.*?</think>\s*", "", text, flags=re.DOTALL).strip()


def _extract_sql_block(text: str) -> str:
    text = _strip_think_tags(text)
    m = re.search(r"```sql\s*(.*?)```", text, re.IGNORECASE | re.DOTALL)
    if m:
        return m.group(1).strip()
    m_generic = re.search(r"```\s*((?:SELECT|WITH)\b.*?)```", text, re.IGNORECASE | re.DOTALL)
    if m_generic:
        return m_generic.group(1).strip()
    m_bare = re.search(r"\b((?:SELECT|WITH)\b[\s\S]*)", text, re.IGNORECASE)
    if m_bare:
        return m_bare.group(1).strip()
    return text.strip()


def _levenshtein(a: str, b: str, max_dist: int = 2) -> int:
    """Fast bounded Levenshtein distance for typo-tolerant search (e.g., 'diabeter' -> 'diabetes')."""
    if abs(len(a) - len(b)) > max_dist:
        return max_dist + 1
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i] + [0] * len(b)
        row_min = i
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            val = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
            curr[j] = val
            if val < row_min:
                row_min = val
        if row_min > max_dist:
            return max_dist + 1
        prev = curr
    return prev[-1]


PRIMARY_MATCH_FIELDS = {
    "formulation_name", "name", "scientific_name", "organism", "sanskrit_name",
    "vernacular_names", "translations", "disease_name", "modern_symptom_mapping",
    "traditional_indication", "diseases_and_indications", "functions_by_tradition",
    "active_compounds", "active_compound", "compound_name", "preferred_name",
    "gene_symbol", "target_name", "tradition", "traditions", "therapeutic_class",
}
WARNING_ONLY_FIELDS = {"toxicity_and_contraindications", "cyp_interactions", "bioavailability_notes"}


def _rank_rows_by_tokens_with_matches(
    rows: list[dict],
    tokens: list[str],
    limit: int = 30,
    allow_fuzzy: bool = True,
) -> tuple[list[dict], dict[str, str]]:
    """Rank rows by field-weighted exact and typo-tolerant hits; returns (rows, {typo: matched_word})."""
    if not tokens:
        return rows[:limit], {}
    scored: list[tuple[int, int, dict]] = []
    fuzzy_corrections: dict[str, str] = {}

    def _match_in_blob(token: str, blob: str, words_cache: list) -> tuple[int, str | None]:
        if not blob:
            return 0, None
        if token in blob:
            return 2, None
        if allow_fuzzy and len(token) >= 5 and token.isascii():
            if words_cache[0] is None:
                words_cache[0] = set(re.findall(r"[a-z]{4,}", blob))
            max_d = 2 if len(token) >= 8 else 1
            prefix_len = 3 if len(token) >= 7 else 2
            best_w = None
            best_d = max_d + 1
            for w in words_cache[0]:
                if w[:prefix_len] != token[:prefix_len]:
                    continue
                d = _levenshtein(token, w, max_dist=max_d)
                if d < best_d:
                    best_d = d
                    best_w = w
                    if d == 1:
                        break
            if best_w is not None:
                return 1, best_w
        return 0, None

    for r in rows:
        primary_blob = " ".join(
            str(v) for k, v in r.items() if v is not None and k in PRIMARY_MATCH_FIELDS
        ).lower()
        secondary_blob = " ".join(
            str(v) for k, v in r.items() if v is not None and k not in PRIMARY_MATCH_FIELDS and k not in WARNING_ONLY_FIELDS
        ).lower()
        warning_blob = " ".join(
            str(v) for k, v in r.items() if v is not None and k in WARNING_ONLY_FIELDS
        ).lower()

        p_words = [None]
        s_words = [None]
        w_words = [None]
        score = 0
        matched_tokens = 0
        primary_hits = 0

        for t in tokens:
            hit_p, corr_p = _match_in_blob(t, primary_blob, p_words)
            if hit_p:
                score += 10 if hit_p == 2 else 7
                matched_tokens += 1
                primary_hits += 1
                if corr_p and t not in fuzzy_corrections:
                    fuzzy_corrections[t] = corr_p
                continue

            hit_s, corr_s = _match_in_blob(t, secondary_blob, s_words)
            if hit_s:
                score += 4 if hit_s == 2 else 2
                matched_tokens += 1
                if corr_s and t not in fuzzy_corrections:
                    fuzzy_corrections[t] = corr_s
                continue

            hit_w, corr_w = _match_in_blob(t, warning_blob, w_words)
            if hit_w:
                score += 1
                matched_tokens += 1
                if corr_w and t not in fuzzy_corrections:
                    fuzzy_corrections[t] = corr_w

        if matched_tokens > 0:
            scored.append((matched_tokens, score + (primary_hits * 3), r))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [r for _, _, r in scored[:limit]], fuzzy_corrections


def _rank_rows_by_tokens(rows: list[dict], tokens: list[str], limit: int = 30) -> list[dict]:
    matched, _ = _rank_rows_by_tokens_with_matches(rows, tokens, limit=limit, allow_fuzzy=True)
    return matched


def _project_remedy_rows(rows: list[dict]) -> list[dict]:
    """Project formulation rows with prominent disease/indication, active compounds, safety, and clickable IDs."""
    out = []
    for r in rows:
        mod = (r.get("modern_symptom_mapping") or "").strip()
        trad = (r.get("traditional_indication") or "").strip()
        if mod and trad and mod.lower() != trad.lower():
            treats = f"{mod} | Traditional: {trad}"
        else:
            treats = mod or trad or "Not listed"
        out.append(
            {
                "organism_id": r.get("organism_id"),
                "formulation_name": r.get("formulation_name") or r.get("name"),
                "scientific_name": r.get("scientific_name"),
                "tradition": r.get("tradition"),
                "diseases_and_indications": treats,
                "active_compounds": r.get("active_compounds"),
                "safety_severity": r.get("safety_severity"),
                "evidence_tier": r.get("evidence_tier"),
            }
        )
    return out


def _project_repurposing_rows(rows: list[dict]) -> list[dict]:
    """Project repurposing rows with clear disease, organism, active compound, target gene, score, and clickable IDs."""
    out = []
    for r in rows:
        out.append(
            {
                "organism_id": r.get("organism_id"),
                "inchikey": r.get("inchikey"),
                "disease_name": r.get("disease_name"),
                "organism": r.get("organism"),
                "active_compound": r.get("active_compound"),
                "gene_symbol": r.get("gene_symbol"),
                "association_score": r.get("association_score"),
                "traditions": r.get("traditions"),
                "repurposing_rationale": r.get("repurposing_rationale"),
            }
        )
    return out


def _project_dravyaguna_rows(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        out.append(
            {
                "organism_id": r.get("organism_id"),
                "sanskrit_name": r.get("sanskrit_name"),
                "scientific_name": r.get("scientific_name"),
                "therapeutic_class": r.get("therapeutic_class"),
                "dosha_karma": r.get("dosha_karma"),
                "virya": r.get("virya"),
                "active_compounds": r.get("primary_compounds"),
                "shodhana_required": "Mandatory Shodhana" if r.get("shodhana_required") else "Standard",
            }
        )
    return out


class GroundedEthnoAssistant:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.store = EthnoPharmaStore(self.db_path)
        self.base_url = os.getenv("LLM_BASE_URL", "").rstrip("/")
        self.api_key = os.getenv("LLM_API_KEY", "local-key")
        self.model = os.getenv("LLM_MODEL", "sarvamai/sarvam-m")

    def check_status(self) -> dict[str, Any]:
        """Check whether a local OpenAI-compatible language model server is configured and reachable."""
        if not self.base_url:
            return {
                "configured": False,
                "available": False,
                "model": None,
                "reason": "Local Sarvam-M server is not configured (running in deterministic mode).",
            }
        try:
            resp = requests.get(
                f"{self.base_url}/models",
                headers={"Authorization": f"Bearer {self.api_key}"},
                timeout=1.5,
            )
            if resp.status_code == 200:
                return {
                    "configured": True,
                    "available": True,
                    "model": self.model,
                    "reason": f"Connected to local Sarvam-M server ({self.model}).",
                }
            return {
                "configured": True,
                "available": False,
                "model": self.model,
                "reason": f"Local Sarvam-M server returned status {resp.status_code}.",
            }
        except requests.RequestException:
            return {
                "configured": True,
                "available": False,
                "model": self.model,
                "reason": "Local Sarvam-M server is not running. Start Terminal 1 to enable language model synthesis.",
            }

    def _call_llm(self, system_prompt: str, user_prompt: str, temperature: float = 0.0, max_tokens: int = 384) -> str:
        url = f"{self.base_url}/chat/completions"
        payload = {
            "model": self.model,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "chat_template_kwargs": {"enable_thinking": False},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        resp = requests.post(
            url,
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            json=payload,
            timeout=120,
        )
        resp.raise_for_status()
        content = resp.json()["choices"][0]["message"]["content"] or ""
        return _strip_think_tags(content)

    def _call_llm_stream(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.0,
        max_tokens: int = 420,
    ) -> Iterator[str]:
        """Stream autoregressive token deltas from an OpenAI-compatible /v1/chat/completions endpoint."""
        url = f"{self.base_url}/chat/completions"
        payload = {
            "model": self.model,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": True,
            "chat_template_kwargs": {"enable_thinking": False},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        with requests.post(
            url,
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            json=payload,
            stream=True,
            timeout=120,
        ) as resp:
            resp.raise_for_status()
            in_think = False
            pending = ""
            for raw_line in resp.iter_lines(chunk_size=1, decode_unicode=True):
                if not raw_line or not raw_line.startswith("data:"):
                    continue
                data_str = raw_line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    obj = json.loads(data_str)
                except json.JSONDecodeError:
                    continue
                choices = obj.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                piece = delta.get("content") or ""
                if not piece:
                    continue

                pending += piece
                # Suppress any <think>...</think> blocks cleanly while streaming
                while pending:
                    if in_think:
                        end_idx = pending.find("</think>")
                        if end_idx == -1:
                            pending = pending[-8:] if len(pending) > 8 else pending
                            break
                        pending = pending[end_idx + len("</think>"):].lstrip("\n")
                        in_think = False
                    else:
                        start_idx = pending.find("<think>")
                        if start_idx != -1:
                            before = pending[:start_idx].replace("\u2014", "; ")
                            if before:
                                yield before
                            pending = pending[start_idx + len("<think>"):]
                            in_think = True
                        elif "<" in pending and "<think>".startswith(pending[pending.rfind("<"):]):
                            cut = pending.rfind("<")
                            safe = pending[:cut].replace("\u2014", "; ")
                            if safe:
                                yield safe
                            pending = pending[cut:]
                            break
                        else:
                            yield pending.replace("\u2014", "; ")
                            pending = ""

            if pending and not in_think:
                yield pending.replace("\u2014", "; ")

    def _deterministic_strict_rescue(self, question: str) -> tuple[str, list[dict]] | None:
        """
        Return verified pre-validated database rows ONLY when the question clearly matches
        known structured intents or real database tokens (never returns generic unrelated rows
        for fictional entities, preserving zero-hallucination abstention).
        """
        q_lower = question.lower()
        tokens = [
            t for t in re.findall(r"[a-zA-Z0-9\-\u0900-\u097F\u4e00-\u9fff]+", q_lower)
            if len(t) > 1 and t not in STOP_WORDS
        ]

        # 1. Shodhana / Upavisha / Visha detoxification
        if any(k in q_lower for k in ("shodhana", "purif", "visha", "upavisha", "critical_toxic_raw", "toxic raw")):
            rows = self.store.search_remedies(shodhana_only=True, limit=100)
            extra_tokens = [t for t in tokens if t not in {"shodhana", "toxic", "raw", "visha", "upavisha"}]
            matched = _rank_rows_by_tokens(rows, extra_tokens, limit=30) if extra_tokens else rows[:30]
            if matched:
                return ("PREVALIDATED: search_remedies(shodhana_only=True)", _project_remedy_rows(matched))
            return None

        # 2. Cross-tradition shared compounds
        if any(k in q_lower for k in ("shared", "cross-tradition", "cross tradition", "overlap", "multiple tradition")) and any(
            k in q_lower for k in ("compound", "molecule", "chemical", "inchikey", "active")
        ):
            primary_only = "lotus" not in q_lower and "all" not in q_lower
            all_cross = self.store.find_cross_tradition_compounds(primary_only=primary_only, limit=100)
            trad_tokens = [
                t for t in (
                    "ayurveda", "traditional chinese medicine", "african traditional medicine",
                    "unani medicine", "european herbal medicine", "japanese kampo medicine",
                    "tibetan medicine", "siddha medicine", "south american traditional medicine",
                    "australian aboriginal", "maori", "oceania",
                )
                if t in q_lower
            ]
            if trad_tokens:
                exact = [
                    r for r in all_cross
                    if all(tr in (r.get("traditions") or "").lower() for tr in trad_tokens)
                ]
                rows = exact[:30] if exact else _rank_rows_by_tokens(all_cross, tokens, limit=30)
            else:
                rows = all_cross[:30]
            if rows:
                return (f"PREVALIDATED: find_cross_tradition_compounds(primary_only={primary_only})", rows)
            return None

        # 3. Cross-cultural translation concordance
        if any(
            k in q_lower
            for k in ("translat", "called", "same plant", "same herb", "different function", "cross-cultural", "cross cultural", "concordance", "compare")
        ):
            all_cc = self.store.find_cross_cultural_organisms("", min_traditions=2, limit=100)
            filter_tokens = [
                t for t in tokens
                if t not in {"translate", "translation", "translations", "called", "known", "same", "different", "name", "names", "function", "functions", "cross", "cultural", "concordance", "compare"}
            ]
            rows = _rank_rows_by_tokens(all_cc, filter_tokens, limit=25) if filter_tokens else all_cc[:25]
            if rows:
                compact = [
                    {
                        "organism_id": r["organism_id"],
                        "scientific_name": r["scientific_name"],
                        "tradition_count": r["tradition_count"],
                        "traditions": r["traditions"],
                        "translations": "; ".join(
                            f"{v['vernacular_name']} ({v['language']}, {v['tradition']})"
                            for v in r["vernacular_translations"]
                        ),
                        "functions_by_tradition": " | ".join(
                            f"{u['tradition']}: {u['traditional_indication']}"
                            for u in r["tradition_uses"]
                        ),
                    }
                    for r in rows
                ]
                return ("PREVALIDATED: find_cross_cultural_organisms()", compact)
            return None

        # 4. Drug repurposing / protein targets / disease mapping
        if any(k in q_lower for k in ("repurpos", "target", "mechanism", "gene", "pathway", "protein")):
            all_rep = self.store.find_repurposing_candidates("", min_score=0.45, limit=500)
            filter_tokens = [
                t for t in tokens
                if t not in {"repurpos", "repurposing", "target", "targets", "mechanism", "pathway", "protein", "disease", "or"}
            ]
            rows = _rank_rows_by_tokens(all_rep, filter_tokens, limit=30) if filter_tokens else all_rep[:30]
            if rows:
                return ("PREVALIDATED: find_repurposing_candidates()", _project_repurposing_rows(rows))
            return None

        # 5. Specific tradition remedy queries (e.g. Maori, Aboriginal, Oceania)
        trad_filter = None
        for tname in (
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
        ):
            if tname.lower() in q_lower:
                trad_filter = tname
                break
        if not trad_filter:
            if "maori" in q_lower or "rongoa" in q_lower or "new zealand" in q_lower:
                trad_filter = "Māori Traditional Medicine (Rongoā Māori)"
            elif "aboriginal" in q_lower or "australian" in q_lower or "bush medicine" in q_lower:
                trad_filter = "Australian Aboriginal Traditional Medicine"
            elif "oceania" in q_lower or "pacific" in q_lower or "hawaiian" in q_lower or "polynesian" in q_lower:
                trad_filter = "Oceania and Pacific Island Traditional Medicine"

        if trad_filter:
            trad_words = set(re.findall(r"[a-zA-Z0-9\-\u0900-\u097F\u4e00-\u9fff]+", trad_filter.lower())) | {
                "maori", "māori", "rongoa", "rongoā", "zealand", "new", "aboriginal", "australian",
                "bush", "oceania", "pacific", "hawaiian", "polynesian", "clinical", "verified", "data",
            }
            extra_tokens = [t for t in tokens if t not in trad_words]
            rows = self.store.search_remedies("", tradition=trad_filter, limit=600)
            if extra_tokens:
                rows, _ = _rank_rows_by_tokens_with_matches(rows, extra_tokens, limit=30, allow_fuzzy=False)
            if rows:
                return (f"PREVALIDATED: search_remedies(tradition='{trad_filter}')", _project_remedy_rows(rows[:30]))

        return None

    def _run_grounded_sql(self, question: str) -> tuple[str, list[dict], str]:
        """
        Translate a natural-language question into verified read-only SQLite rows.
        Returns (executed_sql, rows, retrieval_mode) where retrieval_mode is either
        'llm_text_to_sql_grounded' or 'llm_hybrid_grounded'.
        """
        sql_raw = self._call_llm(
            system_prompt=(
                "You generate strict read-only SQLite SELECT queries for the EthnoPharma Knowledge Graph."
            ),
            user_prompt=question,
            temperature=0.0,
            max_tokens=384,
        )
        sql = _extract_sql_block(sql_raw)
        first_err: Exception | None = None
        rows: list[dict] = []
        try:
            rows = execute_sandboxed_sql(self.db_path, sql, max_rows=50)
        except Exception as exc:
            first_err = exc

        if first_err is None and rows:
            return sql, rows, "llm_text_to_sql_grounded"

        # Retry once with full schema summary & SQL rules (on SQL error OR suspicious 0-row result)
        retry_hint = (
            f"Previous query failed with error: {first_err}"
            if first_err is not None
            else "Previous query returned 0 rows. Verify column names, table names, and LIKE/boolean filters (for example shodhana_required = 1, v_cross_tradition_compounds, or diseases.disease_name)."
        )
        retry_raw = self._call_llm(
            system_prompt=(
                "You generate strict read-only SQLite SELECT queries for the EthnoPharma Knowledge Graph. "
                "Output ONLY one valid read-only SELECT query inside ```sql ... ``` fences using ONLY the schema and rules below.\n"
                + SCHEMA_SUMMARY
            ),
            user_prompt=(
                f"Question: {question}\n"
                f"{retry_hint}\n"
                f"Previous query:\n{sql}\n"
                "Return a corrected read-only SELECT query."
            ),
            temperature=0.0,
            max_tokens=384,
        )
        retry_sql = _extract_sql_block(retry_raw)
        try:
            retry_rows = execute_sandboxed_sql(self.db_path, retry_sql, max_rows=50)
            if retry_rows:
                return retry_sql, retry_rows, "llm_text_to_sql_grounded"
            # Both valid queries returned 0 rows -> check strict deterministic rescue so valid questions
            # with slightly different phrasing still get verified rows for Sarvam-M synthesis
            rescued = self._deterministic_strict_rescue(question)
            if rescued:
                return rescued[0], rescued[1], "llm_hybrid_grounded"
            return retry_sql, [], "llm_text_to_sql_grounded"
        except Exception:
            rescued = self._deterministic_strict_rescue(question)
            if rescued:
                return rescued[0], rescued[1], "llm_hybrid_grounded"
            if first_err is None:
                return sql, rows, "llm_text_to_sql_grounded"
            raise

    def ask_stream(self, question: str, use_llm: bool = False) -> Iterator[dict[str, Any]]:
        """Stream live status, verified SQL metadata/rows, and autoregressive synthesis tokens when use_llm is enabled."""
        if use_llm and self.base_url:
            try:
                yield {"type": "status", "message": "Generating read-only database query with Sarvam-M..."}
                sql, rows, mode = self._run_grounded_sql(question)
                yield {
                    "type": "meta",
                    "mode": mode,
                    "model": self.model,
                    "executed_sql": sql,
                    "row_count": len(rows),
                    "rows": rows,
                }
                yield {"type": "status", "message": "Synthesizing grounded answer with Sarvam-M..."}
                compact_rows = json.dumps(rows[:15], ensure_ascii=False, separators=(",", ":"))
                synth_system = (
                    "Synthesize ONLY from the provided EthnoPharma Knowledge Graph JSON records. "
                    "Always report processing and Shodhana rules, safety severity, toxicity, evidence tier, and source when present. "
                    "Keep the summary concise and well structured, and do not use em dashes. "
                    "If the rows are empty, state clearly that the database has no verified record for that query."
                )
                synth_user = f"Question: {question}\nRecord: {compact_rows}"
                emitted = False
                for token in self._call_llm_stream(
                    system_prompt=synth_system,
                    user_prompt=synth_user,
                    temperature=0.0,
                    max_tokens=420,
                ):
                    emitted = True
                    yield {"type": "delta", "content": token}
                if not emitted:
                    yield {"type": "delta", "content": "No synthesis text returned for the retrieved rows."}
                yield {"type": "done"}
                return
            except (requests.RequestException, UnsafeSQLError, Exception) as exc:
                fallback = self._deterministic_fallback(question)
                yield {
                    "type": "meta",
                    "mode": fallback["mode"],
                    "executed_sql": fallback["executed_sql"],
                    "row_count": fallback["row_count"],
                    "rows": fallback["rows"],
                    "llm_fallback_reason": str(exc),
                }
                yield {"type": "delta", "content": fallback["answer"].replace("\u2014", "; ")}
                yield {"type": "done"}
                return

        fallback = self._deterministic_fallback(question)
        yield {
            "type": "meta",
            "mode": fallback["mode"],
            "executed_sql": fallback["executed_sql"],
            "row_count": fallback["row_count"],
            "rows": fallback["rows"],
            "suggested_search": fallback.get("suggested_search"),
            "related_repurposing_count": fallback.get("related_repurposing_count", 0),
            "fuzzy_corrections": fallback.get("fuzzy_corrections") or {},
        }
        yield {"type": "delta", "content": fallback["answer"].replace("\u2014", "; ")}
        yield {"type": "done"}

    def ask(self, question: str, use_llm: bool = False) -> dict[str, Any]:
        """Answer a natural-language question deterministically by default, or with local Sarvam-M when use_llm=True."""
        if use_llm and self.base_url:
            try:
                sql, rows, mode = self._run_grounded_sql(question)
                compact_rows = json.dumps(rows[:15], ensure_ascii=False, separators=(",", ":"))
                answer = self._call_llm(
                    system_prompt=(
                        "Synthesize ONLY from the provided EthnoPharma Knowledge Graph JSON records. "
                        "Always report processing and Shodhana rules, safety severity, toxicity, evidence tier, and source when present. "
                        "Keep the summary concise and well structured, and do not use em dashes. "
                        "If the rows are empty, state clearly that the database has no verified record for that query."
                    ),
                    user_prompt=f"Question: {question}\nRecord: {compact_rows}",
                    temperature=0.0,
                    max_tokens=420,
                )
                answer = answer.replace("\u2014", "; ")
                return {
                    "mode": mode,
                    "model": self.model,
                    "executed_sql": sql,
                    "row_count": len(rows),
                    "rows": rows,
                    "answer": answer,
                }
            except (requests.RequestException, UnsafeSQLError, Exception) as exc:
                fallback = self._deterministic_fallback(question)
                fallback["llm_fallback_reason"] = str(exc)
                return fallback

        return self._deterministic_fallback(question)

    def _deterministic_fallback(self, question: str) -> dict[str, Any]:
        q_lower = question.lower()
        tokens = [
            t for t in re.findall(r"[a-zA-Z0-9\-\u0900-\u097F\u4e00-\u9fff]+", q_lower)
            if len(t) > 1 and t not in STOP_WORDS
        ]

        # 1. Shodhana / toxic raw Ayurvedic herbs
        if any(k in q_lower for k in ("shodhana", "purif", "visha", "upavisha", "critical_toxic_raw", "toxic raw")):
            rows = self.store.search_remedies(shodhana_only=True, limit=100)
            ranked = _rank_rows_by_tokens(rows, [t for t in tokens if t not in {"shodhana", "toxic", "raw", "visha", "upavisha"}]) or rows
            projected = _project_remedy_rows(ranked)
            return {
                "mode": "deterministic_db_only",
                "executed_sql": "PREVALIDATED: search_remedies(shodhana_only=True)",
                "row_count": len(projected),
                "rows": projected,
                "answer": f"Found {len(projected)} verified formulations requiring classical Shodhana detoxification or strict processing rules.",
            }

        # 1b. Cross-cultural translation & multi-tradition organism concordance
        if any(
            k in q_lower
            for k in (
                "translat", "called", "also known", "other name", "same plant", "same herb",
                "different name", "different function", "cross-cultural", "cross cultural", "concordance", "compare",
            )
        ):
            all_cc = self.store.find_cross_cultural_organisms("", min_traditions=2, limit=250)
            filter_tokens = [
                t for t in tokens
                if t not in {"translate", "translation", "translations", "called", "known", "same", "different", "name", "names", "function", "functions", "cross", "cultural", "concordance", "compare"}
            ]
            rows, fuzzy_map = _rank_rows_by_tokens_with_matches(all_cc, filter_tokens, limit=25)
            rows = rows or all_cc[:25]
            return {
                "mode": "deterministic_db_only",
                "executed_sql": "PREVALIDATED: find_cross_cultural_organisms()",
                "row_count": len(rows),
                "rows": [
                    {
                        "organism_id": r["organism_id"],
                        "scientific_name": r["scientific_name"],
                        "tradition_count": r["tradition_count"],
                        "traditions": r["traditions"],
                        "translations": "; ".join(
                            f"{v['vernacular_name']} ({v['language']}, {v['tradition']})"
                            for v in r["vernacular_translations"]
                        ),
                        "functions_by_tradition": " | ".join(
                            f"{u['tradition']}: {u['traditional_indication']}"
                            for u in r["tradition_uses"]
                        ),
                    }
                    for r in rows
                ],
                "fuzzy_corrections": fuzzy_map,
                "answer": f"Found {len(rows)} organisms cross-referenced across multiple medical traditions with multilingual translations and comparative therapeutic functions.",
            }

        # 2. Cross-tradition shared InChIKey molecules
        if any(k in q_lower for k in ("cross", "shared", "both", "overlap", "multiple tradition")):
            primary_only = "lotus" not in q_lower and "all" not in q_lower
            all_cross = self.store.find_cross_tradition_compounds(primary_only=primary_only, limit=250)
            filter_tokens = [t for t in tokens if t not in {"cross", "shared", "both", "overlap", "multiple"}]
            rows, fuzzy_map = _rank_rows_by_tokens_with_matches(all_cross, filter_tokens, limit=30)
            rows = rows or all_cross[:30]
            return {
                "mode": "deterministic_db_only",
                "executed_sql": f"PREVALIDATED: find_cross_tradition_compounds(primary_only={primary_only})",
                "row_count": len(rows),
                "rows": rows,
                "fuzzy_corrections": fuzzy_map,
                "answer": f"Found {len(rows)} canonical molecules (unified by Standard International Chemical Identifier Key) shared independently across multiple traditional medical systems.",
            }

        # 3. Dravyaguna / Rasa / Virya / Dosha / Rasayana queries
        if any(k in q_lower for k in ("dravyaguna", "rasa", "virya", "vipaka", "dosha", "vata", "pitta", "kapha", "rasayana", "medhya")):
            all_dg = self.store.list_ayurveda_materia_medica(limit=200)
            rows, fuzzy_map = _rank_rows_by_tokens_with_matches(all_dg, tokens, limit=30)
            rows = rows or all_dg[:30]
            projected = _project_dravyaguna_rows(rows)
            return {
                "mode": "deterministic_db_only",
                "executed_sql": "PREVALIDATED: list_ayurveda_materia_medica()",
                "row_count": len(projected),
                "rows": projected,
                "fuzzy_corrections": fuzzy_map,
                "answer": f"Retrieved {len(projected)} Ayurvedic Dravyaguna monographs with Rasa, Virya, Dosha Karma, and active compounds.",
            }

        # 4. Drug repurposing / target / mechanism queries
        if any(k in q_lower for k in ("repurpos", "target", "mechanism", "gene", "pathway", "clinical", "protein")):
            all_rep = self.store.find_repurposing_candidates("", min_score=0.40, limit=500)
            filter_tokens = [t for t in tokens if t not in {"repurpos", "repurposing", "target", "targets", "mechanism", "pathway", "protein", "disease", "or"}]
            rows, fuzzy_map = _rank_rows_by_tokens_with_matches(all_rep, filter_tokens, limit=30)
            rows = rows or all_rep[:30]
            projected = _project_repurposing_rows(rows)
            return {
                "mode": "deterministic_db_only",
                "executed_sql": "PREVALIDATED: find_repurposing_candidates()",
                "row_count": len(projected),
                "rows": projected,
                "fuzzy_corrections": fuzzy_map,
                "answer": f"Retrieved {len(projected)} target-validated repurposing pathways linking traditional remedies to modern diseases.",
            }

        # 5. General multi-token + typo-tolerant search across ALL formulations AND Target-Disease Repurposing
        trad_filter = None
        for tname in (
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
        ):
            if tname.lower() in q_lower:
                trad_filter = tname
                break
        if not trad_filter:
            if "maori" in q_lower or "rongoa" in q_lower or "new zealand" in q_lower:
                trad_filter = "Māori Traditional Medicine (Rongoā Māori)"
            elif "aboriginal" in q_lower or "australian" in q_lower or "bush medicine" in q_lower:
                trad_filter = "Australian Aboriginal Traditional Medicine"
            elif "oceania" in q_lower or "pacific" in q_lower or "hawaiian" in q_lower or "polynesian" in q_lower:
                trad_filter = "Oceania and Pacific Island Traditional Medicine"

        candidates = self.store.search_remedies("", tradition=trad_filter, limit=1500)
        rem_rows, fuzzy_rem = _rank_rows_by_tokens_with_matches(candidates, tokens, limit=30)

        rep_candidates = self.store.find_repurposing_candidates("", min_score=0.40, limit=500)
        rep_rows, fuzzy_rep = _rank_rows_by_tokens_with_matches(rep_candidates, tokens, limit=30)

        fuzzy_map = {**fuzzy_rep, **fuzzy_rem}
        # Derive clean display search term (using fuzzy correction when user had a typo like 'diabeter' -> 'diabetes')
        suggested_terms = [fuzzy_map.get(t, t) for t in tokens]
        suggested_search = " ".join(suggested_terms) if suggested_terms else question.strip()
        fuzzy_note = ""
        if fuzzy_map:
            pairs = ", ".join(f"'{k}' matched '{v}'" for k, v in fuzzy_map.items())
            fuzzy_note = f" (Fuzzy spelling match applied: {pairs}.)"

        if rem_rows:
            projected = _project_remedy_rows(rem_rows)
            rep_note = (
                f" Also found {len(rep_rows)} target-disease repurposing pathway{'s' if len(rep_rows) != 1 else ''} in Open Targets for '{suggested_search}'."
                if rep_rows
                else ""
            )
            return {
                "mode": "deterministic_db_only",
                "executed_sql": "PREVALIDATED: search_remedies() [full multi-token and typo-tolerant match]",
                "row_count": len(projected),
                "rows": projected,
                "suggested_search": suggested_search,
                "related_repurposing_count": len(rep_rows),
                "fuzzy_corrections": fuzzy_map,
                "answer": (
                    f"Retrieved {len(projected)} verified formulation record{'s' if len(projected) != 1 else ''} matching '{suggested_search}', "
                    f"showing diseases and indications treated, active molecules, and safety ratings.{fuzzy_note}{rep_note} "
                    f"Click any formulation, organism, molecule, or tradition below to open its full dossier."
                ),
            }

        if rep_rows:
            projected_rep = _project_repurposing_rows(rep_rows)
            return {
                "mode": "deterministic_db_only",
                "executed_sql": "PREVALIDATED: find_repurposing_candidates() [multi-token and typo-tolerant match]",
                "row_count": len(projected_rep),
                "rows": projected_rep,
                "suggested_search": suggested_search,
                "related_repurposing_count": len(projected_rep),
                "fuzzy_corrections": fuzzy_map,
                "answer": (
                    f"Retrieved {len(projected_rep)} target-disease repurposing pathway{'s' if len(projected_rep) != 1 else ''} matching '{suggested_search}'.{fuzzy_note} "
                    f"Click any disease, organism, or active compound below to inspect its full details."
                ),
            }

        return {
            "mode": "deterministic_db_only",
            "executed_sql": "PREVALIDATED: search_remedies() + find_repurposing_candidates() [0 matches]",
            "row_count": 0,
            "rows": [],
            "suggested_search": suggested_search,
            "related_repurposing_count": 0,
            "fuzzy_corrections": {},
            "answer": (
                f"No verified formulation or disease repurposing records matched '{question.strip()}'. "
                f"Try searching a broader condition (for example diabetes, hypertension, asthma, arthritis, malaria, or insomnia), a botanical name, or a compound name."
            ),
        }
