#!/usr/bin/env python3
"""FastAPI server and minimal modern local Web Explorer for the EthnoPharma Knowledge Graph."""

import json
import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from db.init_db import init_database
from query_engine.deterministic_queries import EthnoPharmaStore
from query_engine.llm_bridge import GroundedEthnoAssistant
from query_engine.sql_guard import UnsafeSQLError, execute_sandboxed_sql

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = Path(__file__).resolve().parent / "static"
DB_PATH = Path(os.getenv("ETHNOPHARMA_DB_PATH", str(BASE_DIR / "data" / "ethnopharma.db")))
if not DB_PATH.exists():
    init_database(DB_PATH)

store = EthnoPharmaStore(DB_PATH)
assistant = GroundedEthnoAssistant(DB_PATH)

app = FastAPI(
    title="EthnoPharma Knowledge Graph Deterministic Interface",
    description="Provenance-backed Traditional Medicine Knowledge Graph and Computational Drug Repurposing Engine",
    version="2.1.0",
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class AskRequest(BaseModel):
    question: str
    use_llm: bool = False


class SQLRequest(BaseModel):
    sql: str


@app.get("/api/stats")
def api_stats():
    return store.get_summary_stats()


@app.get("/api/remedies")
def api_remedies(
    q: str = Query("", description="Search botanical name, Sanskrit or vernacular name, compound, or ailment"),
    tradition: str = "all",
    safety: str = "all",
    kingdom: str = "all",
    shodhana_only: bool = False,
    limit: int = Query(600, ge=1, le=2000),
):
    res = store.search_remedies(
        query=q,
        tradition=tradition,
        safety=safety,
        shodhana_only=shodhana_only,
        kingdom=kingdom,
        limit=limit,
    )
    return {"count": len(res), "results": res}


@app.get("/api/ayurveda")
def api_ayurveda(
    q: str = "",
    therapeutic_class: str = "all",
    virya: str = "all",
    dosha: str = "all",
    shodhana_only: bool = False,
    limit: int = Query(600, ge=1, le=2000),
):
    res = store.list_ayurveda_materia_medica(
        query=q,
        therapeutic_class=therapeutic_class,
        virya=virya,
        dosha=dosha,
        shodhana_only=shodhana_only,
        limit=limit,
    )
    return {"count": len(res), "results": res}


@app.get("/api/cross-tradition")
def api_cross_tradition(
    q: str = "",
    primary_only: bool = False,
    min_traditions: int = Query(2, ge=2, le=10),
    limit: int = Query(250, ge=1, le=500),
):
    res = store.find_cross_tradition_compounds(
        primary_only=primary_only,
        query=q,
        min_traditions=min_traditions,
        limit=limit,
    )
    return {"count": len(res), "results": res}


@app.get("/api/cross-cultural")
def api_cross_cultural(
    q: str = "",
    min_traditions: int = Query(2, ge=2, le=10),
    limit: int = Query(250, ge=1, le=500),
):
    res = store.find_cross_cultural_organisms(
        query=q,
        min_traditions=min_traditions,
        limit=limit,
    )
    return {"count": len(res), "results": res}


@app.get("/api/repurposing")
def api_repurposing(
    q: str = "",
    min_score: float = Query(0.5, ge=0.0, le=1.0),
    primary_only: bool = False,
    therapeutic_area: str = "all",
    limit: int = Query(250, ge=1, le=500),
):
    res = store.find_repurposing_candidates(
        disease_query=q,
        min_score=min_score,
        primary_only=primary_only,
        therapeutic_area=therapeutic_area,
        limit=limit,
    )
    return {"count": len(res), "results": res}


@app.get("/api/compound/{identifier}")
def api_compound(identifier: str):
    dossier = store.get_compound_dossier(identifier)
    if not dossier:
        raise HTTPException(status_code=404, detail=f"Compound '{identifier}' not found.")
    return dossier


@app.get("/api/organism/{identifier}")
def api_organism(identifier: str):
    dossier = store.get_organism_dossier(identifier)
    if not dossier:
        raise HTTPException(status_code=404, detail=f"Organism '{identifier}' not found.")
    return dossier


@app.get("/api/llm/status")
def api_llm_status():
    return assistant.check_status()


@app.post("/api/ask")
def api_ask(req: AskRequest):
    return assistant.ask(req.question, use_llm=req.use_llm)


@app.post("/api/ask/stream")
def api_ask_stream(req: AskRequest):
    def _event_stream():
        for event in assistant.ask_stream(req.question, use_llm=req.use_llm):
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/sql")
def api_sql(req: SQLRequest):
    try:
        rows = execute_sandboxed_sql(DB_PATH, req.sql, max_rows=200)
        return {"count": len(rows), "rows": rows}
    except UnsafeSQLError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Query execution error: {exc}")


@app.get("/", response_class=HTMLResponse)
def root_explorer():
    index_file = STATIC_DIR / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file), media_type="text/html")
    return HTMLResponse("<h1>EthnoPharma Knowledge Graph</h1><p>Static Web Explorer missing; visit <a href='/docs'>/docs</a>.</p>")
