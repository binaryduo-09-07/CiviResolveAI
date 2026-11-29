import json
from types import SimpleNamespace

import pytest

from app.gis import GeoJSONError, suggest_department, validate_feature_collection
from app.settings import validate_runtime_settings
from app.speech import transcribe, translate
from app.ai.orchestrator import _fallback_analysis
from app.ai.priority_engine import assess_priority


def feature_collection(*features):
    return {"type":"FeatureCollection","features":list(features)}


def feature(name, code, polygon):
    return {"type":"Feature","properties":{"name":name,"department_code":code},"geometry":{"type":"Polygon","coordinates":[polygon]}}


SQUARE=[[0,0],[2,0],[2,2],[0,2],[0,0]]


def test_geojson_import_validation_and_department_codes():
    result=validate_feature_collection(feature_collection(feature("Ward A","RDI",SQUARE)),{"RDI"})
    assert result[0]["name"]=="Ward A"
    with pytest.raises(GeoJSONError):
        validate_feature_collection(feature_collection(feature("Ward A","UNKNOWN",SQUARE)),{"RDI"})


def test_admin_can_import_and_activate_auditable_jurisdiction_dataset():
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as client:
        auth=client.post("/api/auth/login",json={"email":"admin@civicresolve.in","password":"Admin@123"}).json()
        headers={"Authorization":f"Bearer {auth['access_token']}"}
        geo=feature_collection(feature("Fictional QA polygon","RDI",SQUARE))
        response=client.post("/api/admin/jurisdictions/import",headers=headers,data={"name":"QA test data","version":"test-v1","source":"QA fixture, not an official boundary"},files={"file":("test.geojson",json.dumps(geo).encode(),"application/geo+json")})
        assert response.status_code==200,response.text
        assert response.json()["active"] is False and response.json()["feature_count"]==1
        activate=client.post(f"/api/admin/jurisdictions/{response.json()['id']}/activate",headers=headers,json={"source_verified":True})
        assert activate.status_code==200 and activate.json()["active"] is True
        report=client.post("/api/complaints",headers={"Authorization":f"Bearer {client.post('/api/auth/login',json={'email':'citizen@civicresolve.in','password':'Citizen@123'}).json()['access_token']}"},data={"title":"GIS QA location","description":"A sufficiently long description for a GIS routing test.","category":"Road damage / Potholes","address":"QA test location","latitude":"1","longitude":"1"})
        assert report.status_code==200,report.text
        routing=report.json()["complaint"]["routing"]
        assert routing["status"]=="suggested" and routing["dataset_version"]=="test-v1"
        assert report.json()["complaint"]["department"]=="Unassigned"


class FakeDB:
    def __init__(self, dataset=None, boundaries=()): self.dataset=dataset;self.boundaries=list(boundaries)
    def query(self, model): return FakeQuery(self,model)
    def get(self, model, ident): return SimpleNamespace(name="Roads") if ident==1 else None


class FakeQuery:
    def __init__(self, db, model): self.db=db;self.model=model
    def filter_by(self, **kwargs): return self
    def order_by(self, *args): return self
    def first(self): return self.db.dataset
    def all(self): return self.db.boundaries


def test_gis_inside_outside_overlap_missing_coordinates_and_missing_dataset():
    dataset=SimpleNamespace(id=7,version="official-v1")
    boundary=SimpleNamespace(id=4,name="Ward A",department_id=1,geometry_json=json.dumps({"type":"Polygon","coordinates":[SQUARE]}))
    inside=suggest_department(FakeDB(dataset,[boundary]),1,1)
    assert inside["status"]=="suggested" and inside["department_id"]==1
    assert suggest_department(FakeDB(dataset,[boundary]),3,3)["reason_code"]=="outside_all_boundaries"
    overlap=suggest_department(FakeDB(dataset,[boundary,boundary]),1,1)
    assert overlap["reason_code"]=="overlapping_boundaries"
    assert suggest_department(FakeDB(dataset,[boundary]),None,None)["reason_code"]=="missing_coordinates"
    assert suggest_department(FakeDB(),1,1)["reason_code"]=="dataset_unavailable"


def test_speech_provider_failure_and_unsupported_language_fall_back(monkeypatch):
    monkeypatch.setenv("CIVIC_EXTERNAL_PROCESSING_ENABLED","true")
    monkeypatch.setenv("SPEECH_TO_TEXT_URL","https://speech.invalid")
    monkeypatch.setenv("TRANSLATION_PROVIDER_URL","https://translate.invalid")
    monkeypatch.setattr("app.speech._request_json",lambda *a,**k: (_ for _ in ()).throw(TimeoutError()))
    assert transcribe(b"audio","en")[1]=="manual_review"
    assert translate("नमस्ते","hi")[1]=="manual_review"
    assert transcribe(b"audio","xx")[2]=="unsupported_language"


def test_transcript_remains_original_in_report_and_requires_translation_review():
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as client:
        auth=client.post("/api/auth/login",json={"email":"citizen@civicresolve.in","password":"Citizen@123"}).json()
        headers={"Authorization":f"Bearer {auth['access_token']}"}
        response=client.post("/api/complaints",headers=headers,data={"title":"Hindi transcript test","description":"A long enough report description for voice transcript preservation.","category":"Water supply","address":"Test Area","voice_transcript":"मूल शिकायत का पाठ","voice_language":"hi"})
        assert response.status_code==200,response.text
        voice=response.json()["complaint"]["voice"]
        assert voice["transcript"]=="मूल शिकायत का पाठ"
        assert voice["translated_text"] is None and voice["manual_review_required"] is True


def test_hazard_phrase_is_precautionary_not_a_score_and_respects_negation():
    direct=SimpleNamespace(title="Open manhole",description="An uncovered open manhole is beside the crossing.",category="Drainage and sewage")
    assert assess_priority(_fallback_analysis(direct,False),direct.title,direct.description,"Road") ["safety_override"] is True
    negated=SimpleNamespace(title="No open manhole",description="There is no open manhole at this address.",category="Drainage and sewage")
    result=assess_priority(_fallback_analysis(negated,False),negated.title,negated.description,"Road")
    assert result["safety_override"] is False
    assert "confidence" not in assess_priority(_fallback_analysis(direct,False),direct.title,direct.description,"Road")


def test_production_settings_reject_demo_and_missing_dependencies(monkeypatch):
    monkeypatch.setenv("CIVIC_ENVIRONMENT","production")
    monkeypatch.setenv("CIVIC_DEMO_MODE","true")
    with pytest.raises(RuntimeError,match="CIVIC_DEMO_MODE=false"):
        validate_runtime_settings()


def test_knowledge_assistant_respects_external_processing_opt_in(monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.ai.llm_client import GeminiClient
    monkeypatch.setenv("CIVIC_EXTERNAL_PROCESSING_ENABLED","false")
    monkeypatch.setattr(GeminiClient,"available",property(lambda self:True))
    monkeypatch.setattr(GeminiClient,"generate_structured",lambda *args,**kwargs: (_ for _ in ()).throw(AssertionError("must not call Gemini")))
    with TestClient(app) as client:
        auth=client.post("/api/auth/login",json={"email":"citizen@civicresolve.in","password":"Citizen@123"}).json()
        response=client.post("/api/ai/assistant",headers={"Authorization":f"Bearer {auth['access_token']}"},json={"question":"How do I report a pothole?"})
        assert response.status_code==200,response.text
        assert response.json()["mode"]=="local-rag-fallback"
