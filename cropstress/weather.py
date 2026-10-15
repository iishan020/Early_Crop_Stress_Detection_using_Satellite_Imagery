from __future__ import annotations

from datetime import date, timedelta

import requests
from shapely.geometry import shape


NASA_POWER_URL = "https://power.larc.nasa.gov/api/temporal/daily/point"


def weather_clues(geojson: dict, observations: list[dict]) -> dict:
    """Add coarse regional weather context; these heuristics are not a diagnosis."""
    if not observations:
        return {"available": False, "message": "No image dates to compare with weather."}
    center = shape(geojson).centroid
    earliest = min(date.fromisoformat(row["date"]) for row in observations) - timedelta(days=29)
    latest = max(date.fromisoformat(row["date"]) for row in observations)
    params = {
        "parameters": "PRECTOTCORR,T2M",
        "community": "AG",
        "longitude": center.x,
        "latitude": center.y,
        "start": earliest.strftime("%Y%m%d"),
        "end": latest.strftime("%Y%m%d"),
        "format": "JSON",
    }
    try:
        response = requests.get(NASA_POWER_URL, params=params, timeout=20)
        response.raise_for_status()
        data = response.json()["properties"]["parameter"]
        rain = data.get("PRECTOTCORR", {})
        temperature = data.get("T2M", {})
        for row in observations:
            end = date.fromisoformat(row["date"])
            keys = [(end - timedelta(days=offset)).strftime("%Y%m%d") for offset in range(30)]
            rain_values = [float(rain[k]) for k in keys if k in rain and float(rain[k]) > -900]
            temp_values = [float(temperature[k]) for k in keys if k in temperature and float(temperature[k]) > -900]
            rain_30d = round(sum(rain_values), 1) if rain_values else None
            mean_temp = round(sum(temp_values) / len(temp_values), 1) if temp_values else None
            clues = []
            if rain_30d is not None and rain_30d < 20:
                clues.append("Low regional rainfall in the previous 30 days may be consistent with water stress.")
            if mean_temp is not None and mean_temp >= 32:
                clues.append("High regional average temperature in the previous 30 days may be consistent with heat stress.")
            row["weather"] = {"rainfall_30d_mm": rain_30d, "mean_temperature_30d_c": mean_temp, "possible_causes": clues}
        return {
            "available": True,
            "source": "NASA POWER daily point data",
            "resolution_note": "Regional grid estimate near the field, not a field-level measurement.",
            "message": "Weather patterns can support or weaken a hypothesis; they cannot identify the cause by themselves.",
        }
    except (requests.RequestException, KeyError, TypeError, ValueError) as exc:
        return {"available": False, "source": "NASA POWER", "message": f"Regional weather data is unavailable right now ({exc}). Satellite results are still available."}
