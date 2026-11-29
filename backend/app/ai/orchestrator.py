import json
import logging
import os
import threading
from datetime import datetime, timezone, timedelta
from pathlib import Path
from sqlalchemy.orm import Session
from sqlalchemy import and_,or_
from ..database import SessionLocal
from ..models import (AIProcessingResult, Assignment, AuditLog, Complaint, ComplaintImage,
                      ComplaintStatusHistory, User, Notification, SLARule, RoutingDecision)
from .ai_schemas import ComplaintUnderstanding, IssueCategory, Severity
from .complaint_classifier import classify_complaint
from .complaint_summarizer import summarize_complaint
from ..gis import suggest_department
from ..storage import storage
from .duplicate_detector import detect_duplicates
from .image_analyzer import extract_image_analysis
from .llm_client import AIProviderError, GeminiClient, llm_client
from .priority_engine import assess_priority

logger=logging.getLogger("civicresolve.ai")
_locks_guard=threading.Lock()
_locks:dict[int,threading.Lock]={}
CATEGORIES=[item.value for item in IssueCategory]

def _fallback_analysis(complaint:Complaint,image_exists:bool)->ComplaintUnderstanding:
    text=f"{complaint.title} {complaint.description}".casefold()
    category=complaint.category if complaint.category in CATEGORIES else CATEGORIES[-1]
    labels={"Road damage / Potholes":["pothole","road","asphalt"],"Broken streetlights":["streetlight","street light","lamp"],"Garbage accumulation":["garbage","waste","rubbish"],"Drainage and sewage":["drain","sewage","flood"],"Water supply":["water","supply","leak"],"Public infrastructure":["footpath","sign","public asset"]}
    for candidate,terms in labels.items():
        if any(term in text for term in terms):category=candidate;break
    risks=[]
    for cue in ["open manhole","exposed live wire","electric shock","sinkhole","road collapsed","water contaminated"]:
        if cue in text:risks.append(cue)
    severity="Critical" if risks else "High" if any(k in text for k in ["deep","severe","danger","injury","overflowing","blocked","school"]) else "Medium"
    department={"Road damage / Potholes":"Roads & Infrastructure","Broken streetlights":"Electrical Services","Garbage accumulation":"Sanitation","Drainage and sewage":"Water & Drainage","Water supply":"Water & Drainage","Public infrastructure":"Roads & Infrastructure"}.get(category,"")
    image=None
    if image_exists:
        image={"description":"Image analysis unavailable; authority should inspect the uploaded evidence.","predicted_category":None,"visual_severity":"Unknown","confidence":0.0,"human_inspection_required":True}
    return ComplaintUnderstanding(category=category,subcategory="Needs review",problem_description=complaint.description[:650],severity=severity,
        safety_risks=risks,affected_people=None,duration_hours=None,location_sensitivity="unknown",recommended_department=department,
        suggested_priority=severity if severity in {"Critical","High"} else "Medium",confidence=0.35,missing_information=["duration of issue","number of people affected"],
        explanation="AI provider unavailable; this advisory uses the citizen's selected category and local keyword fallback.",image_analysis=image,
        likely_cause="Not determined from available information.",recommended_action="Review the report and arrange inspection if the problem is confirmed.",
        evidence_available="Citizen description"+(" and uploaded photograph (not analyzed)" if image_exists else ""),field_inspection_required=True)

def _append_status(db:Session,complaint:Complaint,to_status:str,system_user:User,reason:str|None=None):
    old=complaint.status
    if old==to_status:return
    complaint.status=to_status
    db.add(ComplaintStatusHistory(complaint_id=complaint.id,from_status=old,to_status=to_status,user_id=system_user.id,reason=reason))
    db.add(AuditLog(user_id=system_user.id,action="status_changed",entity_type="complaint",entity_id=complaint.public_id,details=f"{old} → {to_status}"))

def process_complaint(complaint_id:int, session_factory=SessionLocal, client:GeminiClient=llm_client)->None:
    """Idempotent pipeline entry point, suitable for a FastAPI background task."""
    with _locks_guard: lock=_locks.setdefault(complaint_id,threading.Lock())
    if not lock.acquire(blocking=False):return
    db=session_factory()
    try:
        complaint=db.get(Complaint,complaint_id)
        if not complaint:return
        row=db.query(AIProcessingResult).filter_by(complaint_id=complaint_id).first()
        if row is None:
            row=AIProcessingResult(complaint_id=complaint_id,processing_status="queued");db.add(row);db.flush()
        if row.processing_status in {"completed","fallback"}:return
        now_utc=datetime.now(timezone.utc)
        claim_filter=AIProcessingResult.processing_status.in_(["queued","failed"])
        if row.processing_status=="processing":
            external_ai = client.available and os.getenv("CIVIC_EXTERNAL_PROCESSING_ENABLED", "false").lower() in {"1","true","yes","on"}
            cutoff=now_utc-timedelta(seconds=90 if external_ai else 20)
            claim_filter=and_(AIProcessingResult.processing_status=="processing",or_(AIProcessingResult.started_at.is_(None),AIProcessingResult.started_at<cutoff))
        claimed=db.query(AIProcessingResult).filter_by(id=row.id).filter(claim_filter).update(
            {"processing_status":"processing","started_at":now_utc,"error_code":None},synchronize_session=False)
        if claimed!=1:
            db.rollback()
            return
        db.refresh(row)
        system_user=db.query(User).filter_by(email="ai-engine@system.local").first()
        if not system_user:
            logger.error("AI system actor is not seeded; processing skipped")
            db.rollback()
            return
        if complaint.status=="Submitted":
            _append_status(db,complaint,"AI Processing",system_user,"Centralized AI review started")
        db.commit()
        complaint=db.get(Complaint,complaint_id)
        row=db.query(AIProcessingResult).filter_by(complaint_id=complaint_id).first()
        image_row=db.query(ComplaintImage).filter_by(complaint_id=complaint_id,image_type="evidence").first()
        image_bytes=None;mime_type=None
        if image_row and storage.exists(Path(image_row.file_path).name):
            image_bytes=storage.get(Path(image_row.file_path).name);mime_type={".jpg":"image/jpeg",".jpeg":"image/jpeg",".png":"image/png",".webp":"image/webp"}.get(Path(image_row.file_path).suffix.lower())
        error_code=None
        if client.available and os.getenv("CIVIC_EXTERNAL_PROCESSING_ENABLED", "false").lower() in {"1","true","yes","on"}:
            try:
                analysis=classify_complaint(client,title=complaint.title,description=complaint.description,selected_category=complaint.category,
                    address=complaint.address,latitude=complaint.latitude,longitude=complaint.longitude,transcript=complaint.voice_transcript,image=image_bytes,mime_type=mime_type)
                mode="gemini";model=client.model
            except AIProviderError as exc:
                error_code=exc.code
                if image_bytes:
                    try:
                        # Image failures do not block text understanding; omit the photo and retry once.
                        analysis=classify_complaint(client,title=complaint.title,description=complaint.description,selected_category=complaint.category,
                            address=complaint.address,latitude=complaint.latitude,longitude=complaint.longitude,transcript=complaint.voice_transcript,max_attempts=1)
                        analysis.image_analysis=None
                        error_code="image_analysis_failed_text_only";mode="gemini";model=client.model
                    except AIProviderError as text_exc:
                        error_code=text_exc.code;analysis=_fallback_analysis(complaint,bool(image_row));mode="fallback";model="deterministic-fallback"
                else:
                    analysis=_fallback_analysis(complaint,bool(image_row));mode="fallback";model="deterministic-fallback"
            except Exception:
                # Keep personal data and provider payloads out of logs.
                logger.error("Unexpected AI pipeline failure (error_code=pipeline_error)")
                error_code="pipeline_error";analysis=_fallback_analysis(complaint,bool(image_row));mode="fallback";model="deterministic-fallback"
        else:
            analysis=_fallback_analysis(complaint,bool(image_row));mode="fallback";model="deterministic-fallback"
            error_code="ai_disabled" if not client.enabled else ("external_processing_disabled" if os.getenv("CIVIC_EXTERNAL_PROCESSING_ENABLED", "false").lower() not in {"1","true","yes","on"} else "missing_gemini_api_key")
        image_analysis=extract_image_analysis(analysis)
        priority=assess_priority(analysis,complaint.title,complaint.description,complaint.address)
        routing=suggest_department(db, complaint.latitude, complaint.longitude)
        routing={**routing, "model_suggestion":analysis.recommended_department,
                 "advisory":"Model department suggestions are not official assignments."}
        duplicates=detect_duplicates(db,complaint)
        summary=summarize_complaint(client,analysis,complaint.address,bool(image_row))
        result={"analysis":analysis.model_dump(mode="json"),"image_analysis":image_analysis.model_dump(mode="json") if image_analysis else None,
                "priority":priority,"routing":routing,"duplicates":duplicates,"summary":summary,
                "advisory":"AI output is advisory only. Human authority review controls official findings, assignment exceptions, and status changes."}
        row.result_json=json.dumps(result,ensure_ascii=False);row.processing_status="completed" if mode=="gemini" else "fallback";row.mode=mode;row.model=model;row.error_code=error_code;row.completed_at=datetime.now(timezone.utc)
        complaint.priority=priority["priority"]
        decision=db.query(RoutingDecision).filter_by(complaint_id=complaint.id).first()
        if decision:
            decision.dataset_id=routing["dataset"].id if routing["dataset"] else None
            decision.department_id=routing["department_id"]
            decision.status=routing["status"]
            decision.matched_boundaries=json.dumps(routing["matches"])
            decision.reason_code=routing["reason_code"]
        # GIS output is a suggestion only. An authorized human assigns department/staff.
        if complaint.status=="AI Processing":
            _append_status(db,complaint,"Submitted",system_user,"AI intake complete; human assignment required")
        db.add(Notification(user_id=complaint.citizen_id,complaint_id=complaint.id,kind="ai_completed",title="AI review complete",body=f"AI intake review for {complaint.public_id} is complete. The result is advisory.") )
        db.add(AuditLog(user_id=system_user.id,action="ai_processing_completed",entity_type="complaint",entity_id=complaint.public_id,details=f"mode={mode}; priority={priority['priority']}; duplicate_candidates={len(duplicates)}"))
        db.commit()
    except Exception:
        db.rollback()
        logger.error("AI pipeline persistence failure (error_code=pipeline_persistence_error)")
        try:
            row=db.query(AIProcessingResult).filter_by(complaint_id=complaint_id).first()
            if row:
                row.processing_status="failed";row.error_code="pipeline_persistence_error";row.completed_at=datetime.now(timezone.utc);db.commit()
        except Exception:db.rollback()
    finally:
        db.close();lock.release()
