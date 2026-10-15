from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import threading
import time
import warnings
from datetime import date, datetime
from pathlib import Path
from typing import Any
import numpy as np
import rasterio
import requests
from PIL import Image
from dotenv import load_dotenv
from pyproj import Transformer
from rasterio.features import geometry_mask
from rasterio.transform import from_origin
from rasterio.warp import Resampling, reproject
from shapely.geometry import mapping, shape
from shapely.ops import transform as transform_geometry

from cropstress.validation import validate_field


ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = ROOT / "cache" / "clipped_scenes"
MAP_DIR = ROOT / "cache" / "timeline_maps"
STAC_SEARCH_URL = "https://stac.dataspace.copernicus.eu/v1/search"
PROCESS_URL = "https://sh.dataspace.copernicus.eu/process/v1"
TOKEN_URL = "https://identity.dataspace.copernicus.eu/auth/realms/CDSE/protocol/openid-connect/token"
COLLECTION = "sentinel-2-l2a"
PIXEL_SIZE_METRES = 20
STAC_RESULT_LIMIT = 100
STAC_MAX_PAGES = 100
SCL_CLOUD_CLASSES = {0, 1, 3, 7, 8, 9, 10, 11}

load_dotenv(ROOT / ".env")
_TOKEN_LOCK = threading.Lock()
_ACCESS_TOKEN: str | None = None
_TOKEN_EXPIRES_AT = 0.0


class SatelliteProcessingError(RuntimeError):
    """A user-facing error from Copernicus data access or local processing."""


def get_satellite_status() -> tuple[bool, str]:
    client_id = os.environ.get("SH_CLIENT_ID", "").strip()
    client_secret = os.environ.get("SH_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        return (
            False,
            "Create a Copernicus Sentinel Hub OAuth client and add SH_CLIENT_ID and SH_CLIENT_SECRET to the project's .env file.",
        )
    return True, "Copernicus Sentinel-2 catalogue and field-sized data access are configured."


def analyze_field(
    feature: dict,
    start_date: str,
    end_date: str,
    cloud_limit: int,
    threshold: float,
    baseline_years: int = 3,
) -> dict[str, Any]:
    ready, message = get_satellite_status()
    if not ready:
        raise SatelliteProcessingError(message)

    checked = validate_field(feature)
    geojson = checked["geometry"] if checked.get("type") == "Feature" else checked
    start = date.fromisoformat(start_date)
    end = date.fromisoformat(end_date)
    if start >= end:
        raise SatelliteProcessingError("The start date must be before the end date.")

    current_items = _select_scenes(_search_scenes(geojson, start, end, cloud_limit), None)
    if not current_items:
        return _empty_result(geojson, start_date, end_date)

    baseline_items: list[dict] = []
    for year_offset in range(1, baseline_years + 1):
        historical_start = _previous_year(start, year_offset)
        historical_end = _previous_year(end, year_offset)
        if historical_start >= historical_end:
            continue
        candidates = _search_scenes(geojson, historical_start, historical_end, cloud_limit)
        baseline_items.extend(_select_scenes(candidates, 1))

    grid = _make_grid(geojson)
    current_scenes = [_process_scene(item, grid, geojson) for item in current_items]
    baseline_scenes = [_process_scene(item, grid, geojson, supplementary=False) for item in baseline_items]
    roi_mask = grid["roi_mask"]

    current_ndvi = _median([scene["ndvi"] for scene in current_scenes])
    current_ndre = _median([scene["ndre"] for scene in current_scenes])
    current_ndmi = _median([scene["ndmi"] for scene in current_scenes])
    current_valid = roi_mask & np.isfinite(current_ndvi)
    baseline_ndvi = _median([scene["ndvi"] for scene in baseline_scenes]) if baseline_scenes else np.full(current_ndvi.shape, np.nan, dtype=np.float32)
    comparable = current_valid & np.isfinite(baseline_ndvi)
    stress_mask = comparable & ((current_ndvi - baseline_ndvi) <= -float(threshold))

    roi_count = int(np.count_nonzero(roi_mask))
    valid_count = int(np.count_nonzero(current_valid))
    comparable_count = int(np.count_nonzero(comparable))
    stress_count = int(np.count_nonzero(stress_mask))
    pixel_hectares = (PIXEL_SIZE_METRES * PIXEL_SIZE_METRES) / 10_000
    field_hectares = float(checked["properties"]["area_ha"])
    valid_percent = min(100.0, 100 * valid_count / roi_count) if roi_count else None
    stress_percent = 100 * stress_count / comparable_count if comparable_count else None
    stress_hectares = stress_count * pixel_hectares if comparable_count else None
    mean_ndvi = float(np.nanmean(current_ndvi[current_valid])) if valid_count else None

    warnings_list: list[str] = []
    if valid_percent is not None and valid_percent < 70:
        warnings_list.append("Less than 70% of the field has valid pixels after cloud and shadow masking.")
    if not baseline_scenes:
        warnings_list.append("No historical Sentinel-2 scenes were found for the seasonal baseline; potential-stress area is unavailable.")
        stress_percent = stress_hectares = None
    elif len(baseline_scenes) < baseline_years:
        warnings_list.append("One or more selected years had no usable historical scene for the baseline.")

    observations = []
    for scene in current_scenes:
        valid = roi_mask & np.isfinite(scene["ndvi"])
        if np.any(valid):
            observations.append({
                "date": scene["date"],
                "scene_id": scene["scene_id"],
                "mean_ndvi": round(float(np.nanmean(scene["ndvi"][valid])), 4),
                "mean_ndre": _round(float(np.nanmean(scene["ndre"][valid])), 4),
                "mean_ndmi": _round(float(np.nanmean(scene["ndmi"][valid])), 4),
                "cloud_percent": scene["cloud_percent"],
                "valid_pixel_percent": _round(100 * int(np.count_nonzero(valid)) / max(1, int(np.count_nonzero(roi_mask))), 1),
                "map_urls": scene["map_urls"],
                "map_url": scene["map_urls"]["ndvi"],
                "platform": scene["platform"],
                "bands_used": ["B04", "B08", "B05", "B8A", "B11", "SCL"],
            })
    observations.sort(key=lambda item: item["date"])

    summary = {
        "image_count": len(current_scenes),
        "baseline_count": len(baseline_scenes),
        "mean_ndvi": _round(mean_ndvi),
        "mean_ndre": _round(float(np.nanmean(current_ndre[current_valid])) if valid_count else None),
        "mean_ndmi": _round(float(np.nanmean(current_ndmi[current_valid])) if valid_count else None),
        "min_ndvi": _round(float(np.nanmin(current_ndvi[current_valid])) if valid_count else None),
        "max_ndvi": _round(float(np.nanmax(current_ndvi[current_valid])) if valid_count else None),
        "stress_percent": _round(stress_percent, 1),
        "stress_hectares": _round(stress_hectares, 2),
        "valid_pixel_percent": _round(valid_percent, 1),
        "field_area_hectares": _round(field_hectares, 2),
        "threshold": float(threshold),
        "cloud_limit_percent": int(cloud_limit),
        "baseline_years": int(baseline_years),
        "quality_warning": " ".join(warnings_list) if warnings_list else None,
        "source_collection": "Copernicus Sentinel-2 Level-2A",
        "data_retrieval": "Sentinel Hub Process API returned a field-sized, 20 m GeoTIFF for each selected date; indices and stress calculations were run locally.",
        "processing_location": "Local Python app (cloud masking, indices, statistics, and stress comparison)",
        "method": "20 m median NDVI across the selected timeline compared with the prior-year seasonal median; NDRE and NDMI are supplementary indicators",
        "indices": {"NDVI": "(B08 - B04) / (B08 + B04)", "NDRE": "(B8A - B05) / (B8A + B05)", "NDMI": "(B08 - B11) / (B08 + B11)"},
        "spatial_resolution_m": 20,
        "bands_used": ["B04", "B08", "B05", "B8A", "B11", "SCL"],
        "platforms": sorted({scene["platform"] for scene in current_scenes if scene.get("platform")}),
    }

    ndvi_image = _ndvi_png(current_ndvi, roi_mask)
    stress_image = _stress_png(stress_mask, roi_mask) if baseline_scenes else None
    return {
        "start_date": start_date,
        "end_date": end_date,
        "center": _center(geojson),
        "bounds": _bounds(geojson),
        "summary": summary,
        "observations": observations,
        "ndvi_image": ndvi_image,
        "ndre_image": _index_png(current_ndre, roi_mask),
        "ndmi_image": _index_png(current_ndmi, roi_mask),
        "true_color_image": None,
        "false_color_image": None,
        "stress_image": stress_image,
    }


def _search_scenes(geometry: dict, start: date, end: date, cloud_limit: int) -> list[dict]:
    payload = {
        "collections": [COLLECTION],
        "datetime": f"{start.isoformat()}T00:00:00Z/{end.isoformat()}T23:59:59Z",
        "intersects": geometry,
        "query": {"eo:cloud_cover": {"lte": int(cloud_limit)}},
        "limit": STAC_RESULT_LIMIT,
    }
    items: list[dict] = []
    url = STAC_SEARCH_URL
    method = "POST"
    page_payload: dict[str, Any] | None = payload
    visited: set[str] = set()

    for _ in range(STAC_MAX_PAGES):
        marker = f"{method}:{url}:{json.dumps(page_payload, sort_keys=True)}"
        if marker in visited:
            break
        visited.add(marker)
        try:
            if method == "GET":
                response = requests.get(url, timeout=45)
            else:
                response = requests.post(url, json=page_payload, timeout=45)
            response.raise_for_status()
            data = response.json()
        except requests.RequestException as exc:
            raise SatelliteProcessingError(f"Could not search the Copernicus catalogue: {exc}") from exc
        except ValueError as exc:
            raise SatelliteProcessingError("The Copernicus catalogue returned an unreadable response.") from exc

        items.extend(item for item in data.get("features", []) if item.get("assets"))
        next_link = next((link for link in data.get("links", []) if link.get("rel") == "next"), None)
        if not next_link or not next_link.get("href"):
            break
        url = next_link["href"]
        method = str(next_link.get("method", "GET")).upper()
        page_payload = next_link.get("body") if method == "POST" else None

    return items


def _select_scenes(items: list[dict], maximum: int | None) -> list[dict]:
    by_day: dict[str, dict] = {}
    for item in items:
        properties = item.get("properties", {})
        timestamp = properties.get("datetime") or properties.get("start_datetime") or ""
        if not timestamp:
            continue
        scene_day = timestamp[:10]
        cloud = _cloud_cover(item)
        previous = by_day.get(scene_day)
        if previous is None or cloud < _cloud_cover(previous):
            by_day[scene_day] = item
    ranked = sorted(by_day.values(), key=lambda item: (_cloud_cover(item), _scene_date(item)))
    selected = ranked if maximum is None else ranked[:maximum]
    return sorted(selected, key=_scene_date)


def _get_access_token() -> str:
    global _ACCESS_TOKEN, _TOKEN_EXPIRES_AT
    with _TOKEN_LOCK:
        if _ACCESS_TOKEN and time.monotonic() < _TOKEN_EXPIRES_AT - 60:
            return _ACCESS_TOKEN
        try:
            response = requests.post(
                TOKEN_URL,
                data={
                    "grant_type": "client_credentials",
                    "client_id": os.environ.get("SH_CLIENT_ID", "").strip(),
                    "client_secret": os.environ.get("SH_CLIENT_SECRET", "").strip(),
                },
                timeout=30,
            )
            response.raise_for_status()
            token_data = response.json()
            _ACCESS_TOKEN = str(token_data["access_token"])
            _TOKEN_EXPIRES_AT = time.monotonic() + int(token_data.get("expires_in", 300))
            return _ACCESS_TOKEN
        except (requests.RequestException, ValueError, KeyError) as exc:
            raise SatelliteProcessingError(
                "Could not authenticate with Copernicus Sentinel Hub. Check that the OAuth client ID and secret in .env are correct and active."
            ) from exc


def _process_scene(item: dict, grid: dict, geometry: dict, supplementary: bool = True) -> dict[str, Any]:
    bands = ["B04", "B08", "B05", "B8A", "B11", "SCL"] if supplementary else ["B04", "B08", "SCL"]
    data = _get_clipped_scene(item, grid, geometry, bands)
    red, nir = data[0], data[1]
    scl = np.rint(data[5 if supplementary else 2]).astype(np.uint8)
    valid = grid["roi_mask"] & ~np.isin(scl, tuple(SCL_CLOUD_CLASSES)) & (red > 0) & (nir > 0)
    denominator = nir + red
    ndvi = np.full(red.shape, np.nan, dtype=np.float32)
    np.divide(nir - red, denominator, out=ndvi, where=valid & (denominator > 0))
    ndre = np.full(red.shape, np.nan, dtype=np.float32)
    ndmi = np.full(red.shape, np.nan, dtype=np.float32)
    map_urls = {"ndvi": _save_timeline_map(item, "ndvi", ndvi, grid["roi_mask"])}
    if supplementary:
        red_edge, nir_narrow, swir = data[2], data[3], data[4]
        np.divide(nir_narrow - red_edge, nir_narrow + red_edge, out=ndre, where=valid & (red_edge > 0) & (nir_narrow > 0) & ((nir_narrow + red_edge) > 0))
        np.divide(nir - swir, nir + swir, out=ndmi, where=valid & (swir > 0) & ((nir + swir) > 0))
        map_urls["ndre"] = _save_timeline_map(item, "ndre", ndre, grid["roi_mask"])
        map_urls["ndmi"] = _save_timeline_map(item, "ndmi", ndmi, grid["roi_mask"])
    properties = item.get("properties", {})
    return {
        "ndvi": ndvi,
        "ndre": ndre,
        "ndmi": ndmi,
        "date": _scene_date(item),
        "scene_id": str(item.get("id") or "unknown"),
        "cloud_percent": _round(_cloud_cover(item), 1),
        "map_urls": map_urls,
        "platform": str(properties.get("platform") or properties.get("constellation") or "Sentinel-2"),
    }


def _get_clipped_scene(item: dict, grid: dict, geometry: dict, bands: list[str]) -> np.ndarray:
    """Fetch/cache only a field-sized GeoTIFF; all indices and masks remain local."""
    scene_day = _scene_date(item)
    cache_key = hashlib.sha256(json.dumps({
        "geometry": geometry,
        "date": scene_day,
        "scene": str(item.get("id") or ""),
        "bands": bands,
        "resolution": PIXEL_SIZE_METRES,
        "grid": grid["crs"],
    }, sort_keys=True).encode("utf-8")).hexdigest()
    target = CACHE_DIR / f"{cache_key}.tif"
    if not target.exists() or target.stat().st_size == 0:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        _request_clipped_geotiff(item, grid, geometry, bands, target)

    try:
        with rasterio.open(target) as source:
            if source.count != len(bands):
                raise SatelliteProcessingError("A cached clipped satellite file has an unexpected number of bands.")
            return source.read(out_dtype="float32")
    except SatelliteProcessingError:
        raise
    except Exception as exc:
        target.unlink(missing_ok=True)
        raise SatelliteProcessingError(f"Could not read Copernicus's clipped satellite image: {exc}") from exc


def _request_clipped_geotiff(item: dict, grid: dict, geometry: dict, bands: list[str], target: Path) -> None:
    polygon = shape(geometry)
    transformer = Transformer.from_crs("EPSG:4326", grid["crs"], always_xy=True)
    projected = transform_geometry(transformer.transform, polygon)
    left, bottom, right, top = grid["bounds"]
    band_units = ["DN" if band == "SCL" else "REFLECTANCE" for band in bands]
    evalscript = f'''//VERSION=3
function setup() {{
  return {{
    input: [{{ bands: {json.dumps(bands)}, units: {json.dumps(band_units)} }}],
    output: {{ id: "default", bands: {len(bands)}, sampleType: "FLOAT32" }}
  }};
}}
function evaluatePixel(sample) {{ return [{", ".join(f"sample.{band}" for band in bands)}]; }}
'''
    day = _scene_date(item)
    body = {
        "input": {
            "bounds": {
                "bbox": [left, bottom, right, top],
                "geometry": mapping(projected),
                "properties": {"crs": f"http://www.opengis.net/def/crs/EPSG/0/{grid['crs'].split(':')[1]}"},
            },
            "data": [{
                "type": COLLECTION,
                "dataFilter": {
                    "timeRange": {"from": f"{day}T00:00:00Z", "to": f"{day}T23:59:59Z"},
                    "maxCloudCoverage": 100,
                    "mosaickingOrder": "leastCC",
                },
                "processing": {"upsampling": "NEAREST", "downsampling": "NEAREST", "harmonizeValues": True},
            }],
        },
        "output": {
            "resx": PIXEL_SIZE_METRES,
            "resy": PIXEL_SIZE_METRES,
            "responses": [{"identifier": "default", "format": {"type": "image/tiff"}}],
        },
        "evalscript": evalscript,
    }
    try:
        response = requests.post(
            PROCESS_URL,
            json=body,
            headers={"Authorization": f"Bearer {_get_access_token()}", "Accept": "image/tiff"},
            timeout=(30, 180),
        )
        if response.status_code == 401:
            global _ACCESS_TOKEN, _TOKEN_EXPIRES_AT
            _ACCESS_TOKEN, _TOKEN_EXPIRES_AT = None, 0
            response = requests.post(
                PROCESS_URL,
                json=body,
                headers={"Authorization": f"Bearer {_get_access_token()}", "Accept": "image/tiff"},
                timeout=(30, 180),
            )
        if response.status_code in {401, 403}:
            raise SatelliteProcessingError("Copernicus rejected this Sentinel Hub request. Confirm the OAuth client is active and has Sentinel Hub access.")
        response.raise_for_status()
        with rasterio.io.MemoryFile(response.content) as memory_file:
            with memory_file.open() as source:
                if source.count != len(bands):
                    raise SatelliteProcessingError("Copernicus returned a clipped image with an unexpected number of bands.")
                arrays = np.zeros((len(bands), *grid["shape"]), dtype=np.float32)
                for band_index in range(len(bands)):
                    reproject(
                        source=rasterio.band(source, band_index + 1),
                        destination=arrays[band_index],
                        src_transform=source.transform,
                        src_crs=source.crs,
                        src_nodata=source.nodata,
                        dst_transform=grid["transform"],
                        dst_crs=grid["crs"],
                        dst_nodata=0,
                        resampling=Resampling.nearest,
                    )
                profile = {
                    "driver": "GTiff",
                    "height": grid["shape"][0],
                    "width": grid["shape"][1],
                    "count": len(bands),
                    "dtype": "float32",
                    "crs": grid["crs"],
                    "transform": grid["transform"],
                    "compress": "deflate",
                }
                with rasterio.open(target, "w", **profile) as cached:
                    cached.write(arrays)
    except SatelliteProcessingError:
        raise
    except requests.HTTPError as exc:
        target.unlink(missing_ok=True)
        detail = ""
        if exc.response is not None:
            try:
                detail = str(exc.response.json().get("error", {}).get("message", ""))
            except ValueError:
                detail = exc.response.text[:300]
        raise SatelliteProcessingError(f"Copernicus field-image request failed: {detail or exc}") from exc
    except (requests.RequestException, rasterio.errors.RasterioError, ValueError) as exc:
        target.unlink(missing_ok=True)
        raise SatelliteProcessingError(f"Could not retrieve the field-sized satellite image from Copernicus: {exc}") from exc


def _save_timeline_map(item: dict, index: str, values: np.ndarray, roi_mask: np.ndarray) -> str:
    scene_key = str(item.get("id") or item.get("properties", {}).get("datetime") or "scene")
    filename = hashlib.sha256(f"{scene_key}:{index}".encode("utf-8")).hexdigest() + ".png"
    MAP_DIR.mkdir(parents=True, exist_ok=True)
    target = MAP_DIR / filename
    if not target.exists():
        encoded = _index_png(values, roi_mask).split(",", 1)[1]
        target.write_bytes(base64.b64decode(encoded))
    return f"/maps/{filename}"


def _read_on_grid(path: Path, grid: dict, resampling: Resampling, dtype: Any = np.float32) -> np.ndarray:
    destination = np.zeros(grid["shape"], dtype=dtype)
    try:
        with rasterio.open(path) as source:
            if source.crs is None:
                raise SatelliteProcessingError("A Sentinel-2 image band has no coordinate system.")
            reproject(
                source=rasterio.band(source, 1),
                destination=destination,
                src_transform=source.transform,
                src_crs=source.crs,
                src_nodata=source.nodata,
                dst_transform=grid["transform"],
                dst_crs=grid["crs"],
                dst_nodata=0,
                resampling=resampling,
            )
    except SatelliteProcessingError:
        raise
    except Exception as exc:
        raise SatelliteProcessingError(f"Could not read a Sentinel-2 image band: {exc}") from exc
    return destination


def _make_grid(geometry: dict) -> dict:
    polygon = shape(geometry)
    longitude, latitude = polygon.centroid.x, polygon.centroid.y
    zone = min(60, max(1, int((longitude + 180) // 6) + 1))
    epsg = (32600 if latitude >= 0 else 32700) + zone
    crs = f"EPSG:{epsg}"
    transformer = Transformer.from_crs("EPSG:4326", crs, always_xy=True)
    projected = transform_geometry(transformer.transform, polygon)
    left, bottom, right, top = projected.bounds
    pixel = PIXEL_SIZE_METRES
    left = np.floor(left / pixel) * pixel
    bottom = np.floor(bottom / pixel) * pixel
    right = np.ceil(right / pixel) * pixel
    top = np.ceil(top / pixel) * pixel
    width = max(1, int(round((right - left) / pixel)))
    height = max(1, int(round((top - bottom) / pixel)))
    if width * height > 8_000_000:
        raise SatelliteProcessingError("This field is too large to process on this computer at 20 m resolution. Draw a smaller area.")
    affine = from_origin(left, top, pixel, pixel)
    roi_mask = geometry_mask([mapping(projected)], out_shape=(height, width), transform=affine, invert=True)
    if not np.any(roi_mask):
        raise SatelliteProcessingError("The field boundary is too small to cover a 20 m satellite pixel.")
    return {"shape": (height, width), "transform": affine, "crs": crs, "bounds": (left, bottom, right, top), "roi_mask": roi_mask}


def _median(arrays: list[np.ndarray]) -> np.ndarray:
    if not arrays:
        return np.array([], dtype=np.float32)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", category=RuntimeWarning)
        return np.nanmedian(np.stack(arrays, axis=0), axis=0).astype(np.float32)


def _ndvi_png(ndvi: np.ndarray, roi_mask: np.ndarray) -> str:
    stops = np.array([
        [127, 39, 4], [217, 72, 1], [254, 224, 139], [166, 217, 106], [26, 152, 80],
    ], dtype=np.float32)
    normalized = np.clip((np.nan_to_num(ndvi, nan=-0.1) + 0.1) / 1.0, 0, 1) * (len(stops) - 1)
    low = np.floor(normalized).astype(np.int16)
    high = np.minimum(low + 1, len(stops) - 1)
    fraction = (normalized - low)[..., None]
    rgb = (stops[low] * (1 - fraction) + stops[high] * fraction).astype(np.uint8)
    alpha = (roi_mask & np.isfinite(ndvi)).astype(np.uint8) * 230
    return _png_data_url(np.dstack((rgb, alpha)))


def _index_png(values: np.ndarray, roi_mask: np.ndarray) -> str:
    stops = np.array([
        [127, 39, 4], [217, 72, 1], [254, 224, 139], [166, 217, 106], [26, 152, 80],
    ], dtype=np.float32)
    normalized = np.clip((np.nan_to_num(values, nan=-1.0) + 1.0) / 2.0, 0, 1) * (len(stops) - 1)
    low = np.floor(normalized).astype(np.int16)
    high = np.minimum(low + 1, len(stops) - 1)
    fraction = (normalized - low)[..., None]
    rgb = (stops[low] * (1 - fraction) + stops[high] * fraction).astype(np.uint8)
    alpha = (roi_mask & np.isfinite(values)).astype(np.uint8) * 230
    return _png_data_url(np.dstack((rgb, alpha)))


def _stress_png(stress: np.ndarray, roi_mask: np.ndarray) -> str:
    rgba = np.zeros((*stress.shape, 4), dtype=np.uint8)
    rgba[..., 0] = 215
    rgba[..., 1] = 48
    rgba[..., 2] = 39
    rgba[..., 3] = (stress & roi_mask).astype(np.uint8) * 225
    return _png_data_url(rgba)


def _png_data_url(rgba: np.ndarray) -> str:
    image = Image.fromarray(rgba, mode="RGBA")
    image.thumbnail((900, 900), Image.Resampling.BILINEAR)
    output = io.BytesIO()
    image.save(output, format="PNG", optimize=True)
    return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")


def _empty_result(geometry: dict, start_date: str, end_date: str) -> dict[str, Any]:
    return {
        "start_date": start_date,
        "end_date": end_date,
        "center": _center(geometry),
        "bounds": _bounds(geometry),
        "summary": {"image_count": 0, "baseline_years": 0},
        "observations": [],
        "ndvi_image": None,
        "true_color_image": None,
        "false_color_image": None,
        "stress_image": None,
    }


def _previous_year(value: date, years: int) -> date:
    try:
        return value.replace(year=value.year - years)
    except ValueError:
        return value.replace(year=value.year - years, day=28)


def _cloud_cover(item: dict) -> float:
    properties = item.get("properties", {})
    value = properties.get("eo:cloud_cover", properties.get("cloudCover", 100))
    try:
        return float(value)
    except (TypeError, ValueError):
        return 100.0


def _scene_date(item: dict) -> str:
    properties = item.get("properties", {})
    timestamp = properties.get("datetime") or properties.get("start_datetime") or ""
    try:
        return datetime.fromisoformat(timestamp.replace("Z", "+00:00")).date().isoformat()
    except (TypeError, ValueError):
        return str(item.get("id", "unknown"))[:10]


def _center(geometry: dict) -> list[float]:
    polygon = shape(geometry)
    return [float(polygon.centroid.y), float(polygon.centroid.x)]


def _bounds(geometry: dict) -> list[list[float]]:
    min_x, min_y, max_x, max_y = shape(geometry).bounds
    return [[float(min_y), float(min_x)], [float(max_y), float(max_x)]]


def _round(value: Any, digits: int = 3) -> float | None:
    return round(float(value), digits) if value is not None and np.isfinite(value) else None
