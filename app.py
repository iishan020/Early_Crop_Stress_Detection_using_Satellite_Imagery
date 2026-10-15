from __future__ import annotations

from datetime import date
import os
from pathlib import Path
import threading
import time

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
import requests
from pyproj import Transformer
from shapely.geometry import box, mapping
from shapely.ops import transform as transform_geometry

from cropstress.database import add_analysis, add_field_check, delete_analysis, delete_field, get_analyses, get_analysis, get_field_checks, get_fields, get_geocode, init_db, save_field, save_geocode
from cropstress.local_engine import MAP_DIR, SatelliteProcessingError, analyze_field, get_satellite_status
from cropstress.reports import analysis_csv, analysis_pdf
from cropstress.validation import FieldValidationError, validate_field
from cropstress.weather import weather_clues


ROOT = Path(__file__).resolve().parent
WEB_DIR = ROOT / "web"

app = FastAPI(title="Fieldwatch", description="Copernicus Sentinel-2 crop stress screening with local processing", version="0.2.0")
app.mount("/assets", StaticFiles(directory=WEB_DIR), name="assets")
MAP_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/maps", StaticFiles(directory=MAP_DIR), name="maps")
init_db()
_GEOCODE_CACHE: dict[str, dict] = {}
_GEOCODE_LOCK = threading.Lock()
_LAST_GEOCODE_REQUEST = 0.0


class FieldRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    geojson: dict


class AnalysisRequest(BaseModel):
    field_id: int
    start_date: date
    end_date: date
    cloud_limit: int = Field(default=40, ge=0, le=80)
    threshold: float = Field(default=0.15, ge=0.05, le=0.40)
    baseline_years: int = Field(default=3, ge=1, le=5)


class FieldCheckRequest(BaseModel):
    observed_date: date
    outcome: str = Field(pattern="^(visible_stress|no_visible_stress|uncertain)$")
    suspected_cause: str = Field(pattern="^(water|heat|pest|disease|nutrient|other|unknown)$")
    notes: str = Field(default="", max_length=1000)
    crop_presence: str = Field(default="unknown", pattern="^(yes|no|partly|unknown)$")
    crop_type: str = Field(default="unknown", max_length=80)
    growth_stage: str = Field(default="unknown", max_length=40)
    leaf_condition: str = Field(default="unknown", pattern="^(healthy|wilting|yellowing|spots_or_lesions|stunted|mixed|unknown)$")
    soil_moisture: str = Field(default="unknown", pattern="^(dry|normal|wet|unknown)$")
    irrigation: str = Field(default="unknown", pattern="^(adequate|limited|none|unknown)$")
    pest_signs: str = Field(default="unknown", pattern="^(yes|no|unknown)$")
    disease_signs: str = Field(default="unknown", pattern="^(yes|no|unknown)$")
    nutrient_signs: str = Field(default="unknown", pattern="^(yes|no|unknown)$")
    waterlogging: str = Field(default="unknown", pattern="^(yes|no|unknown)$")
    non_crop_mixed: str = Field(default="unknown", pattern="^(yes|no|unknown)$")


class LocationFieldRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    latitude: float = Field(ge=-85, le=85)
    longitude: float = Field(ge=-180, le=180)
    area_ha: float = Field(ge=0.05, le=20000)


@app.get("/")
def home() -> FileResponse:
    return FileResponse(WEB_DIR / "index.html")


@app.get("/api/status")
def api_status() -> dict:
    connected, message = get_satellite_status()
    return {"satellite_data_connected": connected, "message": message}


@app.get("/api/fields")
def api_fields() -> list[dict]:
    return get_fields()


@app.get("/api/geocode")
def api_geocode(q: str = Query(min_length=2, max_length=160)) -> dict:
    global _LAST_GEOCODE_REQUEST
    normalized = " ".join(q.split()).casefold()
    with _GEOCODE_LOCK:
        if normalized in _GEOCODE_CACHE:
            return _GEOCODE_CACHE[normalized]
        cached = get_geocode(normalized)
        if cached:
            _GEOCODE_CACHE[normalized] = cached
            return cached
        delay = 1.05 - (time.monotonic() - _LAST_GEOCODE_REQUEST)
        if delay > 0:
            time.sleep(delay)
        try:
            _LAST_GEOCODE_REQUEST = time.monotonic()
            response = requests.get(
                os.environ.get("FIELDWATCH_GEOCODER_URL", "https://nominatim.openstreetmap.org/search"),
                params={"q": q, "format": "jsonv2", "limit": 1},
                headers={"User-Agent": "FieldwatchCropStressMonitor/1.0"},
                timeout=15,
            )
            response.raise_for_status()
            results = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise HTTPException(status_code=502, detail="Location search is unavailable right now. You can enter latitude and longitude instead.") from exc
        if not results:
            raise HTTPException(status_code=404, detail="No matching location found. Try a nearby town or use coordinates.")
        found = {"name": results[0].get("display_name", q), "latitude": float(results[0]["lat"]), "longitude": float(results[0]["lon"])}
        _GEOCODE_CACHE[normalized] = found
        save_geocode(normalized, found)
        return found


@app.post("/api/fields/from-location", status_code=201)
def api_create_location_field(payload: LocationFieldRequest) -> dict:
    zone = min(60, max(1, int((payload.longitude + 180) // 6) + 1))
    epsg = (32600 if payload.latitude >= 0 else 32700) + zone
    forward = Transformer.from_crs("EPSG:4326", f"EPSG:{epsg}", always_xy=True)
    reverse = Transformer.from_crs(f"EPSG:{epsg}", "EPSG:4326", always_xy=True)
    x, y = forward.transform(payload.longitude, payload.latitude)
    side = (payload.area_ha * 10_000) ** 0.5
    square = box(x - side / 2, y - side / 2, x + side / 2, y + side / 2)
    geometry = mapping(transform_geometry(reverse.transform, square))
    feature = {"type": "Feature", "geometry": geometry, "properties": {}}
    try:
        checked = validate_field(feature)
        field_id = save_field(payload.name, checked, float(checked["properties"]["area_ha"]))
        return {"id": field_id, "name": payload.name.strip(), "area_ha": checked["properties"]["area_ha"], "geojson": checked}
    except (FieldValidationError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/fields", status_code=201)
def api_save_field(payload: FieldRequest) -> dict:
    try:
        checked = validate_field(payload.geojson)
        field_id = save_field(payload.name, checked, float(checked["properties"]["area_ha"]))
        return {"id": field_id, "name": payload.name.strip(), "area_ha": checked["properties"]["area_ha"], "geojson": checked}
    except FieldValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.delete("/api/fields/{field_id}", status_code=204)
def api_delete_field(field_id: int) -> Response:
    if not any(field["id"] == field_id for field in get_fields()):
        raise HTTPException(status_code=404, detail="Field not found.")
    delete_field(field_id)
    return Response(status_code=204)


@app.post("/api/analyze")
def api_analyze(payload: AnalysisRequest) -> dict:
    if payload.start_date >= payload.end_date:
        raise HTTPException(status_code=422, detail="The start date must be before the end date.")
    field = next((item for item in get_fields() if item["id"] == payload.field_id), None)
    if field is None:
        raise HTTPException(status_code=404, detail="Saved field not found. Save or select a field first.")
    try:
        result = analyze_field(
            field["geojson"], payload.start_date.isoformat(), payload.end_date.isoformat(),
            payload.cloud_limit, payload.threshold, payload.baseline_years,
        )
        result["weather_context"] = weather_clues(field["geojson"], result.get("observations", []))
        result["summary"]["weather_context"] = result["weather_context"]
        result["cause_assessment"] = _assess_possible_causes(result)
        if result["summary"].get("image_count", 0) == 0:
            return {"result": result, "analysis_id": None}
        analysis_id = add_analysis(field, result)
        return {"result": result, "analysis_id": analysis_id}
    except (SatelliteProcessingError, FieldValidationError) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Satellite analysis failed: {exc}") from exc


@app.get("/api/analyses")
def api_analyses() -> list[dict]:
    return get_analyses()


@app.get("/api/analyses/{analysis_id}")
def api_analysis(analysis_id: int) -> dict:
    item = get_analysis(analysis_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Analysis not found.")
    return {**item, "analysis_id": item["id"]}


@app.delete("/api/analyses/{analysis_id}", status_code=204)
def api_delete_analysis(analysis_id: int) -> Response:
    if get_analysis(analysis_id) is None:
        raise HTTPException(status_code=404, detail="Saved analysis not found.")
    delete_analysis(analysis_id)
    return Response(status_code=204)


@app.post("/api/analyses/{analysis_id}/field-checks", status_code=201)
def api_add_field_check(analysis_id: int, payload: FieldCheckRequest) -> dict:
    analysis = get_analysis(analysis_id)
    if analysis is None:
        raise HTTPException(status_code=404, detail="Analysis not found.")
    if not analysis["start_date"] <= payload.observed_date.isoformat() <= analysis["end_date"]:
        raise HTTPException(status_code=422, detail="The observation date must be within this analysis timeline.")
    details = {key: getattr(payload, key) for key in ("crop_presence", "crop_type", "growth_stage", "leaf_condition", "soil_moisture", "irrigation", "pest_signs", "disease_signs", "nutrient_signs", "waterlogging", "non_crop_mixed")}
    assessment = _combine_field_evidence(analysis["result"], payload, details)
    check_id = add_field_check(analysis_id, payload.observed_date.isoformat(), payload.outcome, payload.suspected_cause, payload.notes, details, assessment)
    return {"id": check_id, "analysis_id": analysis_id, "observed_date": payload.observed_date.isoformat(), "outcome": payload.outcome, "suspected_cause": payload.suspected_cause, "notes": payload.notes.strip(), "details": details, "assessment": assessment}


@app.get("/api/analyses/{analysis_id}/field-checks")
def api_field_checks(analysis_id: int) -> list[dict]:
    if get_analysis(analysis_id) is None:
        raise HTTPException(status_code=404, detail="Analysis not found.")
    return get_field_checks(analysis_id)


@app.get("/api/analyses/{analysis_id}/report.csv")
def api_csv_report(analysis_id: int) -> Response:
    item = _get_analysis_or_404(analysis_id)
    field = {"name": item["field_name"], "area_ha": item["area_ha"], "geojson": item["field_geojson"]}
    result = {**item["result"], "summary": item["summary"], "observations": item["observations"], "start_date": item["start_date"], "end_date": item["end_date"]}
    return Response(analysis_csv(field, result), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="fieldwatch-analysis-{analysis_id}.csv"'})


@app.get("/api/analyses/{analysis_id}/report.pdf")
def api_pdf_report(analysis_id: int) -> Response:
    item = _get_analysis_or_404(analysis_id)
    field = {"name": item["field_name"], "area_ha": item["area_ha"], "geojson": item["field_geojson"]}
    result = {**item["result"], "summary": item["summary"], "observations": item["observations"], "start_date": item["start_date"], "end_date": item["end_date"]}
    return Response(analysis_pdf(field, result), media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="fieldwatch-analysis-{analysis_id}.pdf"'})


def _assess_possible_causes(result: dict) -> dict:
    observations = result.get("observations", [])
    assessed = {
        "title": "Stress signal and possible causes",
        "conclusion": "Satellite indices show vegetation changes that may signal stress. Regional weather can add clues about possible contributors.",
        "items": [],
        "limitations": "The indices detect vegetation signals, not the exact cause. Check the field to confirm crop stress and distinguish causes such as water shortage, heat, pests, or disease. Weather data is regional.",
    }
    if len(observations) < 2:
        assessed["items"].append({"factor": "Insufficient timeline", "evidence": "At least two usable image dates are needed to describe change during this selected period."})
        return assessed

    first, last = observations[0], observations[-1]
    deltas = {
        key: round(float(last[key] - first[key]), 3)
        for key in ("mean_ndvi", "mean_ndre", "mean_ndmi")
        if first.get(key) is not None and last.get(key) is not None
    }
    assessed["index_change"] = {"from_date": first["date"], "to_date": last["date"], "change": deltas}
    recent_weather = last.get("weather") or {}
    rainfall = recent_weather.get("rainfall_30d_mm")
    temperature = recent_weather.get("mean_temperature_30d_c")
    if deltas.get("mean_ndmi", 0) <= -0.08 and rainfall is not None and rainfall < 20:
        assessed["items"].append({"factor": "Possible water shortage", "evidence": f"NDMI declined by {abs(deltas['mean_ndmi']):.3f} across the selected dates, and regional rainfall in the latest 30-day window was {rainfall:g} mm.", "strength": "Supporting clues only"})
    if temperature is not None and temperature >= 32 and deltas.get("mean_ndvi", 0) <= -0.05:
        assessed["items"].append({"factor": "Possible heat-related stress", "evidence": f"Mean NDVI declined by {abs(deltas['mean_ndvi']):.3f}; regional mean temperature in the latest 30-day window was {temperature:g} °C.", "strength": "Supporting clues only"})
    if deltas.get("mean_ndvi", 0) <= -0.05 and deltas.get("mean_ndre", 0) <= -0.05:
        assessed["items"].append({"factor": "Vegetation condition changed", "evidence": f"NDVI and NDRE both declined ({abs(deltas['mean_ndvi']):.3f} and {abs(deltas['mean_ndre']):.3f}), which supports a change in vegetation signal but does not identify its cause.", "strength": "Non-specific satellite clue"})
    if not assessed["items"]:
        assessed["items"].append({"factor": "No cause matched the available evidence", "evidence": "The observed index trends and regional weather did not point to one clear cause. A crop-stress signal may still be present; field checks help confirm the condition."})
    return assessed


def _combine_field_evidence(result: dict, payload: FieldCheckRequest, details: dict) -> dict:
    summary = result.get("summary", {})
    stress = summary.get("stress_percent")
    valid = summary.get("valid_pixel_percent")
    evidence = [f"Satellite screening flagged {stress:.1f}% of valid field pixels as potential stress." if isinstance(stress, (int, float)) else "Satellite stress percentage is unavailable."]
    if isinstance(valid, (int, float)):
        evidence.append(f"Valid-pixel coverage was {valid:.1f}% after cloud and shadow masking.")
    if details["non_crop_mixed"] == "yes":
        evidence.append("You reported non-crop land mixed into the boundary, so satellite stress pixels may include roads, buildings, bare soil, or other vegetation.")
    if details["crop_presence"] in ("no", "partly"):
        evidence.append("You reported that crop cover is absent or partial in the boundary; the satellite index summarizes vegetation and bare surfaces in the mapped area, not crop-only pixels.")
    symptom_map = {"wilting": "wilting", "yellowing": "yellowing", "spots_or_lesions": "spots or lesions", "stunted": "stunted growth", "mixed": "multiple leaf symptoms"}
    if details["leaf_condition"] in symptom_map:
        evidence.append(f"On-site report records {symptom_map[details['leaf_condition']]}.")
    cause_clues = []
    if details["soil_moisture"] == "dry" or details["irrigation"] in ("limited", "none"):
        cause_clues.append("water availability")
    if details["pest_signs"] == "yes": cause_clues.append("pest signs")
    if details["disease_signs"] == "yes": cause_clues.append("disease signs")
    if details["nutrient_signs"] == "yes": cause_clues.append("nutrient deficiency signs")
    if details["waterlogging"] == "yes": cause_clues.append("waterlogging")
    if payload.suspected_cause not in ("unknown", "other"):
        cause_names = {"water": "water shortage", "heat": "heat", "pest": "pest", "disease": "disease", "nutrient": "nutrient issue"}
        cause_clues.append(f"user-selected possible cause: {cause_names.get(payload.suspected_cause, payload.suspected_cause)}")
    if details["crop_presence"] == "no" or details["growth_stage"] == "harvested":
        verdict = "No current standing crop confirmed in the field report"
        explanation = "The satellite layer measures vegetation reflectance across the boundary. Because the report says no crop is present or the field is harvested/fallow, the satellite signal cannot be interpreted as current crop stress for this visit."
    elif payload.outcome == "no_visible_stress":
        verdict = "Field report does not confirm visible stress"
        explanation = "The satellite map is a screening signal. Your report says no visible stress at the site visit, so the two sources do not confirm the same condition. Differences in date, crop type, mixed land cover, or image quality may explain the mismatch."
    elif payload.outcome == "visible_stress" and stress is not None and stress > 0:
        verdict = "Satellite and field report both support a stress concern"
        explanation = "Both sources point to a concern, but this is still an evidence-based screening assessment, not a definitive diagnosis."
    elif payload.outcome == "visible_stress":
        verdict = "Field report notes stress; satellite signal does not clearly corroborate it"
        explanation = "The site visit reports visible stress, while the selected satellite screening did not flag potential stress. Check timing, crop boundary, cloud masking, and the selected baseline."
    else:
        verdict = "Not enough evidence for a combined conclusion"
        explanation = "The field report is uncertain or the satellite evidence is limited. Review the field boundary, imagery quality, and observations before drawing a conclusion."
    if cause_clues:
        explanation += " On-site clues entered: " + ", ".join(dict.fromkeys(cause_clues)) + ". These are reported clues, not independently verified causes."
    return {"verdict": verdict, "explanation": explanation, "evidence": evidence, "reported_clues": list(dict.fromkeys(cause_clues)), "assessment_type": "rule_based_evidence_summary", "limitation": "Based only on user-entered field observations and the saved satellite screening; it does not establish causation or replace expert diagnosis."}


def _get_analysis_or_404(analysis_id: int) -> dict:
    item = get_analysis(analysis_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Analysis not found.")
    return item
