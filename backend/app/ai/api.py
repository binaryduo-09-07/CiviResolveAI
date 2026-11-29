import json
from datetime import datetime,timezone
from fastapi import APIRouter,BackgroundTasks,Depends,HTTPException
from pydantic import BaseModel,Field
from sqlalchemy.orm import Session
from ..database import get_db
from ..models import AIProcessingResult,Complaint,DuplicateCandidate,Department,RoutingRule,User,AuditLog
from .department_router import list_rules
from .duplicate_detector import candidates_for
from .assistant import answer_question
from .llm_client import llm_client
from .orchestrator import process_complaint
from ..settings import env_bool

# Imported late by main.py after its auth helpers are defined.
from ..main import allow,can_view,get_current
router=APIRouter(prefix="/api/ai",tags=["AI intelligence"])

class AssistantQuestion(BaseModel):question:str=Field(min_length=3,max_length=1200)
class RoutingRuleCreate(BaseModel):category:str=Field(min_length=3,max_length=80);subcategory:str=Field(default="*",max_length=100);jurisdiction:str=Field(min_length=1,max_length=120);department_id:int|None=None;active:bool=True
class RoutingRuleUpdate(BaseModel):category:str|None=None;subcategory:str|None=None;jurisdiction:str|None=None;department_id:int|None=None;active:bool|None=None
class DuplicateReview(BaseModel):status:str

@router.get("/status")
def ai_status(user:User=Depends(get_current)):
    external_enabled=env_bool("CIVIC_EXTERNAL_PROCESSING_ENABLED",False)
    gemini_active=llm_client.available and external_enabled
    return {"enabled":llm_client.enabled,"configured":bool(llm_client.api_key),"external_processing_enabled":external_enabled,"provider":"Google Gemini","model":llm_client.model,"mode":"gemini" if gemini_active else "fallback","has_key":bool(llm_client.api_key)}

@router.get("/complaints/{public_id}")
def get_ai_result(public_id:str,db:Session=Depends(get_db),user:User=Depends(get_current)):
    complaint=db.query(Complaint).filter_by(public_id=public_id).first()
    if not complaint:raise HTTPException(404,"Complaint not found")
    if not can_view(user,complaint):raise HTTPException(403,"Not allowed to view this complaint")
    result=db.query(AIProcessingResult).filter_by(complaint_id=complaint.id).first()
    if not result:return {"processing_status":"not_started","mode":"fallback","model":llm_client.model if llm_client.available else "deterministic-fallback","result":None,"error_code":None,"duplicates":[]}
    return {"processing_status":result.processing_status,"mode":result.mode,"model":result.model,"created_at":result.created_at.isoformat(),"started_at":result.started_at.isoformat() if result.started_at else None,"completed_at":result.completed_at.isoformat() if result.completed_at else None,"error_code":result.error_code,"result":json.loads(result.result_json or "{}"),"duplicates":candidates_for(db,complaint.id)}

@router.post("/complaints/{public_id}/process")
def retry_processing(public_id:str,background_tasks:BackgroundTasks,db:Session=Depends(get_db),user:User=Depends(allow("admin"))):
    complaint=db.query(Complaint).filter_by(public_id=public_id).first()
    if not complaint:raise HTTPException(404,"Complaint not found")
    row=db.query(AIProcessingResult).filter_by(complaint_id=complaint.id).first()
    if row and row.processing_status=="processing":
        started=row.started_at
        if started and started.tzinfo is None: started=started.replace(tzinfo=timezone.utc)
        age=(datetime.now(timezone.utc)-started).total_seconds() if started else 10**9
        if age<90:return {"message":"Processing is still within its time limit","status":"processing","retry_after_seconds":max(1,int(90-age))}
        row.processing_status="queued";row.error_code="stale_processing_requeued";row.completed_at=None
        db.add(AuditLog(user_id=user.id,action="stale_ai_processing_retried",entity_type="complaint",entity_id=complaint.public_id,details=f"Previous AI task exceeded 90 seconds; age={int(age)} seconds"))
    if row:row.processing_status="queued";row.error_code=None;row.completed_at=None
    else:db.add(AIProcessingResult(complaint_id=complaint.id,processing_status="queued"))
    db.commit();background_tasks.add_task(process_complaint,complaint.id)
    return {"message":"AI analysis queued","status":"queued"}

@router.post("/assistant")
def ask_assistant(data:AssistantQuestion,db:Session=Depends(get_db),user:User=Depends(get_current)):
    return answer_question(db,data.question,llm_client)

@router.get("/routing-rules")
def routing_rules(db:Session=Depends(get_db),user:User=Depends(allow("admin"))):return list_rules(db)

@router.post("/routing-rules")
def create_routing_rule(data:RoutingRuleCreate,db:Session=Depends(get_db),user:User=Depends(allow("admin"))):
    if data.category not in {"Road damage / Potholes","Broken streetlights","Garbage accumulation","Drainage and sewage","Water supply","Public infrastructure"}:raise HTTPException(422,"Unknown complaint category")
    if data.department_id and not db.get(Department,data.department_id):raise HTTPException(422,"Department not found")
    rule=RoutingRule(**data.model_dump());db.add(rule);db.flush()
    db.add(AuditLog(user_id=user.id,action="routing_rule_created",entity_type="routing_rule",entity_id=str(rule.id),details=f"{rule.category}; jurisdiction={rule.jurisdiction}; department_id={rule.department_id}"));db.commit();db.refresh(rule)
    return {"id":rule.id,"category":rule.category,"subcategory":rule.subcategory,"jurisdiction":rule.jurisdiction,"department_id":rule.department_id,"active":rule.active}

@router.patch("/routing-rules/{rule_id}")
def update_routing_rule(rule_id:int,data:RoutingRuleUpdate,db:Session=Depends(get_db),user:User=Depends(allow("admin"))):
    rule=db.get(RoutingRule,rule_id)
    if not rule:raise HTTPException(404,"Routing rule not found")
    values=data.model_dump(exclude_unset=True)
    if values.get("department_id") and not db.get(Department,values["department_id"]):raise HTTPException(422,"Department not found")
    for key,value in values.items():setattr(rule,key,value)
    db.add(AuditLog(user_id=user.id,action="routing_rule_updated",entity_type="routing_rule",entity_id=str(rule.id),details=json.dumps(values)));db.commit();return {"message":"Routing rule updated","id":rule.id}

@router.post("/duplicates/{candidate_id}/review")
def review_duplicate(candidate_id:int,data:DuplicateReview,db:Session=Depends(get_db),user:User=Depends(allow("admin","authority"))):
    if data.status not in {"confirmed","rejected"}:raise HTTPException(422,"Status must be confirmed or rejected")
    row=db.get(DuplicateCandidate,candidate_id)
    if not row:raise HTTPException(404,"Potential duplicate not found")
    if user.role=="authority" and all(department_id not in {None,user.department_id} for department_id in (row.complaint.department_id,row.candidate.department_id)):raise HTTPException(403,"Candidate complaints are outside your department or the manual review queue")
    row.status=data.status;row.confirmed_by=user.id;row.confirmed_at=datetime.now(timezone.utc)
    db.add(AuditLog(user_id=user.id,action="duplicate_reviewed",entity_type="duplicate_candidate",entity_id=str(row.id),details=f"status={row.status}; complaint={row.complaint.public_id}; candidate={row.candidate.public_id}"));db.commit()
    return {"message":"Duplicate review saved","status":row.status,"linked_complaint_ids":[row.complaint.public_id,row.candidate.public_id] if row.status=="confirmed" else []}


@router.get("/admin/overview")
def ai_admin_overview(db:Session=Depends(get_db),user:User=Depends(allow("admin"))):
    from sqlalchemy import func
    total=db.query(Complaint).count()
    statuses=dict(db.query(AIProcessingResult.processing_status,func.count(AIProcessingResult.id)).group_by(AIProcessingResult.processing_status).all())
    modes=dict(db.query(AIProcessingResult.mode,func.count(AIProcessingResult.id)).group_by(AIProcessingResult.mode).all())
    pending_duplicates=db.query(DuplicateCandidate).filter_by(status="pending").count()
    manual_review=db.query(Complaint).filter(Complaint.department_id.is_(None)).count()
    external_enabled=env_bool("CIVIC_EXTERNAL_PROCESSING_ENABLED",False)
    gemini_active=llm_client.available and external_enabled
    return {"total_complaints":total,"processed":statuses.get("completed",0)+statuses.get("fallback",0),"queued":statuses.get("queued",0),"processing":statuses.get("processing",0),"failed":statuses.get("failed",0),"gemini_runs":modes.get("gemini",0),"fallback_runs":modes.get("fallback",0),"pending_duplicate_reviews":pending_duplicates,"manual_review_queue":manual_review,"model":llm_client.model,"enabled":llm_client.enabled,"configured":bool(llm_client.api_key),"external_processing_enabled":external_enabled,"mode":"gemini" if gemini_active else "fallback"}
