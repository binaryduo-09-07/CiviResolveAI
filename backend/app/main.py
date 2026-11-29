from .settings import demo_mode_enabled, environment, validate_runtime_settings, env_bool
validate_runtime_settings()

from fastapi import FastAPI, Depends, HTTPException, UploadFile, File, Form, Query, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import func, desc, and_, or_
from pydantic import BaseModel, EmailStr, Field
from typing import Optional
from datetime import datetime, timedelta, timezone
import asyncio, logging
from pathlib import Path
import uuid, shutil, json, secrets, os
from contextlib import asynccontextmanager
from .database import Base, engine, get_db, SessionLocal, upgrade_schema
from .models import User, Department, FieldStaff, Complaint, ComplaintImage, ComplaintVoiceInput, ComplaintStatusHistory, Assignment, CitizenFeedback, AuditLog, ComplaintRemark, AIProcessingResult, RoutingRule, Notification, SLARule, EscalationHistory, JurisdictionDataset, JurisdictionBoundary, RoutingDecision
from .security import hash_password, verify_password, create_token, decode_token
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from .storage import storage
from .gis import GeoJSONError, parse_geojson, validate_feature_collection, suggest_department
from .speech import SUPPORTED_LANGUAGES, transcribe, translate

@asynccontextmanager
async def lifespan(app):
    validate_runtime_settings()
    demo_mode = demo_mode_enabled()
    if demo_mode:
        seed()
        ensure_demo_dataset()
    else:
        bootstrap_initial_admin()
    bootstrap_ai_registry(demo_mode=demo_mode)
    # The prototype scanner is development-only. Production needs a durable worker.
    scheduler = asyncio.create_task(escalation_scheduler()) if environment() != "production" else None
    ai_scheduler = asyncio.create_task(ai_recovery_scheduler()) if environment() != "production" else None
    yield
    for task in (scheduler, ai_scheduler):
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

app = FastAPI(title="CivicResolve AI API", version="1.0.0", description="Civic issue reporting and resolution platform", lifespan=lifespan)
allowed_origins = [
    origin.strip()
    for origin in os.getenv(
        "CIVIC_ALLOWED_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173",
    ).split(",")
    if origin.strip()
]
app.add_middleware(CORSMiddleware, allow_origins=allowed_origins, allow_credentials=True, allow_methods=["*"], allow_headers=["*"])
UPLOAD_DIR = Path(os.getenv("CIVIC_UPLOAD_DIR", Path(__file__).resolve().parents[1] / "uploads"))
Base.metadata.create_all(bind=engine)
upgrade_schema()
bearer = HTTPBearer(auto_error=False)
CATEGORIES = ["Road damage / Potholes", "Broken streetlights", "Garbage accumulation", "Drainage and sewage", "Water supply", "Public infrastructure"]
STATUSES = ["Submitted", "AI Processing", "Assigned", "Under Inspection", "In Progress", "Resolved", "Citizen Verified", "Closed", "Reopened", "Rejected", "Escalated"]
ALLOWED_TRANSITIONS={"Submitted":{"AI Processing","Assigned","Rejected","Escalated"},"AI Processing":{"Submitted","Assigned","Rejected","Escalated"},"Assigned":{"Under Inspection","In Progress","Rejected","Escalated"},"Under Inspection":{"In Progress","Resolved","Rejected","Escalated"},"In Progress":{"Resolved","Rejected","Escalated"},"Resolved":{"Citizen Verified","Closed","Reopened","Escalated"},"Citizen Verified":{"Closed","Reopened"},"Closed":{"Reopened"},"Reopened":{"Assigned","Under Inspection","In Progress","Rejected","Escalated"},"Escalated":{"Assigned","Under Inspection","In Progress","Resolved","Rejected"},"Rejected":set()}
ROUTES = {"Road damage / Potholes":"Roads & Infrastructure", "Broken streetlights":"Electrical Services", "Garbage accumulation":"Sanitation", "Drainage and sewage":"Water & Drainage", "Water supply":"Water & Drainage", "Public infrastructure":"Roads & Infrastructure"}
DEFAULT_SLA_HOURS = {"Critical": 1, "High": 24, "Medium": 72, "Low": 168}
logger = logging.getLogger("civicresolve")

def notify_user(db, user_id, complaint, kind, title, body=""):
    db.add(Notification(user_id=user_id, complaint_id=complaint.id if complaint else None, kind=kind, title=title, body=body))

def valid_image_content(content, mime_type):
    signatures={"image/png":content.startswith(b"\x89PNG\r\n\x1a\n"),"image/jpeg":content.startswith(b"\xff\xd8\xff"),"image/webp":len(content)>=12 and content[:4]==b"RIFF" and content[8:12]==b"WEBP"}
    return signatures.get(mime_type,False)

def valid_audio_content(content, mime_type):
    signatures={"audio/webm":content.startswith(b"\x1aE\xdf\xa3"),"audio/ogg":content.startswith(b"OggS"),"audio/wav":content.startswith(b"RIFF") and content[8:12]==b"WAVE","audio/mpeg":content.startswith(b"ID3") or content[:1]==b"\xff","audio/mp4":len(content)>=12 and content[4:8]==b"ftyp"}
    return signatures.get(mime_type,False)

def notification_for_citizen(db, complaint, kind, title, body=""):
    notify_user(db, complaint.citizen_id, complaint, kind, title, body)

def sla_hours(db, priority):
    row = db.query(SLARule).filter_by(priority=priority).first()
    return (float(row.hours) if row.active else None) if row else float(DEFAULT_SLA_HOURS.get(priority, 72))

def initialize_sla_rules(db):
    for priority, hours in DEFAULT_SLA_HOURS.items():
        if not db.query(SLARule).filter_by(priority=priority).first():
            db.add(SLARule(priority=priority, hours=hours, active=True))
    db.commit()

def bootstrap_initial_admin():
    """Create the first production admin only when explicitly configured."""
    email = os.getenv("CIVIC_BOOTSTRAP_ADMIN_EMAIL", "").strip().lower()
    password = os.getenv("CIVIC_BOOTSTRAP_ADMIN_PASSWORD", "")
    if not email and not password:
        return
    if not email or len(password) < 12:
        raise RuntimeError("Initial admin setup requires CIVIC_BOOTSTRAP_ADMIN_EMAIL and a password of at least 12 characters")
    db = SessionLocal()
    try:
        if db.query(User).filter_by(role="admin").count():
            return
        existing = db.query(User).filter(func.lower(User.email) == email).first()
        if existing:
            raise RuntimeError("Initial admin email already belongs to a non-admin account")
        db.add(User(
            name=os.getenv("CIVIC_BOOTSTRAP_ADMIN_NAME", "Platform Administrator").strip() or "Platform Administrator",
            email=email,
            password_hash=hash_password(password),
            role="admin",
        ))
        db.commit()
    finally:
        db.close()

async def escalation_scheduler():
    interval = max(10, int(os.getenv("ESCALATION_SCAN_SECONDS", "60")))
    while True:
        try:
            scan_overdue_complaints()
        except Exception:
            logger.exception("SLA scan failed")
        await asyncio.sleep(interval)

def pending_ai_job_ids(limit=20):
    """Return queued and stale AI jobs for the development recovery worker."""
    from .ai.orchestrator import llm_client
    external_ai = llm_client.available and env_bool("CIVIC_EXTERNAL_PROCESSING_ENABLED", False)
    stale_after = timedelta(seconds=90 if external_ai else 20)
    cutoff = datetime.now(timezone.utc) - stale_after
    db = SessionLocal()
    try:
        rows = (db.query(AIProcessingResult.complaint_id)
            .filter(or_(
                AIProcessingResult.processing_status.in_(["queued", "failed"]),
                and_(AIProcessingResult.processing_status == "processing",
                     or_(AIProcessingResult.started_at.is_(None), AIProcessingResult.started_at < cutoff))))
            .order_by(AIProcessingResult.created_at.asc()).limit(limit).all())
        return [row[0] for row in rows]
    finally:
        db.close()

async def ai_recovery_scheduler():
    """Recover interrupted intake jobs locally; production should use a durable worker."""
    from .ai.orchestrator import process_complaint
    while True:
        try:
            for complaint_id in await asyncio.to_thread(pending_ai_job_ids):
                await asyncio.to_thread(process_complaint, complaint_id)
        except Exception:
            logger.exception("AI intake recovery scan failed")
        await asyncio.sleep(15)

class RegisterIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
class LoginIn(BaseModel): email: EmailStr; password: str
class StatusIn(BaseModel): status: str=Field(min_length=3,max_length=32); reason: Optional[str] = Field(default=None,max_length=1000)
class AssignIn(BaseModel): department_id: int; staff_id: Optional[int] = None
class FeedbackIn(BaseModel): rating: int = Field(ge=1, le=5); comments: str = Field(default="", max_length=2000)
class ResolutionDecisionIn(BaseModel): decision: str; reason: Optional[str] = Field(default=None, min_length=5, max_length=1000)


def log(db, user_id, action, etype, eid, details=""):
    db.add(AuditLog(user_id=user_id, action=action, entity_type=etype, entity_id=str(eid), details=details))
def get_current(credentials: HTTPAuthorizationCredentials = Depends(bearer), db: Session = Depends(get_db)):
    if not credentials: raise HTTPException(401, "Authentication required")
    try: payload = decode_token(credentials.credentials); user = db.get(User, int(payload["sub"]))
    except Exception: raise HTTPException(401, "Invalid or expired token")
    if not user or not user.active: raise HTTPException(401, "Account unavailable")
    return user
def allow(*roles):
    def dependency(user: User = Depends(get_current)):
        if user.role not in roles: raise HTTPException(403, "Insufficient permissions")
        return user
    return dependency
def serialize(c: Complaint):
    voice=c.voice_input
    route=c.routing_decision
    voice_review=bool(voice and (voice.transcription_status=="manual_review" or voice.translation_status=="manual_review")) or bool(c.voice_transcript and c.voice_language not in {None,"en"} and not c.translated_text)
    return {"id":c.id,"public_id":c.public_id,"title":c.title,"description":c.description,"category":c.category,"priority":c.priority,"status":c.status,"address":c.address,"latitude":c.latitude,"longitude":c.longitude,"citizen_id":c.citizen_id,"citizen_name":c.citizen.name if c.citizen else "","department_id":c.department_id,"department":c.department.name if c.department else "Unassigned","assigned_staff_id":c.assigned_staff_id,"assigned_staff":c.assigned_staff.user.name if c.assigned_staff and c.assigned_staff.user else None,"due_at":c.due_at.isoformat() if c.due_at else None,"created_at":c.created_at.isoformat(),"updated_at":c.updated_at.isoformat(),"images":[{"id":i.id,"url":"/api/uploads/"+i.file_path.split("/")[-1],"type":i.image_type,"uploaded_at":i.uploaded_at.isoformat(),"uploaded_by":i.uploader.name if i.uploader else None} for i in c.images],"voice":{"audio_available":bool(voice),"language":c.voice_language,"transcript":c.voice_transcript,"translated_text":c.translated_text,"transcription_status":voice.transcription_status if voice else ("provided" if c.voice_transcript else "unavailable"),"translation_status":voice.translation_status if voice else ("provided" if c.translated_text else ("manual_review" if c.voice_language not in {None,"en"} and c.voice_transcript else "unavailable")),"manual_review_required":voice_review},"routing":{"status":route.status if route else "manual_review","reason_code":route.reason_code if route else "routing_not_evaluated","dataset_version":route.dataset.version if route and route.dataset else None,"suggested_department":route.department.name if route and route.department else None,"matched_boundaries":json.loads(route.matched_boundaries or "[]") if route else []},"history":[{"from_status":h.from_status,"to_status":h.to_status,"reason":h.reason,"user_id":h.user_id,"user_name":h.user.name if h.user else "","created_at":h.created_at.isoformat()} for h in c.status_history],"feedback":{"rating":c.feedback.rating,"comments":c.feedback.comments} if c.feedback else None,"ai":{"processing_status":c.ai_result.processing_status,"mode":c.ai_result.mode,"model":c.ai_result.model,"error_code":c.ai_result.error_code,"completed_at":c.ai_result.completed_at.isoformat() if c.ai_result.completed_at else None,"result":json.loads(c.ai_result.result_json or "{}")} if c.ai_result else {"processing_status":"not_started","mode":"fallback","result":None}}
def can_view(user, c):
    return user.role == "admin" or (user.role == "citizen" and c.citizen_id == user.id) or (user.role == "authority" and (c.department_id == user.department_id or (c.department_id is None and c.routing_decision is not None and c.routing_decision.status=="manual_review"))) or (user.role == "field_staff" and c.assigned_staff is not None and c.assigned_staff.user_id == user.id)
def set_status(db, c, status, user, reason=None):
    if status not in STATUSES: raise HTTPException(422, "Unknown status")
    if status==c.status:raise HTTPException(409,"Complaint already has this status")
    if status!=c.status and status not in ALLOWED_TRANSITIONS.get(c.status,set()):raise HTTPException(409,f"Status cannot move from {c.status} to {status}")
    if status == "Rejected" and not (reason and reason.strip()): raise HTTPException(422, "A rejection reason is required")
    old=c.status; c.status=status
    db.add(ComplaintStatusHistory(complaint_id=c.id, from_status=old, to_status=status, user_id=user.id, reason=reason))
    log(db,user.id,"status_changed","complaint",c.public_id,f"{old} → {status}" + (f": {reason}" if reason else ""))
    notifications={"Assigned":("department_assigned","Department assigned",f"Your report {c.public_id} has been routed to {c.department.name if c.department else 'a department'}."),"Under Inspection":("work_started","Inspection started",f"Your report {c.public_id} is under inspection."),"In Progress":("work_started","Work started",f"Work has started on {c.public_id}."),"Resolved":("resolved","Complaint resolved",f"The department marked {c.public_id} resolved. Please review the result."),"Closed":("closed","Complaint closed",f"Your report {c.public_id} is closed."),"Reopened":("reopened","Complaint reopened",f"Your report {c.public_id} was reopened for further work."),"Escalated":("escalated","Complaint escalated",f"Your report {c.public_id} was escalated for senior review.")}
    if status in notifications:
        kind,title,body=notifications[status]
        notification_for_citizen(db,c,kind,title,body)
    if status in {"Reopened","Escalated"} and c.department_id:
        for authority in db.query(User).filter_by(role="authority",department_id=c.department_id,active=True).all():
            if authority.id!=user.id:notify_user(db,authority.id,c,status.casefold(),f"{c.public_id} {status.lower()}",reason or "Review this complaint.")
    if status=="Escalated":
        senior=db.query(User).filter_by(role="authority",department_id=c.department_id,is_senior=True,active=True).first() if c.department_id else None
        db.add(EscalationHistory(complaint_id=c.id,priority=c.priority,reason=reason or "Manually escalated for senior review.",senior_user_id=senior.id if senior else None))

def seed():
    if not demo_mode_enabled():
        raise RuntimeError("Refusing to provision demo accounts while CIVIC_DEMO_MODE is disabled")
    db=SessionLocal()
    try:
        if db.query(Department).count(): return
        depdata=[("Roads & Infrastructure","RDI","Roads, potholes and public assets"),("Electrical Services","ELEC","Street lighting and electrical faults"),("Sanitation","SAN","Waste collection and public cleanliness"),("Water & Drainage","WAT","Water supply, drainage and sewage")]
        depts={}
        for name,code,desc in depdata:
            d=Department(name=name,code=code,description=desc); db.add(d); db.flush(); depts[name]=d
        users=[]
        def add_user(name,email,password,role,dept=None):
            u=User(name=name,email=email,password_hash=hash_password(password),role=role,department_id=dept.id if dept else None); db.add(u); db.flush(); users.append(u); return u
        citizen=add_user("Aarav Mehta","citizen@civicresolve.in","Citizen@123","citizen")
        admin=add_user("Platform Admin","admin@civicresolve.in","Admin@123","admin")
        for i,(name,email,deptname) in enumerate([("Priya Nair","roads@civicresolve.in","Roads & Infrastructure"),("Kabir Shah","electrical@civicresolve.in","Electrical Services"),("Meera Joshi","sanitation@civicresolve.in","Sanitation"),("Arjun Rao","water@civicresolve.in","Water & Drainage")]):
            auth=add_user(name,email,"Authority@123","authority",depts[deptname])
            auth.is_senior=True
            staff=add_user(["Rohan Das","Neha Kulkarni","Vikram Singh","Sara Khan"][i],f"field{i+1}@civicresolve.in","Field@123","field_staff",depts[deptname])
            db.add(FieldStaff(user_id=staff.id,department_id=depts[deptname].id,zone="Zone "+str(i+1)))
        seeds=[("Pothole on 12th Main Road","A deep pothole has formed near the bus stop and is causing vehicles to swerve.",CATEGORIES[0],"High","Under Inspection","Indiranagar, Bengaluru",12.9784,77.6408,"Roads & Infrastructure",18),
          ("Streetlights out near park","Three lights along the walking path have been out for a week.",CATEGORIES[1],"Medium","In Progress","Jubilee Hills, Hyderabad",17.4312,78.4078,"Electrical Services",34),
          ("Overflowing community bins","Waste has not been collected for several days and is spilling onto the footpath.",CATEGORIES[2],"High","Submitted","Koregaon Park, Pune",18.5362,73.8939,"Sanitation",9),
          ("Blocked storm drain","Water is pooling outside the primary school after light rain.",CATEGORIES[3],"Critical","Resolved","Alwarpet, Chennai",13.0335,80.2551,"Water & Drainage",57),
          ("Low water pressure in lane","Homes on the east side have had very low water pressure for two days.",CATEGORIES[4],"Medium","Assigned","Civil Lines, Jaipur",26.9124,75.7873,"Water & Drainage",21)]
        for idx,(title,desc,cat,priority,status,address,lat,lng,deptname,hrs) in enumerate(seeds):
            d=depts[deptname]; created=datetime.now(timezone.utc)-timedelta(hours=hrs)
            c=Complaint(public_id=f"CR-2026-{1001+idx}",title=title,description=desc,category=cat,priority=priority,status=status,address=address,latitude=lat,longitude=lng,citizen_id=citizen.id,department_id=d.id,created_at=created,due_at=created+timedelta(hours=48)); db.add(c); db.flush()
            db.add(ComplaintStatusHistory(complaint_id=c.id,from_status=None,to_status="Submitted",user_id=citizen.id,created_at=created))
            notification_for_citizen(db,c,"received","Complaint received",f"Your report {c.public_id} has been received for review.")
            if status!="Submitted": db.add(ComplaintStatusHistory(complaint_id=c.id,from_status="Submitted",to_status=status,user_id=admin.id,created_at=created+timedelta(hours=1)))
            field_staff=db.query(FieldStaff).filter_by(department_id=d.id).first();db.add(Assignment(complaint_id=c.id,department_id=d.id,staff_id=field_staff.id if field_staff else None,assigned_by=admin.id,assigned_at=created+timedelta(minutes=40)));c.assigned_staff_id=field_staff.id if field_staff else None
        db.commit()
    finally: db.close()

def bootstrap_ai_registry(demo_mode: bool | None = None):
    demo_mode = demo_mode_enabled() if demo_mode is None else demo_mode
    from .ai.knowledge_base import initialize_knowledge
    db=SessionLocal()
    try:
        system=db.query(User).filter_by(email="ai-engine@system.local").first()
        if not system:
            system=User(name="CivicResolve AI Engine",email="ai-engine@system.local",password_hash=hash_password(secrets.token_urlsafe(48)),role="system",active=True)
            db.add(system)
        db.flush()
        if demo_mode and db.query(RoutingRule).count()==0:
            for category,department_name in ROUTES.items():
                department=db.query(Department).filter_by(name=department_name).first()
                if department:db.add(RoutingRule(category=category,subcategory="*",jurisdiction="Demo service area",department_id=department.id,active=True))
        db.commit()
        if demo_mode:
            initialize_knowledge(db)
        demo_ids=[c.id for c in db.query(Complaint).filter(Complaint.public_id.in_([f"CR-2026-{number}" for number in range(1001,1006)])).all()] if demo_mode else []
        for complaint_id in demo_ids:
            if not db.query(AIProcessingResult).filter_by(complaint_id=complaint_id).first():
                db.add(AIProcessingResult(complaint_id=complaint_id,processing_status="queued"))
        db.commit()
        from .ai.llm_client import llm_client
        fallback_demo_ids=demo_ids if not (llm_client.available and env_bool("CIVIC_EXTERNAL_PROCESSING_ENABLED",False)) else []
    finally:db.close()
    # Populate the seed dashboard without burning provider quota. User-created reports
    # still take the normal background pipeline path.
    if fallback_demo_ids:
        from .ai.orchestrator import process_complaint
        for complaint_id in fallback_demo_ids:process_complaint(complaint_id)

def ensure_demo_dataset():
    """Idempotently provision a clearly fictional dataset for capstone demonstrations."""
    if not demo_mode_enabled():
        raise RuntimeError("Refusing to provision fictional records while CIVIC_DEMO_MODE is disabled")
    db=SessionLocal()
    try:
        initialize_sla_rules(db)
        names=[("Public Infrastructure","PUB","Public spaces, parks and civic assets")]
        for name,code,description in names:
            if not db.query(Department).filter_by(name=name).first():
                db.add(Department(name=name,code=code,description=description));db.flush()
        departments=db.query(Department).order_by(Department.id).all()
        citizens=db.query(User).filter_by(role="citizen").order_by(User.id).all()
        index=1
        while len(citizens)<30:
            user=User(name=f"Demo Citizen {index:02d}",email=f"citizen.demo{index:02d}@civicresolve.in",password_hash=hash_password("Citizen@123"),role="citizen")
            db.add(user);db.flush();citizens.append(user);index+=1
        authorities=db.query(User).filter_by(role="authority").order_by(User.id).all()
        index=1
        while len(authorities)<10:
            department=departments[(len(authorities))%len(departments)]
            user=User(name=f"Demo Authority {index:02d}",email=f"authority.demo{index:02d}@civicresolve.in",password_hash=hash_password("Authority@123"),role="authority",department_id=department.id,is_senior=True)
            db.add(user);db.flush();authorities.append(user)
            staff_user=User(name=f"Demo Field Officer {index:02d}",email=f"field.demo{index:02d}@civicresolve.in",password_hash=hash_password("Field@123"),role="field_staff",department_id=department.id)
            db.add(staff_user);db.flush();db.add(FieldStaff(user_id=staff_user.id,department_id=department.id,zone=f"Demo Zone {index:02d}"));index+=1
        for authority in authorities:
            if not authority.is_senior: authority.is_senior=True
        db.flush()
        existing=db.query(Complaint).count()
        status_values=["Submitted","AI Processing","Assigned","Under Inspection","In Progress","Resolved","Closed","Reopened","Escalated"]
        address_values=["Indiranagar, Bengaluru","Jubilee Hills, Hyderabad","Koregaon Park, Pune","Alwarpet, Chennai","Civil Lines, Jaipur"]
        descriptions=["A pothole has widened near the bus stop and vehicles are swerving around it.","Streetlights along the walking path have not worked for several nights.","Community bins are overflowing onto the footpath after missed collections.","A blocked storm drain is causing water to pool near homes.","Several homes have low water pressure since the weekend.","A damaged public footpath creates an accessibility problem for residents."]
        while existing<40:
            number=existing+1
            category=CATEGORIES[(number-1)%len(CATEGORIES)]
            department_name=ROUTES[category]
            department=db.query(Department).filter_by(name=department_name).first() or departments[(number-1)%len(departments)]
            priority=["Critical","High","Medium","Low"][(number-1)%4]
            status=status_values[(number-1)%len(status_values)]
            created=datetime.now(timezone.utc)-timedelta(days=(number*7)%110,hours=(number*3)%24)
            address=address_values[(number-1)%len(address_values)]
            sample_sla=sla_hours(db,priority)
            complaint=Complaint(public_id=f"CR-DEMO-{number:04d}",title=f"Demo report: {category.lower()} #{number:02d}",description=descriptions[(number-1)%len(descriptions)],category=category,priority=priority,status=status,address=address,citizen_id=citizens[(number-1)%len(citizens)].id,department_id=department.id,created_at=created,due_at=created+timedelta(hours=sample_sla) if sample_sla else None)
            db.add(complaint);db.flush()
            db.add(ComplaintStatusHistory(complaint_id=complaint.id,from_status=None,to_status="Submitted",user_id=complaint.citizen_id,created_at=created))
            if status!="Submitted":db.add(ComplaintStatusHistory(complaint_id=complaint.id,from_status="Submitted",to_status=status,user_id=authorities[(number-1)%len(authorities)].id,created_at=created+timedelta(hours=2)))
            field_staff=db.query(FieldStaff).filter_by(department_id=department.id).first();db.add(Assignment(complaint_id=complaint.id,department_id=department.id,staff_id=field_staff.id if field_staff else None,assigned_by=authorities[(number-1)%len(authorities)].id,assigned_at=created+timedelta(hours=1)));complaint.assigned_staff_id=field_staff.id if field_staff else None
            if status=="Escalated":
                senior=db.query(User).filter_by(role="authority",department_id=department.id,is_senior=True).first()
                db.add(EscalationHistory(complaint_id=complaint.id,priority=priority,reason="Demo record exceeded its sample SLA.",senior_user_id=senior.id if senior else None,created_at=created+timedelta(hours=2)))
            existing+=1
        demo_photos=[("CR-DEMO-0006","demo-repaired-pothole.png","repaired_pothole.png"),("CR-DEMO-0015","demo-cleared-garbage.png","cleared_garbage_site.png")]
        for public_id,file_name,asset_name in demo_photos:
            demo_complaint=db.query(Complaint).filter_by(public_id=public_id).first()
            demo_photo_source=Path(__file__).resolve().parents[1]/"demo_assets"/asset_name
            demo_photo_target=UPLOAD_DIR/file_name
            if demo_complaint and demo_photo_source.is_file() and not db.query(ComplaintImage).filter_by(file_path=file_name).first():
                if not demo_photo_target.exists():shutil.copyfile(demo_photo_source,demo_photo_target)
                db.add(ComplaintImage(complaint_id=demo_complaint.id,file_path=file_name,image_type="completion"))
        db.commit()
    finally:db.close()

def scan_overdue_complaints(now=None):
    now=now or datetime.now(timezone.utc)
    db=SessionLocal()
    try:
        system=db.query(User).filter_by(email="ai-engine@system.local").first()
        if not system:return 0
        overdue=db.query(Complaint).filter(Complaint.due_at<now,~Complaint.status.in_(["Resolved","Citizen Verified","Closed","Rejected","Escalated"])).all()
        escalated=0
        for complaint in overdue:
            last_escalation=db.query(EscalationHistory).filter_by(complaint_id=complaint.id).order_by(EscalationHistory.created_at.desc()).first()
            last_reopen=db.query(ComplaintStatusHistory).filter_by(complaint_id=complaint.id,to_status="Reopened").order_by(ComplaintStatusHistory.created_at.desc()).first()
            if last_escalation and (not last_reopen or last_escalation.created_at>=last_reopen.created_at):continue
            senior=db.query(User).filter_by(role="authority",department_id=complaint.department_id,is_senior=True,active=True).first()
            if not senior:
                senior=db.query(User).filter_by(role="authority",department_id=complaint.department_id,active=True).first()
            old=complaint.status
            complaint.status="Escalated"
            db.add(ComplaintStatusHistory(complaint_id=complaint.id,from_status=old,to_status="Escalated",user_id=system.id,reason="Sample service-level target exceeded; escalated for senior review.",created_at=now))
            db.add(EscalationHistory(complaint_id=complaint.id,priority=complaint.priority,reason="Overdue against configured sample SLA.",senior_user_id=senior.id if senior else None,created_at=now))
            notification_for_citizen(db,complaint,"escalated","Complaint escalated",f"{complaint.public_id} exceeded its sample service target and was escalated.")
            if senior:notify_user(db,senior.id,complaint,"escalated","Senior review requested",f"{complaint.public_id} is overdue and requires attention.")
            log(db,system.id,"complaint_escalated","complaint",complaint.public_id,"Configured sample SLA exceeded")
            escalated+=1
        db.commit()
        return escalated
    finally:db.close()

@app.get("/api/uploads/{filename}")
def read_upload(filename: str, db: Session=Depends(get_db), user: User=Depends(get_current)):
    if Path(filename).name != filename: raise HTTPException(404,"Evidence not found")
    image=db.query(ComplaintImage).options(joinedload(ComplaintImage.complaint).joinedload(Complaint.citizen),joinedload(ComplaintImage.complaint).joinedload(Complaint.department)).filter(ComplaintImage.file_path==filename).first()
    if not image or not can_view(user,image.complaint) or not storage.exists(filename): raise HTTPException(404,"Evidence not found")
    media_type={".jpg":"image/jpeg",".jpeg":"image/jpeg",".png":"image/png",".webp":"image/webp"}.get(Path(filename).suffix.lower(),"application/octet-stream")
    return Response(storage.get(filename),media_type=media_type,headers={"Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff"})

@app.get("/api/complaints/{public_id}/voice")
def read_voice(public_id:str,db:Session=Depends(get_db),user:User=Depends(get_current)):
    complaint=db.query(Complaint).filter_by(public_id=public_id).first()
    if not complaint or not can_view(user,complaint) or not complaint.voice_input: raise HTTPException(404,"Voice evidence not found")
    key=Path(complaint.voice_input.audio_key).name
    if key!=complaint.voice_input.audio_key or not storage.exists(key): raise HTTPException(404,"Voice evidence not found")
    media={".webm":"audio/webm",".ogg":"audio/ogg",".wav":"audio/wav",".mp3":"audio/mpeg",".m4a":"audio/mp4"}.get(Path(key).suffix.lower(),"application/octet-stream")
    return Response(storage.get(key),media_type=media,headers={"Cache-Control":"private, no-store","X-Content-Type-Options":"nosniff"})

@app.get("/api/health")
def health(): return {"status":"ok","service":"CivicResolve AI"}
@app.get("/api/meta")
def meta(db: Session=Depends(get_db)):
    return {"categories":CATEGORIES,"statuses":STATUSES,"voice_languages":SUPPORTED_LANGUAGES,"departments":[{"id":d.id,"name":d.name,"code":d.code} for d in db.query(Department).order_by(Department.name)]}

class JurisdictionImportIn(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    version: str = Field(min_length=1, max_length=80)
    source: str = Field(min_length=5, max_length=500)

class ActivateJurisdictionIn(BaseModel):
    source_verified: bool

@app.post("/api/admin/jurisdictions/import")
def import_jurisdictions(name:str=Form(...,min_length=2,max_length=160),version:str=Form(...,min_length=1,max_length=80),source:str=Form(...,min_length=5,max_length=500),file:UploadFile=File(...),db:Session=Depends(get_db),user:User=Depends(allow("admin"))):
    if file.content_type not in {"application/geo+json","application/json"}:
        raise HTTPException(415,"Upload an application/geo+json or application/json GeoJSON file")
    raw=file.file.read(10*1024*1024+1)
    if len(raw)>10*1024*1024: raise HTTPException(413,"GeoJSON upload must be smaller than 10 MB")
    try:
        collection=parse_geojson(raw)
        codes={d.code.upper() for d in db.query(Department).all()}
        features=validate_feature_collection(collection,codes)
    except GeoJSONError as exc: raise HTTPException(422,str(exc))
    departments={d.code.upper():d for d in db.query(Department).all()}
    dataset=JurisdictionDataset(name=name,version=version,source=source,active=False,imported_by=user.id)
    db.add(dataset);db.flush()
    for feature in features:
        db.add(JurisdictionBoundary(dataset_id=dataset.id,name=feature["name"],department_id=departments[feature["department_code"]].id,geometry_json=json.dumps(feature["geometry"],separators=(",",":"))))
    log(db,user.id,"jurisdiction_dataset_imported","jurisdiction_dataset",dataset.id,f"name={name}; version={version}; features={len(features)}; source={source}")
    db.commit()
    return {"id":dataset.id,"name":dataset.name,"version":dataset.version,"feature_count":len(features),"active":dataset.active}

@app.post("/api/admin/jurisdictions/{dataset_id}/activate")
def activate_jurisdictions(dataset_id:int,data:ActivateJurisdictionIn,db:Session=Depends(get_db),user:User=Depends(allow("admin"))):
    dataset=db.get(JurisdictionDataset,dataset_id)
    if not dataset: raise HTTPException(404,"Jurisdiction dataset not found")
    if not data.source_verified: raise HTTPException(422,"Confirm the dataset source has been independently verified before activation")
    for previous in db.query(JurisdictionDataset).filter_by(active=True).all(): previous.active=False
    dataset.active=True;dataset.verified_by=user.id;dataset.verified_at=datetime.now(timezone.utc)
    log(db,user.id,"jurisdiction_dataset_activated","jurisdiction_dataset",dataset.id,f"source verification affirmed by administrator; version={dataset.version}; source={dataset.source}")
    db.commit()
    return {"id":dataset.id,"name":dataset.name,"version":dataset.version,"active":True,"verified_by":user.id,"verified_at":dataset.verified_at.isoformat()}
@app.post("/api/auth/register")
def register(data:RegisterIn,db:Session=Depends(get_db)):
    if db.query(User).filter(func.lower(User.email)==data.email.lower()).first(): raise HTTPException(409,"An account with this email already exists")
    user=User(name=data.name,email=data.email.lower(),password_hash=hash_password(data.password),role="citizen"); db.add(user); db.commit(); db.refresh(user)
    log(db,user.id,"registered","user",user.id); db.commit()
    return {"access_token":create_token(user.id,user.role),"token_type":"bearer","user":{"id":user.id,"name":user.name,"email":user.email,"role":user.role,"department_id":None}}
@app.post("/api/auth/login")
def login(data:LoginIn,db:Session=Depends(get_db)):
    user=db.query(User).filter(func.lower(User.email)==data.email.lower()).first()
    if not user or not user.active or not verify_password(data.password,user.password_hash): raise HTTPException(401,"Email or password is incorrect")
    return {"access_token":create_token(user.id,user.role),"token_type":"bearer","user":{"id":user.id,"name":user.name,"email":user.email,"role":user.role,"department_id":user.department_id,"department":user.department.name if user.department else None}}
@app.get("/api/auth/me")
def me(user:User=Depends(get_current)):
    return {"id":user.id,"name":user.name,"email":user.email,"role":user.role,"department_id":user.department_id,"department":user.department.name if user.department else None}

@app.get("/api/complaints")
def complaints(status:Optional[str]=None,category:Optional[str]=None,priority:Optional[str]=None,q:Optional[str]=None,db:Session=Depends(get_db),user:User=Depends(get_current)):
    query=db.query(Complaint).options(joinedload(Complaint.citizen),joinedload(Complaint.department),joinedload(Complaint.images),joinedload(Complaint.status_history).joinedload(ComplaintStatusHistory.user),joinedload(Complaint.feedback))
    if user.role=="citizen": query=query.filter(Complaint.citizen_id==user.id)
    elif user.role=="authority": query=query.filter((Complaint.department_id==user.department_id)|((Complaint.department_id.is_(None)) & (Complaint.routing_decision.has(status="manual_review"))))
    elif user.role=="field_staff":
        staff_record=db.query(FieldStaff).filter_by(user_id=user.id).first()
        query=query.filter(Complaint.assigned_staff_id==staff_record.id if staff_record else Complaint.id==-1)
    elif user.role!="admin":raise HTTPException(403,"Insufficient permissions")
    if status: query=query.filter(Complaint.status==status)
    if category: query=query.filter(Complaint.category==category)
    if priority: query=query.filter(Complaint.priority==priority)
    if q: query=query.filter((Complaint.title.ilike(f"%{q}%"))|(Complaint.public_id.ilike(f"%{q}%"))|(Complaint.address.ilike(f"%{q}%")))
    return [serialize(c) for c in query.order_by(desc(Complaint.created_at)).all()]
@app.get("/api/complaints/{public_id}")
def complaint_detail(public_id:str,db:Session=Depends(get_db),user:User=Depends(get_current)):
    c=db.query(Complaint).options(joinedload(Complaint.citizen),joinedload(Complaint.department),joinedload(Complaint.images),joinedload(Complaint.status_history).joinedload(ComplaintStatusHistory.user),joinedload(Complaint.feedback)).filter(Complaint.public_id==public_id).first()
    if not c: raise HTTPException(404,"Complaint not found")
    if not can_view(user,c): raise HTTPException(403,"Not allowed to view this complaint")
    return serialize(c)
@app.post("/api/complaints")
def create_complaint(title:str=Form(...,min_length=5,max_length=160),description:str=Form(...,min_length=15,max_length=5000),category:str=Form(...),address:str=Form(...,min_length=4,max_length=300),latitude:Optional[float]=Form(None),longitude:Optional[float]=Form(None),image:Optional[UploadFile]=File(None),voice_transcript:Optional[str]=Form(None,max_length=5000),voice_language:Optional[str]=Form(None,max_length=8),translated_text:Optional[str]=Form(None,max_length=5000),audio:Optional[UploadFile]=File(None),background_tasks:BackgroundTasks=None,db:Session=Depends(get_db),user:User=Depends(allow("citizen"))):
    if category not in CATEGORIES: raise HTTPException(422,"Choose a valid category")
    if (latitude is None)!=(longitude is None) or (latitude is not None and not -90<=latitude<=90) or (longitude is not None and not -180<=longitude<=180):raise HTTPException(422,"Provide both valid latitude and longitude values, or leave both blank")
    language=voice_language or "en"
    if language not in SUPPORTED_LANGUAGES: raise HTTPException(422,"Choose English or Hindi, or enter the report manually")
    if translated_text and not voice_transcript: raise HTTPException(422,"A translation requires original transcript text")
    initial_sla=sla_hours(db,"Medium") if demo_mode_enabled() else None
    c=Complaint(public_id="CR-"+datetime.now().strftime("%Y")+"-"+uuid.uuid4().hex[:6].upper(),title=title,description=description,category=category,address=address,latitude=latitude,longitude=longitude,citizen_id=user.id,department_id=None,status="Submitted",voice_transcript=voice_transcript,voice_language=language if (voice_transcript or audio) else None,translated_text=translated_text,due_at=datetime.now(timezone.utc)+timedelta(hours=initial_sla) if initial_sla else None)
    db.add(c); db.flush()
    db.add(ComplaintStatusHistory(complaint_id=c.id,from_status=None,to_status="Submitted",user_id=user.id))
    notification_for_citizen(db,c,"received","Complaint received",f"Your report {c.public_id} has been received and is being reviewed.")
    system=db.query(User).filter_by(email="ai-engine@system.local").first()
    if system:set_status(db,c,"AI Processing",system,"Centralized AI review queued")
    db.add(AIProcessingResult(complaint_id=c.id,processing_status="queued",model=os.getenv("GEMINI_MODEL","gemini-4-hydrogen")))
    if image:
        if image.content_type not in ["image/jpeg","image/png","image/webp"]: raise HTTPException(415,"Upload a JPG, PNG or WebP image")
        content=image.file.read(8*1024*1024+1)
        if len(content)>8*1024*1024: raise HTTPException(413,"Image must be smaller than 8 MB")
        if not valid_image_content(content,image.content_type):raise HTTPException(415,"Image content does not match its declared type")
        extension={"image/jpeg":".jpg","image/png":".png","image/webp":".webp"}[image.content_type]
        filename=f"{uuid.uuid4().hex}{extension}"
        storage.put(filename,content,image.content_type)
        db.add(ComplaintImage(complaint_id=c.id,file_path=filename,image_type="evidence",uploaded_by=user.id))
    if audio:
        allowed_audio={"audio/webm":".webm","audio/ogg":".ogg","audio/wav":".wav","audio/mpeg":".mp3","audio/mp4":".m4a"}
        if audio.content_type not in allowed_audio: raise HTTPException(415,"Upload WebM, OGG, WAV, MP3 or M4A audio")
        audio_bytes=audio.file.read(15*1024*1024+1)
        if len(audio_bytes)>15*1024*1024: raise HTTPException(413,"Audio must be smaller than 15 MB")
        if not valid_audio_content(audio_bytes,audio.content_type): raise HTTPException(415,"Audio content does not match its declared type")
        key=f"{uuid.uuid4().hex}{allowed_audio[audio.content_type]}"
        storage.put(key,audio_bytes,audio.content_type)
        transcript=voice_transcript
        transcribe_status="provided" if transcript else "manual_review"
        transcribe_error=None
        if not transcript:
            transcript,transcribe_status,transcribe_error=transcribe(audio_bytes,language)
        translated=translated_text
        translation_status="provided" if translated else "manual_review"
        translation_error=None
        if not translated and transcript and language!="en":
            translated,translation_status,translation_error=translate(transcript,language)
        c.voice_transcript=transcript
        c.translated_text=translated
        db.add(ComplaintVoiceInput(complaint_id=c.id,audio_key=key,source_language=language,transcript=transcript,translated_text=translated,transcription_status=transcribe_status,translation_status=translation_status,transcription_error_code=transcribe_error,translation_error_code=translation_error,uploaded_by=user.id))
        log(db,user.id,"voice_evidence_received","complaint",c.public_id,"Audio stored privately; transcription/translation may need manual review")
    routing=suggest_department(db,latitude,longitude)
    decision=RoutingDecision(complaint_id=c.id,dataset_id=routing["dataset"].id if routing["dataset"] else None,department_id=routing["department_id"],status=routing["status"],matched_boundaries=json.dumps(routing["matches"]),reason_code=routing["reason_code"])
    db.add(decision)
    log(db,None,"jurisdiction_suggestion_created","routing_decision",c.public_id,f"status={routing['status']}; reason={routing['reason_code']}")
    log(db,user.id,"complaint_submitted","complaint",c.public_id,category); db.commit(); db.refresh(c)
    from .ai.orchestrator import llm_client, process_complaint
    external_ai = llm_client.available and env_bool("CIVIC_EXTERNAL_PROCESSING_ENABLED", False)
    if external_ai and background_tasks is not None:
        background_tasks.add_task(process_complaint,c.id)
    else:
        # Complete deterministic intake before responding when there is no configured
        # external provider. This prevents a local fallback job from appearing stuck.
        process_complaint(c.id)
        db.expire_all()
        c=db.query(Complaint).filter_by(id=c.id).first()
    return {"complaint":serialize(c),"message":"Complaint submitted successfully"}
@app.patch("/api/complaints/{public_id}/status")
def update_status(public_id:str,data:StatusIn,db:Session=Depends(get_db),user:User=Depends(allow("admin","authority"))):
    c=db.query(Complaint).filter_by(public_id=public_id).first()
    if not c: raise HTTPException(404,"Complaint not found")
    if user.role=="authority" and c.department_id!=user.department_id: raise HTTPException(403,"Complaint belongs to another department")
    set_status(db,c,data.status,user,data.reason); db.commit(); return {"message":"Status updated","status":c.status}
@app.post("/api/complaints/{public_id}/reopen")
def reopen(public_id:str,reason:str=Form(...,min_length=5,max_length=1000),db:Session=Depends(get_db),user:User=Depends(allow("citizen"))):
    c=db.query(Complaint).filter_by(public_id=public_id,citizen_id=user.id).first()
    if not c: raise HTTPException(404,"Complaint not found")
    if c.status not in ["Resolved","Citizen Verified","Closed"]: raise HTTPException(409,"Only resolved complaints can be reopened")
    set_status(db,c,"Reopened",user,reason); db.commit(); return {"message":"Complaint reopened"}
@app.post("/api/complaints/{public_id}/feedback")
def feedback(public_id:str,data:FeedbackIn,db:Session=Depends(get_db),user:User=Depends(allow("citizen"))):
    c=db.query(Complaint).filter_by(public_id=public_id,citizen_id=user.id).first()
    if not c: raise HTTPException(404,"Complaint not found")
    if c.status not in ["Resolved","Citizen Verified","Closed"]: raise HTTPException(409,"Feedback is available after resolution")
    if c.feedback: raise HTTPException(409,"Feedback already submitted")
    db.add(CitizenFeedback(complaint_id=c.id,citizen_id=user.id,rating=data.rating,comments=data.comments));
    if c.status=="Resolved":set_status(db,c,"Citizen Verified",user)
    if c.status=="Citizen Verified":set_status(db,c,"Closed",user)
    db.commit(); return {"message":"Thank you for your feedback"}

@app.post("/api/complaints/{public_id}/resolution-decision")
def resolution_decision(public_id:str,data:ResolutionDecisionIn,db:Session=Depends(get_db),user:User=Depends(allow("citizen"))):
    c=db.query(Complaint).filter_by(public_id=public_id,citizen_id=user.id).first()
    if not c:raise HTTPException(404,"Complaint not found")
    if c.status!="Resolved":raise HTTPException(409,"Only a resolved complaint can be reviewed")
    if data.decision=="confirm":
        set_status(db,c,"Citizen Verified",user);set_status(db,c,"Closed",user)
    elif data.decision=="reject":set_status(db,c,"Reopened",user,data.reason)
    else:raise HTTPException(422,"Decision must be confirm or reject")
    db.commit();return {"message":"Resolution decision saved","status":c.status}
@app.post("/api/complaints/{public_id}/assign")
def assign(public_id:str,data:AssignIn,db:Session=Depends(get_db),user:User=Depends(allow("admin","authority"))):
    c=db.query(Complaint).filter_by(public_id=public_id).first(); dept=db.get(Department,data.department_id)
    if not c or not dept: raise HTTPException(404,"Complaint or department not found")
    if user.role=="authority" and ((c.department_id is not None and c.department_id!=user.department_id) or data.department_id!=user.department_id): raise HTTPException(403,"Authorities can assign only manual-review work or complaints within their department")
    staff=None
    if data.staff_id:
        staff=db.query(FieldStaff).filter_by(id=data.staff_id,department_id=dept.id).first()
        if not staff: raise HTTPException(422,"Field staff must belong to selected department")
    for a in c.assignments: a.active=False
    c.department_id=dept.id; c.assigned_staff_id=staff.id if staff else None
    db.add(Assignment(complaint_id=c.id,department_id=dept.id,staff_id=staff.id if staff else None,assigned_by=user.id))
    notification_for_citizen(db,c,"department_assigned","Department assignment updated",f"Your report {c.public_id} is assigned to {dept.name}.")
    if staff:notify_user(db,staff.user_id,c,"field_assignment","New field assignment",f"You have been assigned {c.public_id}: {c.title}.")
    if c.status in ["Submitted","AI Processing","Reopened"]: set_status(db,c,"Assigned",user)
    if c.routing_decision:
        c.routing_decision.department_id=dept.id;c.routing_decision.status="reviewed";c.routing_decision.reason_code="human_assignment";c.routing_decision.reviewed_by=user.id
    log(db,user.id,"complaint_assigned","complaint",c.public_id,dept.name); db.commit(); return {"message":"Assignment updated"}
@app.get("/api/staff")
def staff(department_id:Optional[int]=None,db:Session=Depends(get_db),user:User=Depends(allow("admin","authority"))):
    dept_id=user.department_id if user.role=="authority" else department_id
    q=db.query(FieldStaff).options(joinedload(FieldStaff.user),joinedload(FieldStaff.department))
    if dept_id: q=q.filter(FieldStaff.department_id==dept_id)
    return [{"id":s.id,"user_id":s.user_id,"name":s.user.name,"email":s.user.email,"department_id":s.department_id,"department":s.department.name,"zone":s.zone} for s in q]
@app.get("/api/admin/overview")
def overview(db:Session=Depends(get_db),user:User=Depends(allow("admin"))):
    total=db.query(Complaint).count(); active=db.query(Complaint).filter(~Complaint.status.in_(["Closed","Rejected"])).count(); resolved=db.query(Complaint).filter(Complaint.status.in_(["Resolved","Citizen Verified","Closed"])).count(); overdue=db.query(Complaint).filter(Complaint.due_at<datetime.now(timezone.utc),~Complaint.status.in_(["Resolved","Citizen Verified","Closed","Rejected"])).count()
    by_status=dict(db.query(Complaint.status,func.count(Complaint.id)).group_by(Complaint.status).all()); by_category=dict(db.query(Complaint.category,func.count(Complaint.id)).group_by(Complaint.category).all())
    depts=[]
    for d in db.query(Department).all():
        count=db.query(Complaint).filter_by(department_id=d.id).count(); closed=db.query(Complaint).filter(Complaint.department_id==d.id,Complaint.status.in_(["Resolved","Citizen Verified","Closed"])).count(); depts.append({"name":d.name,"total":count,"resolved":closed,"rate":round(closed*100/count) if count else 0})
    return {"total":total,"active":active,"pending":active,"resolved":resolved,"overdue":overdue,"escalated":db.query(Complaint).filter_by(status="Escalated").count(),"resolution_rate":round(resolved*100/total) if total else 0,"by_status":by_status,"by_category":by_category,"departments":depts,"users":db.query(User).count()}

@app.get("/api/admin/analytics")
def admin_analytics(db:Session=Depends(get_db),user:User=Depends(allow("admin"))):
    now=datetime.now(timezone.utc);start=datetime(now.year,now.month,1,tzinfo=timezone.utc)
    for _ in range(11):start=(start-timedelta(days=1)).replace(day=1)
    months=[]
    for offset in range(12):
        year=start.year+(start.month-1+offset)//12;month=(start.month-1+offset)%12+1
        months.append(datetime(year,month,1,tzinfo=timezone.utc))
    monthly=[]
    for index,month_start in enumerate(months):
        month_end=months[index+1] if index<11 else now+timedelta(days=1)
        received=db.query(Complaint).filter(Complaint.created_at>=month_start,Complaint.created_at<month_end).count()
        resolved_count=db.query(ComplaintStatusHistory).filter(ComplaintStatusHistory.to_status.in_(["Resolved","Closed"]),ComplaintStatusHistory.created_at>=month_start,ComplaintStatusHistory.created_at<month_end).count()
        monthly.append({"month":month_start.strftime("%b %y"),"reports":received,"resolved":resolved_count})
    resolution_times=[];on_time=0;resolved_total=0
    for complaint in db.query(Complaint).all():
        history=db.query(ComplaintStatusHistory).filter(ComplaintStatusHistory.complaint_id==complaint.id,ComplaintStatusHistory.to_status.in_(["Resolved","Citizen Verified","Closed"])).order_by(ComplaintStatusHistory.created_at).first()
        if history:
            duration=(history.created_at-complaint.created_at).total_seconds()/3600
            resolution_times.append(duration);resolved_total+=1
            if complaint.due_at and history.created_at<=complaint.due_at:on_time+=1
    area_rows=db.query(Complaint.address,func.count(Complaint.id)).filter(Complaint.address!="").group_by(Complaint.address).having(func.count(Complaint.id)>=2).order_by(desc(func.count(Complaint.id))).limit(8).all()
    return {"monthly_trends":monthly,"average_resolution_hours":round(sum(resolution_times)/len(resolution_times),1) if resolution_times else None,"sla_compliance_rate":round(on_time*100/resolved_total) if resolved_total else None,"sla_resolved_on_time":on_time,"sla_resolved_total":resolved_total,"repeat_areas":[{"address":address,"complaints":count} for address,count in area_rows],"department_distribution":[{"name":d.name,"complaints":db.query(Complaint).filter_by(department_id=d.id).count()} for d in db.query(Department).order_by(Department.name)],"category_distribution":[{"category":name,"complaints":count} for name,count in db.query(Complaint.category,func.count(Complaint.id)).group_by(Complaint.category).order_by(desc(func.count(Complaint.id))).all()]}

@app.get("/api/admin/escalations")
def admin_escalations(db:Session=Depends(get_db),user:User=Depends(allow("admin"))):
    rows=db.query(EscalationHistory).options(joinedload(EscalationHistory.complaint).joinedload(Complaint.department),joinedload(EscalationHistory.senior_user)).order_by(EscalationHistory.created_at.desc()).limit(100).all()
    return [{"id":r.id,"public_id":r.complaint.public_id,"title":r.complaint.title,"priority":r.priority,"department":r.complaint.department.name if r.complaint.department else "Manual review","reason":r.reason,"senior_authority":r.senior_user.name if r.senior_user else "Not configured","created_at":r.created_at.isoformat()} for r in rows]
@app.get("/api/admin/users")
def users(db:Session=Depends(get_db),user:User=Depends(allow("admin"))):
    return [{"id":u.id,"name":u.name,"email":u.email,"role":u.role,"department":u.department.name if u.department else None,"active":u.active,"created_at":u.created_at.isoformat()} for u in db.query(User).options(joinedload(User.department)).order_by(User.id)]
@app.patch("/api/admin/users/{user_id}/active")
def toggle_user(user_id:int,db:Session=Depends(get_db),user:User=Depends(allow("admin"))):
    target=db.get(User,user_id)
    if not target: raise HTTPException(404,"User not found")
    if target.id==user.id: raise HTTPException(400,"Cannot deactivate your own account")
    target.active=not target.active; log(db,user.id,"user_access_changed","user",target.id,str(target.active)); db.commit(); return {"active":target.active}
@app.get("/api/admin/audit")
def audit(db:Session=Depends(get_db),user:User=Depends(allow("admin"))):
    rows=db.query(AuditLog).options(joinedload(AuditLog.user)).order_by(desc(AuditLog.created_at)).limit(100).all()
    return [{"id":r.id,"action":r.action,"entity_type":r.entity_type,"entity_id":r.entity_id,"details":r.details,"user":r.user.name if r.user else "System","created_at":r.created_at.isoformat()} for r in rows]


class RemarkIn(BaseModel): body: str = Field(min_length=2, max_length=3000)

@app.post("/api/complaints/{public_id}/remarks")
def add_remark(public_id: str, data: RemarkIn, db: Session=Depends(get_db), user: User=Depends(allow("admin", "authority"))):
    c=db.query(Complaint).filter_by(public_id=public_id).first()
    if not c: raise HTTPException(404, "Complaint not found")
    if user.role == "authority" and c.department_id != user.department_id: raise HTTPException(403, "Complaint belongs to another department")
    db.add(ComplaintRemark(complaint_id=c.id, user_id=user.id, body=data.body))
    log(db, user.id, "internal_remark_added", "complaint", c.public_id, "Internal note added")
    db.commit()
    return {"message":"Internal remark added"}

@app.post("/api/complaints/{public_id}/completion-photo")
def completion_photo(public_id: str, image: UploadFile=File(...), db: Session=Depends(get_db), user: User=Depends(allow("admin", "authority", "field_staff"))):
    c=db.query(Complaint).filter_by(public_id=public_id).first()
    if not c: raise HTTPException(404, "Complaint not found")
    if not can_view(user,c):raise HTTPException(403,"Complaint is outside your assignment scope")
    if image.content_type not in ["image/jpeg", "image/png", "image/webp"]: raise HTTPException(415, "Upload a JPG, PNG or WebP image")
    content=image.file.read(8*1024*1024+1)
    if len(content)>8*1024*1024: raise HTTPException(413, "Image must be smaller than 8 MB")
    if not valid_image_content(content,image.content_type):raise HTTPException(415,"Image content does not match its declared type")
    extension={"image/jpeg":".jpg","image/png":".png","image/webp":".webp"}[image.content_type]
    filename=f"{uuid.uuid4().hex}{extension}"
    (UPLOAD_DIR/filename).write_bytes(content)
    db.add(ComplaintImage(complaint_id=c.id, file_path=filename, image_type="completion"))
    log(db, user.id, "completion_photo_uploaded", "complaint", c.public_id, "Completion evidence uploaded")
    db.commit()
    return {"message":"Completion photo uploaded"}

class DepartmentIn(BaseModel): name: str=Field(min_length=3,max_length=120); code: str=Field(min_length=2,max_length=16); description: str=Field(default="",max_length=300)
@app.post("/api/admin/departments")
def create_department(data: DepartmentIn, db: Session=Depends(get_db), user: User=Depends(allow("admin"))):
    if db.query(Department).filter((Department.name==data.name)|(Department.code==data.code)).first(): raise HTTPException(409,"Department name or code already exists")
    d=Department(name=data.name,code=data.code.upper(),description=data.description); db.add(d); db.flush(); log(db,user.id,"department_created","department",d.id,d.name); db.commit()
    return {"id":d.id,"name":d.name,"code":d.code,"description":d.description}

class DepartmentUpdateIn(BaseModel):name:Optional[str]=Field(default=None,min_length=3,max_length=120);code:Optional[str]=Field(default=None,min_length=2,max_length=16);description:Optional[str]=Field(default=None,max_length=300)
@app.patch("/api/admin/departments/{department_id}")
def update_department(department_id:int,data:DepartmentUpdateIn,db:Session=Depends(get_db),user:User=Depends(allow("admin"))):
    department=db.get(Department,department_id)
    if not department:raise HTTPException(404,"Department not found")
    values=data.model_dump(exclude_unset=True)
    if "code" in values:values["code"]=values["code"].upper()
    if values and db.query(Department).filter(Department.id!=department.id,((Department.name==values.get("name",department.name))|(Department.code==values.get("code",department.code)))).first():raise HTTPException(409,"Department name or code already exists")
    for key,value in values.items():setattr(department,key,value)
    log(db,user.id,"department_updated","department",department.id,json.dumps(values));db.commit()
    return {"id":department.id,"name":department.name,"code":department.code,"description":department.description}

@app.get("/api/department/overview")
def department_overview(db: Session=Depends(get_db), user: User=Depends(allow("admin", "authority"))):
    query=db.query(Department)
    if user.role == "authority": query=query.filter(Department.id==user.department_id)
    result=[]
    for d in query.all():
        total=db.query(Complaint).filter_by(department_id=d.id).count()
        resolved=db.query(Complaint).filter(Complaint.department_id==d.id,Complaint.status.in_(["Resolved","Citizen Verified","Closed"])).count()
        overdue=db.query(Complaint).filter(Complaint.department_id==d.id,Complaint.due_at<datetime.now(timezone.utc),~Complaint.status.in_(["Resolved","Citizen Verified","Closed","Rejected"])).count()
        result.append({"name":d.name,"total":total,"resolved":resolved,"rate":round(resolved*100/total) if total else 0,"overdue":overdue})
    return result

@app.get("/api/complaints/{public_id}/remarks")
def complaint_remarks(public_id: str, db: Session=Depends(get_db), user: User=Depends(allow("admin", "authority"))):
    c=db.query(Complaint).filter_by(public_id=public_id).first()
    if not c: raise HTTPException(404,"Complaint not found")
    if user.role=="authority" and c.department_id!=user.department_id: raise HTTPException(403,"Complaint belongs to another department")
    rows=db.query(ComplaintRemark).options(joinedload(ComplaintRemark.user)).filter_by(complaint_id=c.id).order_by(ComplaintRemark.created_at.desc()).all()
    return [{"body":r.body,"user":r.user.name,"created_at":r.created_at.isoformat()} for r in rows]

@app.get("/api/notifications")
def notifications(unread_only:bool=False,db:Session=Depends(get_db),user:User=Depends(get_current)):
    query=db.query(Notification).filter_by(user_id=user.id)
    if unread_only:query=query.filter(Notification.read_at.is_(None))
    rows=query.order_by(Notification.created_at.desc()).limit(100).all()
    return [{"id":r.id,"complaint_id":r.complaint_id,"public_id":r.complaint.public_id if r.complaint else None,"kind":r.kind,"title":r.title,"body":r.body,"read_at":r.read_at.isoformat() if r.read_at else None,"created_at":r.created_at.isoformat()} for r in rows]

@app.patch("/api/notifications/{notification_id}/read")
def mark_notification_read(notification_id:int,db:Session=Depends(get_db),user:User=Depends(get_current)):
    row=db.query(Notification).filter_by(id=notification_id,user_id=user.id).first()
    if not row:raise HTTPException(404,"Notification not found")
    if row.read_at is None:row.read_at=datetime.now(timezone.utc);db.commit()
    return {"id":row.id,"read_at":row.read_at.isoformat()}

@app.post("/api/notifications/read-all")
def mark_all_notifications_read(db:Session=Depends(get_db),user:User=Depends(get_current)):
    now=datetime.now(timezone.utc)
    db.query(Notification).filter_by(user_id=user.id,read_at=None).update({"read_at":now},synchronize_session=False);db.commit()
    return {"message":"Notifications marked as read"}

@app.get("/api/admin/sla-rules")
def get_sla_rules(db:Session=Depends(get_db),user:User=Depends(allow("admin"))):
    initialize_sla_rules(db)
    return [{"priority":r.priority,"hours":r.hours,"active":r.active,"sample":True} for r in db.query(SLARule).order_by(SLARule.id)]

class SLARuleUpdate(BaseModel):hours:float=Field(gt=0,le=8760);active:bool=True
@app.put("/api/admin/sla-rules/{priority}")
def update_sla_rule(priority:str,data:SLARuleUpdate,db:Session=Depends(get_db),user:User=Depends(allow("admin"))):
    if priority not in DEFAULT_SLA_HOURS:raise HTTPException(404,"Unknown priority")
    row=db.query(SLARule).filter_by(priority=priority).first()
    if not row:row=SLARule(priority=priority,hours=data.hours,active=data.active);db.add(row)
    else:row.hours=data.hours;row.active=data.active
    # Apply the updated sample SLA to open complaints of this priority.
    for complaint in db.query(Complaint).filter_by(priority=priority).filter(~Complaint.status.in_(["Resolved","Citizen Verified","Closed","Rejected","Escalated"])).all():
        complaint.due_at=complaint.created_at+timedelta(hours=data.hours) if data.active else None
    log(db,user.id,"sla_rule_updated","sla_rule",priority,f"Sample target {data.hours:g} hours; active={data.active}");db.commit()
    return {"priority":priority,"hours":row.hours,"active":row.active,"sample":True}


from .ai.api import router as ai_router
app.include_router(ai_router)

# When Render builds the Vite frontend into the repository's frontend/dist,
# serve the UI and API from the same origin. Local development keeps using Vite.
FRONTEND_DIST = Path(os.getenv(
    "CIVIC_FRONTEND_DIR",
    Path(__file__).resolve().parents[2] / "frontend" / "dist",
)).resolve()
if FRONTEND_DIST.is_dir():
    app.mount("/assets", StaticFiles(directory=FRONTEND_DIST / "assets"), name="frontend-assets")

    @app.get("/", include_in_schema=False)
    def frontend_index():
        return FileResponse(FRONTEND_DIST / "index.html")

    @app.get("/{full_path:path}", include_in_schema=False)
    def frontend_routes(full_path: str):
        # Keep unknown API paths as API 404s instead of returning the SPA shell.
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not found")
        candidate = (FRONTEND_DIST / full_path).resolve()
        if candidate.is_relative_to(FRONTEND_DIST) and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(FRONTEND_DIST / "index.html")
