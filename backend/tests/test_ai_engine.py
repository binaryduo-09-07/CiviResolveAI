import json
from fastapi.testclient import TestClient
from app.main import app
from app.ai.ai_schemas import ComplaintUnderstanding
from app.ai.llm_client import GeminiClient
from app.ai.priority_engine import assess_priority
from app.ai.orchestrator import _fallback_analysis
from types import SimpleNamespace


def test_gemini_structured_client_validates_schema_without_real_network():
    class Interactions:
        def create(self, **kwargs):
            assert kwargs['model'] == 'test-model'
            assert kwargs['response_format']['mime_type'] == 'application/json'
            return SimpleNamespace(output_text=json.dumps({
                'category':'Water supply','subcategory':'Low pressure','problem_description':'Low water pressure',
                'severity':'Medium','safety_risks':[],'affected_people':None,'duration_hours':None,
                'location_sensitivity':'unknown','recommended_department':'Water & Drainage','suggested_priority':'Medium',
                'confidence':0.72,'missing_information':[],'explanation':'Water pressure is low.',
                'image_analysis':None,'likely_cause':'Unknown','recommended_action':'Inspect the supply line.',
                'evidence_available':'Citizen description','field_inspection_required':True
            }))
    client=GeminiClient();client.enabled=True;client.api_key='test-key';client.model='test-model';client._client=SimpleNamespace(interactions=Interactions())
    result=client.generate_structured('test',ComplaintUnderstanding)
    assert result.category.value=='Water supply'
    assert result.confidence==0.72


def test_gemini_timeout_and_retry_configuration_is_bounded(monkeypatch):
    monkeypatch.setenv('GEMINI_TIMEOUT_MS','240000')
    monkeypatch.setenv('GEMINI_MAX_ATTEMPTS','4')
    client=GeminiClient()
    assert client.timeout_ms==20000
    assert client.max_attempts==2


def test_local_fallback_finishes_before_complaint_submit_returns(monkeypatch):
    monkeypatch.setenv('CIVIC_EXTERNAL_PROCESSING_ENABLED','false')
    with TestClient(app) as client:
        token=client.post('/api/auth/login',json={'email':'citizen@civicresolve.in','password':'Citizen@123'}).json()['access_token']
        response=client.post('/api/complaints',headers={'Authorization':f'Bearer {token}'},data={
            'title':'Water collecting beside the crossing',
            'description':'Rain water has collected beside the crossing and pedestrians must walk in traffic.',
            'category':'Drainage and sewage','address':'Sector 15, Faridabad'
        })
        assert response.status_code==200,response.text
        complaint=response.json()['complaint']
        assert complaint['ai']['processing_status']=='fallback'
        assert complaint['status']=='Submitted'


def test_admin_retry_recovers_an_ai_job_stuck_in_processing():
    from datetime import datetime,timedelta,timezone
    from app.database import SessionLocal
    from app.models import AIProcessingResult
    with TestClient(app) as client:
        citizen=client.post('/api/auth/login',json={'email':'citizen@civicresolve.in','password':'Citizen@123'}).json()
        citizen_headers={'Authorization':f"Bearer {citizen['access_token']}"}
        created=client.post('/api/complaints',headers=citizen_headers,data={'title':'Stale AI retry check','description':'A report used to check the stale AI task recovery path.','category':'Water supply','address':'Test locality'}).json()['complaint']
        db=SessionLocal()
        try:
            row=db.query(AIProcessingResult).filter_by(complaint_id=created['id']).first()
            row.processing_status='processing';row.started_at=datetime.now(timezone.utc)-timedelta(minutes=3);db.commit()
        finally:db.close()
        admin=client.post('/api/auth/login',json={'email':'admin@civicresolve.in','password':'Admin@123'}).json()
        response=client.post(f"/api/ai/complaints/{created['public_id']}/process",headers={'Authorization':f"Bearer {admin['access_token']}"})
        assert response.status_code==200 and response.json()['status']=='queued'
        detail=client.get(f"/api/complaints/{created['public_id']}",headers=citizen_headers).json()
        assert detail['ai']['processing_status']=='fallback'


def test_deterministic_safety_override_is_critical():
    complaint=SimpleNamespace(title='Open manhole at a crossing',description='An open manhole is uncovered.',category='Drainage and sewage')
    analysis=_fallback_analysis(complaint,False)
    result=assess_priority(analysis,complaint.title,complaint.description,'market road')
    assert result['priority']=='Critical'
    assert result['safety_override'] is True


def test_five_complaint_examples_complete_in_fallback_mode(monkeypatch):
    from app.ai.orchestrator import llm_client
    monkeypatch.setattr(llm_client,'enabled',False)
    monkeypatch.setattr(llm_client,'api_key','')
    cases=[
        ('Deep pothole near bus stop','A deep pothole makes vehicles swerve near the bus stop.','Road damage / Potholes','Indiranagar, Bengaluru, Ward 1'),
        ('Streetlight is broken','The street light by the walking path has not worked this week.','Broken streetlights','Indiranagar, Bengaluru, Ward 2'),
        ('Garbage bins overflowing','Garbage and waste have overflowed beside the market.','Garbage accumulation','Indiranagar, Bengaluru, Ward 3'),
        ('Open manhole by school','An open manhole with sewage is beside the school entrance.','Drainage and sewage','Indiranagar, Bengaluru, Ward 4'),
        ('Low water pressure','Water supply pressure is low in the apartment lane.','Water supply','Indiranagar, Bengaluru, Ward 5'),
    ]
    with TestClient(app) as client:
        token=client.post('/api/auth/login',json={'email':'citizen@civicresolve.in','password':'Citizen@123'}).json()['access_token']
        headers={'Authorization':f'Bearer {token}'}
        outputs=[]
        for title,description,category,address in cases:
            form={'title':title,'description':description,'category':category,'address':address}
            if category=='Road damage / Potholes':
                created=client.post('/api/complaints',headers=headers,data=form,files={'image':('pothole.png',b'\x89PNG\r\n\x1a\n'+b'demo image bytes','image/png')})
            else:created=client.post('/api/complaints',headers=headers,data=form)
            assert created.status_code==200,created.text
            public_id=created.json()['complaint']['public_id']
            detail=client.get(f'/api/complaints/{public_id}',headers=headers).json()
            outputs.append(detail['ai']['result'])
            assert detail['ai']['processing_status']=='fallback'
            assert detail['department']=='Unassigned'
            assert detail['routing']['status']=='manual_review'
            assert detail['status']=='Submitted'
            if category=='Road damage / Potholes':
                assert detail['ai']['result']['image_analysis']['human_inspection_required'] is True
    assert len(outputs)==5
    assert {o['analysis']['category'] for o in outputs}>={'Road damage / Potholes','Broken streetlights','Garbage accumulation','Drainage and sewage','Water supply'}
    assert outputs[3]['priority']['priority']=='Critical'


def test_provider_outage_completes_with_fallback_without_leaking_provider_error(monkeypatch):
    from app.ai.orchestrator import llm_client
    monkeypatch.setenv('CIVIC_EXTERNAL_PROCESSING_ENABLED','true')

    class UnavailableInteractions:
        def create(self, **kwargs):
            raise RuntimeError('service temporarily unavailable; private response payload')

    monkeypatch.setattr(llm_client,'enabled',True)
    monkeypatch.setattr(llm_client,'api_key','configured-test-key')
    monkeypatch.setattr(llm_client,'max_attempts',1)
    monkeypatch.setattr(llm_client,'_client',SimpleNamespace(interactions=UnavailableInteractions()))
    with TestClient(app) as client:
        token=client.post('/api/auth/login',json={'email':'citizen@civicresolve.in','password':'Citizen@123'}).json()['access_token']
        headers={'Authorization':f'Bearer {token}'}
        response=client.post('/api/complaints',headers=headers,data={'title':'Streetlight outage near clinic','description':'A streetlight near the clinic has stopped working and the path is dark.','category':'Broken streetlights','address':'Koramangala, Bengaluru'})
        assert response.status_code==200
        public_id=response.json()['complaint']['public_id']
        detail=client.get(f'/api/complaints/{public_id}',headers=headers).json()
        assert detail['ai']['processing_status']=='fallback'
        assert detail['ai']['mode']=='fallback'
        assert detail['ai']['error_code']=='provider_unavailable'
        assert detail['department']=='Unassigned'
        assert detail['status']=='Submitted'
        assert 'private response payload' not in str(detail)


def test_ai_status_does_not_expose_secret():
    with TestClient(app) as client:
        token=client.post('/api/auth/login',json={'email':'admin@civicresolve.in','password':'Admin@123'}).json()['access_token']
        response=client.get('/api/ai/status',headers={'Authorization':f'Bearer {token}'})
        assert response.status_code==200
        assert 'api_key' not in response.json()
        assert 'secret' not in str(response.json()).lower()


def test_local_knowledge_assistant_and_admin_ai_metrics():
    with TestClient(app) as client:
        login=client.post('/api/auth/login',json={'email':'citizen@civicresolve.in','password':'Citizen@123'}).json()
        citizen_headers={'Authorization':f"Bearer {login['access_token']}"}
        response=client.post('/api/ai/assistant',headers=citizen_headers,json={'question':'How can I report a pothole and what details should I include?'})
        assert response.status_code==200
        assert response.json()['source_titles']
        assert 'not verified government policy' in response.json()['answer'].lower() or response.json()['mode']=='gemini-rag'
        admin=client.post('/api/auth/login',json={'email':'admin@civicresolve.in','password':'Admin@123'}).json()
        admin_headers={'Authorization':f"Bearer {admin['access_token']}"}
        assert client.get('/api/ai/admin/overview',headers=admin_headers).status_code==200
        rules=client.get('/api/ai/routing-rules',headers=admin_headers)
        assert rules.status_code==200 and len(rules.json())>=5
