from __future__ import annotations

from copy import deepcopy

from pyproj import Geod
from shapely.geometry import shape


class FieldValidationError(ValueError):
    pass


def validate_field(feature: dict) -> dict:
    """Validate a drawn GeoJSON feature and attach a geodesic area estimate."""
    if not isinstance(feature, dict):
        raise FieldValidationError("Draw a field boundary on the map first.")
    geometry_data = feature.get("geometry") if feature.get("type") == "Feature" else feature
    if not geometry_data or geometry_data.get("type") not in {"Polygon", "MultiPolygon"}:
        raise FieldValidationError("A field must be a polygon or rectangle.")
    try:
        geom = shape(geometry_data)
    except Exception as exc:
        raise FieldValidationError("The field boundary is not valid GeoJSON.") from exc
    if geom.is_empty or not geom.is_valid or geom.area <= 0:
        raise FieldValidationError("The field boundary is empty or self-intersecting. Please redraw it.")
    # Map boundaries use longitude/latitude; reject likely coordinate-order mistakes and huge accidental polygons.
    minx, miny, maxx, maxy = geom.bounds
    if minx < -180 or maxx > 180 or miny < -90 or maxy > 90:
        raise FieldValidationError("Coordinates must be longitude/latitude in decimal degrees.")
    square_metres, _ = Geod(ellps="WGS84").geometry_area_perimeter(geom)
    hectares = abs(square_metres) / 10_000
    if hectares < 0.05:
        raise FieldValidationError("The selected area is very small. Draw a field of at least 0.05 hectares.")
    if hectares > 20_000:
        raise FieldValidationError("The selected area is too large for a field analysis (maximum 20,000 hectares).")
    result = deepcopy(feature)
    result.setdefault("type", "Feature")
    result.setdefault("properties", {})
    result["properties"]["area_ha"] = round(hectares, 4)
    return result

