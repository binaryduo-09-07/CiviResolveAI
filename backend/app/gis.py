"""Validation and point-in-polygon helpers for imported jurisdiction GeoJSON."""
from __future__ import annotations
import json
import math


class GeoJSONError(ValueError):
    pass


def _position(value):
    if not isinstance(value, list) or len(value) < 2:
        raise GeoJSONError("Each coordinate must contain longitude and latitude")
    lon, lat = value[0], value[1]
    if isinstance(lon, bool) or isinstance(lat, bool) or not isinstance(lon, (int, float)) or not isinstance(lat, (int, float)):
        raise GeoJSONError("Coordinates must be numeric WGS84 longitude/latitude")
    if not math.isfinite(lon) or not math.isfinite(lat) or not -180 <= lon <= 180 or not -90 <= lat <= 90:
        raise GeoJSONError("Coordinates are outside WGS84 bounds")


def _ring_valid(ring):
    if not isinstance(ring, list) or len(ring) < 4:
        raise GeoJSONError("Polygon rings require at least four positions")
    for point in ring:
        _position(point)
    if ring[0][:2] != ring[-1][:2]:
        raise GeoJSONError("Polygon rings must be closed")


def validate_feature_collection(data: dict, department_codes: set[str]) -> list[dict]:
    if not isinstance(data, dict) or data.get("type") != "FeatureCollection":
        raise GeoJSONError("Expected a GeoJSON FeatureCollection")
    features = data.get("features")
    if not isinstance(features, list) or not features or len(features) > 5000:
        raise GeoJSONError("FeatureCollection must contain between 1 and 5000 features")
    result = []
    for index, feature in enumerate(features):
        properties = feature.get("properties") if isinstance(feature, dict) else None
        geometry = feature.get("geometry") if isinstance(feature, dict) else None
        if not isinstance(feature, dict) or feature.get("type")!="Feature" or not isinstance(properties, dict) or not properties.get("name") or not properties.get("department_code"):
            raise GeoJSONError(f"Feature {index + 1} requires properties.name and properties.department_code")
        code = str(properties["department_code"]).strip().upper()
        if code not in department_codes:
            raise GeoJSONError(f"Feature {index + 1} references an unknown department_code")
        if not isinstance(geometry, dict) or geometry.get("type") not in {"Polygon", "MultiPolygon"}:
            raise GeoJSONError(f"Feature {index + 1} geometry must be Polygon or MultiPolygon")
        coordinates = geometry.get("coordinates")
        polygons = [coordinates] if geometry["type"] == "Polygon" else coordinates
        if not isinstance(polygons, list) or not polygons:
            raise GeoJSONError(f"Feature {index + 1} has no polygon coordinates")
        for polygon in polygons:
            if not isinstance(polygon, list) or not polygon:
                raise GeoJSONError(f"Feature {index + 1} has an invalid polygon")
            for ring in polygon:
                _ring_valid(ring)
        result.append({"name": str(properties["name"]).strip()[:160], "department_code": code, "geometry": geometry})
    return result


def _on_segment(point, a, b, epsilon=1e-10):
    x, y = point
    cross = (x-a[0])*(b[1]-a[1]) - (y-a[1])*(b[0]-a[0])
    return abs(cross) <= epsilon and min(a[0],b[0])-epsilon <= x <= max(a[0],b[0])+epsilon and min(a[1],b[1])-epsilon <= y <= max(a[1],b[1])+epsilon


def point_in_ring(lon: float, lat: float, ring: list) -> bool:
    inside = False
    for index in range(len(ring)-1):
        a, b = ring[index], ring[index+1]
        if _on_segment((lon,lat), a, b):
            return True
        if (a[1] > lat) != (b[1] > lat):
            cross_lon = (b[0]-a[0])*(lat-a[1])/(b[1]-a[1])+a[0]
            if lon < cross_lon:
                inside = not inside
    return inside


def point_in_geometry(lon: float, lat: float, geometry: dict) -> bool:
    polygons = [geometry["coordinates"]] if geometry["type"] == "Polygon" else geometry["coordinates"]
    for polygon in polygons:
        if point_in_ring(lon, lat, polygon[0]) and not any(point_in_ring(lon,lat,hole) for hole in polygon[1:]):
            return True
    return False


def parse_geojson(raw: bytes) -> dict:
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise GeoJSONError("Upload must be valid UTF-8 GeoJSON") from exc


def suggest_department(db, latitude: float | None, longitude: float | None) -> dict:
    """Return an auditable suggestion; never writes the complaint's final assignment."""
    from .models import JurisdictionDataset, JurisdictionBoundary, Department
    if latitude is None or longitude is None:
        return {"status":"manual_review","dataset":None,"department_id":None,"department":None,"matches":[],"reason_code":"missing_coordinates"}
    dataset=db.query(JurisdictionDataset).filter_by(active=True).order_by(JurisdictionDataset.created_at.desc()).first()
    if not dataset:
        return {"status":"manual_review","dataset":None,"department_id":None,"department":None,"matches":[],"reason_code":"dataset_unavailable"}
    matches=[]
    for boundary in db.query(JurisdictionBoundary).filter_by(dataset_id=dataset.id).all():
        if point_in_geometry(longitude,latitude,json.loads(boundary.geometry_json)):
            department=db.get(Department,boundary.department_id)
            matches.append({"boundary_id":boundary.id,"name":boundary.name,"department_id":boundary.department_id,"department":department.name if department else None})
    if len(matches)==1 and matches[0]["department_id"]:
        return {"status":"suggested","dataset":dataset,"department_id":matches[0]["department_id"],"department":matches[0]["department"],"matches":matches,"reason_code":"single_boundary_match"}
    code="outside_all_boundaries" if not matches else "overlapping_boundaries"
    return {"status":"manual_review","dataset":dataset,"department_id":None,"department":None,"matches":matches,"reason_code":code}
