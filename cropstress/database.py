from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
DB_PATH = os.environ.get("FIELDWATCH_DB", str(ROOT / "fieldwatch.sqlite3"))


def _connect() -> sqlite3.Connection:
    db = sqlite3.connect(DB_PATH, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def init_db() -> None:
    with _connect() as db:
        db.executescript(
            """
            PRAGMA foreign_keys = ON;
            CREATE TABLE IF NOT EXISTS fields (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                geojson TEXT NOT NULL,
                area_ha REAL NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS analyses (
                id INTEGER PRIMARY KEY,
                field_id INTEGER,
                field_name TEXT NOT NULL,
                field_geojson TEXT NOT NULL,
                area_ha REAL NOT NULL,
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                summary TEXT NOT NULL,
                observations TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(field_id) REFERENCES fields(id) ON DELETE SET NULL
            );
            CREATE TABLE IF NOT EXISTS field_checks (
                id INTEGER PRIMARY KEY,
                analysis_id INTEGER NOT NULL,
                observed_date TEXT NOT NULL,
                outcome TEXT NOT NULL,
                suspected_cause TEXT NOT NULL,
                notes TEXT NOT NULL DEFAULT '',
                details_json TEXT NOT NULL DEFAULT '{}',
                assessment_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                FOREIGN KEY(analysis_id) REFERENCES analyses(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS geocode_cache (
                query_key TEXT PRIMARY KEY,
                response_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        columns = {row[1] for row in db.execute("PRAGMA table_info(analyses)").fetchall()}
        if "result_json" not in columns:
            db.execute("ALTER TABLE analyses ADD COLUMN result_json TEXT NOT NULL DEFAULT '{}' ")
        check_columns = {row[1] for row in db.execute("PRAGMA table_info(field_checks)").fetchall()}
        if "details_json" not in check_columns:
            db.execute("ALTER TABLE field_checks ADD COLUMN details_json TEXT NOT NULL DEFAULT '{}' ")
        if "assessment_json" not in check_columns:
            db.execute("ALTER TABLE field_checks ADD COLUMN assessment_json TEXT NOT NULL DEFAULT '{}' ")


def save_field(name: str, geojson: dict, area_ha: float) -> int:
    clean_name = " ".join(name.split())[:80]
    if not clean_name:
        raise ValueError("Enter a name for the field.")
    with _connect() as db:
        cursor = db.execute("INSERT INTO fields(name, geojson, area_ha, created_at) VALUES (?, ?, ?, ?)", (clean_name, json.dumps(geojson), area_ha, _now()))
        return int(cursor.lastrowid)


def get_fields() -> list[dict]:
    with _connect() as db:
        rows = db.execute("SELECT * FROM fields ORDER BY created_at DESC, id DESC").fetchall()
    return [{**dict(row), "geojson": json.loads(row["geojson"])} for row in rows]


def delete_field(field_id: int) -> None:
    with _connect() as db:
        db.execute("DELETE FROM fields WHERE id = ?", (field_id,))


def get_geocode(query_key: str) -> dict | None:
    with _connect() as db:
        row = db.execute("SELECT response_json FROM geocode_cache WHERE query_key = ?", (query_key,)).fetchone()
    return json.loads(row["response_json"]) if row else None


def save_geocode(query_key: str, response: dict) -> None:
    with _connect() as db:
        db.execute(
            "INSERT OR REPLACE INTO geocode_cache(query_key, response_json, created_at) VALUES (?, ?, ?)",
            (query_key, json.dumps(response), _now()),
        )


def add_analysis(field: dict, result: dict) -> int:
    summary = {k: v for k, v in result["summary"].items() if not k.startswith("_")}
    with _connect() as db:
        existing = db.execute("SELECT id FROM fields WHERE name = ? AND geojson = ? ORDER BY id LIMIT 1", (field["name"], json.dumps(field["geojson"]))).fetchone()
        cursor = db.execute(
            "INSERT INTO analyses(field_id, field_name, field_geojson, area_ha, start_date, end_date, summary, observations, created_at, result_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (existing["id"] if existing else None, field["name"], json.dumps(field["geojson"]), field["area_ha"], result["start_date"], result["end_date"], json.dumps(summary), json.dumps(result.get("observations", [])), _now(), json.dumps(result)),
        )
        return int(cursor.lastrowid)


def get_analyses(limit: int = 100) -> list[dict]:
    with _connect() as db:
        rows = db.execute("SELECT * FROM analyses ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)).fetchall()
    return [{**{key: value for key, value in dict(row).items() if key != "result_json"}, "summary": json.loads(row["summary"]), "observations": json.loads(row["observations"]), "field_geojson": json.loads(row["field_geojson"])} for row in rows]


def delete_analysis(analysis_id: int) -> None:
    with _connect() as db:
        db.execute("DELETE FROM analyses WHERE id = ?", (analysis_id,))


def get_analysis(analysis_id: int) -> dict | None:
    with _connect() as db:
        row = db.execute("SELECT * FROM analyses WHERE id = ?", (analysis_id,)).fetchone()
    if row is None:
        return None
    item = {**{key: value for key, value in dict(row).items() if key != "result_json"}, "summary": json.loads(row["summary"]), "observations": json.loads(row["observations"]), "field_geojson": json.loads(row["field_geojson"])}
    item["result"] = json.loads(row["result_json"] or "{}")
    if not item["result"]:
        item["result"] = {"start_date": item["start_date"], "end_date": item["end_date"], "summary": item["summary"], "observations": item["observations"]}
    return item


def add_field_check(analysis_id: int, observed_date: str, outcome: str, suspected_cause: str, notes: str = "", details: dict | None = None, assessment: dict | None = None) -> int:
    with _connect() as db:
        cursor = db.execute(
            "INSERT INTO field_checks(analysis_id, observed_date, outcome, suspected_cause, notes, details_json, assessment_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (analysis_id, observed_date, outcome, suspected_cause, notes.strip()[:1000], json.dumps(details or {}), json.dumps(assessment or {}), _now()),
        )
        return int(cursor.lastrowid)


def get_field_checks(analysis_id: int) -> list[dict]:
    with _connect() as db:
        rows = db.execute("SELECT * FROM field_checks WHERE analysis_id = ? ORDER BY observed_date DESC, id DESC", (analysis_id,)).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["details"] = json.loads(item.pop("details_json", "{}") or "{}")
        item["assessment"] = json.loads(item.pop("assessment_json", "{}") or "{}")
        result.append(item)
    return result


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

