from fastapi.testclient import TestClient
from app.main import app
from pathlib import Path

PNG_BYTES=(Path(__file__).resolve().parents[1]/'demo_assets'/'repaired_pothole.png').read_bytes()


def test_health_and_seeded_auth():
    with TestClient(app) as client:
        assert client.get('/api/health').json()['status'] == 'ok'
        response = client.post('/api/auth/login', json={
            'email': 'citizen@civicresolve.in', 'password': 'Citizen@123'
        })
        assert response.status_code == 200
        assert response.json()['user']['role'] == 'citizen'


def test_role_scoping_and_admin_guard():
    with TestClient(app) as client:
        login = client.post('/api/auth/login', json={
            'email': 'citizen@civicresolve.in', 'password': 'Citizen@123'
        }).json()
        headers = {'Authorization': f"Bearer {login['access_token']}"}
        complaints = client.get('/api/complaints', headers=headers)
        assert complaints.status_code == 200
        assert len(complaints.json()) >= 1
        assert client.get('/api/admin/overview', headers=headers).status_code == 403


def test_authority_department_scope_and_rejection_reason():
    with TestClient(app) as client:
        login = client.post('/api/auth/login', json={
            'email': 'roads@civicresolve.in', 'password': 'Authority@123'
        }).json()
        headers = {'Authorization': f"Bearer {login['access_token']}"}
        rows = client.get('/api/complaints', headers=headers).json()
        assigned_rows=[row for row in rows if row['department']=='Roads & Infrastructure']
        assert assigned_rows
        target = assigned_rows[0]['public_id']
        missing_reason = client.patch(f'/api/complaints/{target}/status', headers=headers, json={'status':'Rejected'})
        assert missing_reason.status_code == 422
        ok = client.patch(f'/api/complaints/{target}/status', headers=headers, json={'status':'Escalated'})
        assert ok.status_code == 200
        detail = client.get(f'/api/complaints/{target}', headers=headers).json()
        assert detail['history'][-1]['to_status'] == 'Escalated'


def test_media_requires_authentication():
    with TestClient(app) as client:
        assert client.get('/api/uploads/unknown.jpg').status_code == 401


def test_demo_dataset_and_database_analytics():
    with TestClient(app) as client:
        token=client.post('/api/auth/login',json={'email':'admin@civicresolve.in','password':'Admin@123'}).json()['access_token']
        headers={'Authorization':f'Bearer {token}'}
        overview=client.get('/api/admin/overview',headers=headers).json()
        assert overview['total']>=40
        users=client.get('/api/admin/users',headers=headers).json()
        assert sum(item['role']=='citizen' for item in users)>=30
        assert sum(item['role']=='authority' for item in users)>=10
        assert len(client.get('/api/meta').json()['departments'])>=5
        complaints=client.get('/api/complaints',headers=headers).json()
        sample_photos=[image for complaint in complaints for image in complaint['images'] if image['type']=='completion']
        assert len(sample_photos)>=2
        assert all(client.get(f"http://testserver{image['url']}",headers=headers).status_code==200 for image in sample_photos[:2])
        analytics=client.get('/api/admin/analytics',headers=headers).json()
        assert len(analytics['monthly_trends'])==12
        assert analytics['department_distribution']
        assert analytics['category_distribution']
        assert client.get('/api/admin/sla-rules',headers=headers).json()[0]['sample'] is True


def test_notifications_are_private_and_mark_read():
    with TestClient(app) as client:
        login=client.post('/api/auth/login',json={'email':'citizen@civicresolve.in','password':'Citizen@123'}).json()
        headers={'Authorization':f"Bearer {login['access_token']}"}
        rows=client.get('/api/notifications',headers=headers).json()
        assert rows and any(row['kind']=='received' for row in rows)
        first=rows[0]
        assert client.patch(f"/api/notifications/{first['id']}/read",headers=headers).status_code==200
        admin=client.post('/api/auth/login',json={'email':'admin@civicresolve.in','password':'Admin@123'}).json()
        other={'Authorization':f"Bearer {admin['access_token']}"}
        assert client.patch(f"/api/notifications/{first['id']}/read",headers=other).status_code==404


def test_field_staff_can_only_see_and_upload_to_assigned_work():
    with TestClient(app) as client:
        login=client.post('/api/auth/login',json={'email':'field1@civicresolve.in','password':'Field@123'}).json()
        headers={'Authorization':f"Bearer {login['access_token']}"}
        rows=client.get('/api/complaints',headers=headers)
        assert rows.status_code==200 and rows.json()
        assert all(row['assigned_staff_id'] is not None for row in rows.json())
        complaint=rows.json()[0]
        upload=client.post(f"/api/complaints/{complaint['public_id']}/completion-photo",headers=headers,files={'image':('repair.png',PNG_BYTES,'image/png')})
        assert upload.status_code==200


def test_invalid_status_jump_is_rejected():
    with TestClient(app) as client:
        login=client.post('/api/auth/login',json={'email':'roads@civicresolve.in','password':'Authority@123'}).json()
        headers={'Authorization':f"Bearer {login['access_token']}"}
        rows=client.get('/api/complaints',headers=headers).json()
        assert rows
        assigned=next(row for row in rows if row['department']=='Roads & Infrastructure')
        response=client.patch(f"/api/complaints/{assigned['public_id']}/status",headers=headers,json={'status':'Closed'})
        assert response.status_code==409


def test_repeated_status_update_is_conflict_without_duplicate_history():
    with TestClient(app) as client:
        login=client.post('/api/auth/login',json={'email':'roads@civicresolve.in','password':'Authority@123'}).json()
        headers={'Authorization':f"Bearer {login['access_token']}"}
        target=next(row for row in client.get('/api/complaints',headers=headers).json() if row['department']=='Roads & Infrastructure' and row['status']!='Escalated')
        path=f"/api/complaints/{target['public_id']}/status"
        first=client.patch(path,headers=headers,json={'status':'Escalated','reason':'QA escalation test'})
        assert first.status_code==200
        detail=client.get(path.rsplit('/status',1)[0],headers=headers).json()
        history_count=len(detail['history'])
        repeated=client.patch(path,headers=headers,json={'status':'Escalated','reason':'QA repeated request'})
        assert repeated.status_code==409
        assert len(client.get(path.rsplit('/status',1)[0],headers=headers).json()['history'])==history_count


def test_backend_sla_scan_escalates_once_and_notifies():
    from datetime import datetime, timedelta, timezone
    from app.database import SessionLocal
    from app.models import Complaint
    from app.main import scan_overdue_complaints
    with TestClient(app) as client:
        citizen=client.post('/api/auth/login',json={'email':'citizen@civicresolve.in','password':'Citizen@123'}).json()
        headers={'Authorization':f"Bearer {citizen['access_token']}"}
        created=client.post('/api/complaints',headers=headers,data={'title':'Overdue drain issue','description':'A blocked drain is overflowing next to the public sidewalk.','category':'Drainage and sewage','address':'Indiranagar, Bengaluru'})
        assert created.status_code==200
        public_id=created.json()['complaint']['public_id']
        db=SessionLocal()
        try:
            complaint=db.query(Complaint).filter_by(public_id=public_id).one()
            complaint.due_at=datetime.now(timezone.utc)-timedelta(hours=1)
            complaint.status='In Progress'
            db.commit()
        finally:db.close()
        assert scan_overdue_complaints()==1
        assert scan_overdue_complaints()==0
        detail=client.get(f'/api/complaints/{public_id}',headers=headers).json()
        assert detail['status']=='Escalated'
        assert detail['history'][-1]['to_status']=='Escalated'
        notifications=client.get('/api/notifications',headers=headers).json()
        assert any(item['kind']=='escalated' and item['public_id']==public_id for item in notifications)


def test_end_to_end_field_work_and_citizen_verification():
    with TestClient(app) as client:
        citizen=client.post('/api/auth/login',json={'email':'citizen@civicresolve.in','password':'Citizen@123'}).json()
        citizen_headers={'Authorization':f"Bearer {citizen['access_token']}"}
        report=client.post('/api/complaints',headers=citizen_headers,data={'title':'Pothole beside school crossing','description':'A wide pothole is damaging bicycles near the school crossing.','category':'Road damage / Potholes','address':'Indiranagar, Bengaluru','latitude':'12.9784','longitude':'77.6408'},files={'image':('pothole.png',PNG_BYTES,'image/png')})
        assert report.status_code==200,report.text
        public_id=report.json()['complaint']['public_id']
        created=client.get(f'/api/complaints/{public_id}',headers=citizen_headers).json()
        assert created['latitude']==12.9784 and created['images']
        assert created['ai']['processing_status'] in {'fallback','completed'}
        assert created['department']=='Unassigned'
        assert created['routing']['status']=='manual_review'

        authority=client.post('/api/auth/login',json={'email':'roads@civicresolve.in','password':'Authority@123'}).json()
        authority_headers={'Authorization':f"Bearer {authority['access_token']}"}
        staff=client.get('/api/staff',headers=authority_headers).json()
        field_worker=next(item for item in staff if item['department_id']==authority['user']['department_id'])
        assert client.post(f'/api/complaints/{public_id}/assign',headers=authority_headers,json={'department_id':authority['user']['department_id'],'staff_id':next(item['id'] for item in staff if item['department_id']==authority['user']['department_id'])}).status_code==200
        assert client.patch(f'/api/complaints/{public_id}/status',headers=authority_headers,json={'status':'Under Inspection'}).status_code==200
        assert client.patch(f'/api/complaints/{public_id}/status',headers=authority_headers,json={'status':'In Progress'}).status_code==200

        field_login=client.post('/api/auth/login',json={'email':field_worker['email'],'password':'Field@123'}).json()
        field_headers={'Authorization':f"Bearer {field_login['access_token']}"}
        assert any(row['public_id']==public_id for row in client.get('/api/complaints',headers=field_headers).json())
        evidence=client.post(f'/api/complaints/{public_id}/completion-photo',headers=field_headers,files={'image':('repair.png',PNG_BYTES,'image/png')})
        assert evidence.status_code==200
        assert client.patch(f'/api/complaints/{public_id}/status',headers=authority_headers,json={'status':'Resolved'}).status_code==200
        authority_detail=client.get(f'/api/complaints/{public_id}',headers=authority_headers).json()
        assert any(image['type']=='completion' for image in authority_detail['images'])
        verified=client.post(f'/api/complaints/{public_id}/resolution-decision',headers=citizen_headers,json={'decision':'confirm'})
        assert verified.status_code==200 and verified.json()['status']=='Closed'
        citizen_detail=client.get(f'/api/complaints/{public_id}',headers=citizen_headers).json()
        assert [item['to_status'] for item in citizen_detail['history']][-2:]==['Citizen Verified','Closed']


def test_duplicate_complaints_create_reviewable_candidate():
    with TestClient(app) as client:
        login=client.post('/api/auth/login',json={'email':'citizen@civicresolve.in','password':'Citizen@123'}).json()
        headers={'Authorization':f"Bearer {login['access_token']}"}
        form={'title':'Large pothole on 4th Cross','description':'A large pothole is damaging vehicles near the corner shop on 4th Cross.','category':'Road damage / Potholes','address':'Indiranagar, Bengaluru, Ward 2'}
        first=client.post('/api/complaints',headers=headers,data=form).json()['complaint']
        second=client.post('/api/complaints',headers=headers,data=form).json()['complaint']
        ai=client.get(f"/api/ai/complaints/{second['public_id']}",headers=headers).json()
        assert any(item['public_id']==first['public_id'] for item in ai['duplicates'])
        authority=client.post('/api/auth/login',json={'email':'roads@civicresolve.in','password':'Authority@123'}).json()
        review=client.post(f"/api/ai/duplicates/{ai['duplicates'][0]['candidate_record_id']}/review",headers={'Authorization':f"Bearer {authority['access_token']}"},json={'status':'confirmed'})
        assert review.status_code==200


def test_all_four_roles_authenticate_and_enforce_boundaries():
    accounts=[
        ('citizen@civicresolve.in','Citizen@123','citizen'),
        ('roads@civicresolve.in','Authority@123','authority'),
        ('admin@civicresolve.in','Admin@123','admin'),
        ('field1@civicresolve.in','Field@123','field_staff'),
    ]
    with TestClient(app) as client:
        tokens={}
        for email,password,role in accounts:
            response=client.post('/api/auth/login',json={'email':email,'password':password})
            assert response.status_code==200
            tokens[role]=response.json()['access_token']
            headers={'Authorization':f"Bearer {tokens[role]}"}
            assert client.get('/api/auth/me',headers=headers).json()['role']==role

        assert client.post('/api/auth/login',json={'email':'citizen@civicresolve.in','password':'incorrect'}).status_code==401
        assert client.get('/api/admin/overview').status_code==401
        assert client.get('/api/admin/overview',headers={'Authorization':f"Bearer {tokens['citizen']}"}).status_code==403
        assert client.get('/api/admin/overview',headers={'Authorization':f"Bearer {tokens['authority']}"}).status_code==403
        assert client.get('/api/staff',headers={'Authorization':f"Bearer {tokens['field_staff']}"}).status_code==403
        assert client.get('/api/admin/overview',headers={'Authorization':f"Bearer {tokens['admin']}"}).status_code==200
        assert client.get('/api/auth/me',headers={'Authorization':f"Bearer {tokens['admin']}x"}).status_code==401

        authority_headers={'Authorization':f"Bearer {tokens['authority']}"}
        electric=next(row for row in client.get('/api/complaints',headers={'Authorization':f"Bearer {tokens['admin']}"}).json() if row['department']=='Electrical Services')
        assert client.get(f"/api/complaints/{electric['public_id']}",headers=authority_headers).status_code==403
        assert client.patch(f"/api/complaints/{electric['public_id']}/status",headers=authority_headers,json={'status':'Rejected','reason':'Not in scope'}).status_code==403


def test_optional_image_and_rejects_invalid_image_without_creating_report():
    with TestClient(app) as client:
        login=client.post('/api/auth/login',json={'email':'citizen@civicresolve.in','password':'Citizen@123'}).json()
        headers={'Authorization':f"Bearer {login['access_token']}"}
        fields={'title':'Broken pavement by clinic','description':'A section of pavement is broken and creates a trip hazard.','category':'Public infrastructure','address':'Jayanagar, Bengaluru'}
        before=len(client.get('/api/complaints',headers=headers).json())
        accepted=client.post('/api/complaints',headers=headers,data=fields)
        assert accepted.status_code==200
        assert accepted.json()['complaint']['images']==[]
        after_optional=len(client.get('/api/complaints',headers=headers).json())
        assert after_optional==before+1
        bad=client.post('/api/complaints',headers=headers,data={**fields,'title':'Invalid uploaded content'},files={'image':('not-an-image.png',b'not a png','image/png')})
        assert bad.status_code==415
        assert len(client.get('/api/complaints',headers=headers).json())==after_optional
        status=client.patch(f"/api/complaints/{accepted.json()['complaint']['public_id']}/status",headers=headers,json={'status':'Resolved'})
        assert status.status_code==403


def test_registered_password_is_hashed_and_completion_images_are_private():
    from app.database import SessionLocal
    from app.models import User
    from app.security import verify_password
    with TestClient(app) as client:
        password='PrivateQA@345'
        registration=client.post('/api/auth/register',json={'name':'QA Citizen','email':'qa.password@civicresolve.in','password':password})
        assert registration.status_code==200
        db=SessionLocal()
        try:
            user=db.query(User).filter_by(email='qa.password@civicresolve.in').one()
            assert user.password_hash!=password
            assert verify_password(password,user.password_hash)
        finally:
            db.close()

        admin=client.post('/api/auth/login',json={'email':'admin@civicresolve.in','password':'Admin@123'}).json()
        admin_headers={'Authorization':f"Bearer {admin['access_token']}"}
        sample=next(row for row in client.get('/api/complaints',headers=admin_headers).json() if row['public_id']=='CR-DEMO-0006')
        completion=next(image for image in sample['images'] if image['type']=='completion')
        assert client.get(completion['url'],headers=admin_headers).status_code==200
        qa_headers={'Authorization':f"Bearer {registration.json()['access_token']}"}
        assert client.get(completion['url'],headers=qa_headers).status_code==404
        assert client.get(completion['url']).status_code==401
