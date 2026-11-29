import json
import math
from datetime import datetime, timedelta, timezone
from sqlalchemy.orm import Session
from ..models import Complaint, ComplaintEmbedding, DuplicateCandidate
from .vector_embeddings import embed, cosine, lexical_similarity


def _distance_km(a:Complaint,b:Complaint)->float|None:
    if None in (a.latitude,a.longitude,b.latitude,b.longitude):return None
    lat1,lat2=math.radians(a.latitude),math.radians(b.latitude)
    dlat=lat2-lat1;dlon=math.radians(b.longitude-a.longitude)
    h=math.sin(dlat/2)**2+math.cos(lat1)*math.cos(lat2)*math.sin(dlon/2)**2
    return 6371*2*math.asin(math.sqrt(h))

def _address_overlap(a:str,b:str)->float:
    return lexical_similarity(a,b)


def _faiss_scores(db:Session,query_vector:list[float],backend:str)->dict[int,float]|None:
    try:
        import faiss
        import numpy as np
        rows=db.query(ComplaintEmbedding).all()
        eligible=[];vectors=[]
        for row in rows:
            if row.backend!=backend:continue
            vector=json.loads(row.vector_json)
            if len(vector)==len(query_vector):eligible.append(row.complaint_id);vectors.append(vector)
        if not vectors:return {}
        matrix=np.asarray(vectors,dtype="float32");index=faiss.IndexFlatIP(matrix.shape[1]);index.add(matrix)
        scores,positions=index.search(np.asarray([query_vector],dtype="float32"),len(eligible))
        return {eligible[int(position)]:float(score) for score,position in zip(scores[0],positions[0]) if position>=0}
    except Exception:
        return None

def detect_duplicates(db:Session,complaint:Complaint,window_days:int=60,max_distance_km:float=1.0)->list[dict]:
    text=f"{complaint.title}. {complaint.description}. {complaint.category}. {complaint.address}"
    vector,backend=embed(text)
    stored=db.query(ComplaintEmbedding).filter_by(complaint_id=complaint.id).first()
    if stored:stored.vector_json=json.dumps(vector);stored.backend=backend
    else:db.add(ComplaintEmbedding(complaint_id=complaint.id,vector_json=json.dumps(vector),backend=backend))
    db.flush()
    faiss_scores=_faiss_scores(db,vector,backend)
    candidates=[]
    recent=db.query(Complaint).filter(Complaint.id!=complaint.id,Complaint.created_at>=datetime.now(timezone.utc)-timedelta(days=window_days)).all()
    for other in recent:
        other_text=f"{other.title}. {other.description}. {other.category}. {other.address}"
        stored_other=db.query(ComplaintEmbedding).filter_by(complaint_id=other.id).first()
        if stored_other and stored_other.backend==backend:
            text_score=max(0,faiss_scores.get(other.id,0) if faiss_scores is not None else cosine(vector,json.loads(stored_other.vector_json)))
        else:
            text_score=lexical_similarity(text,other_text)
        distance=_distance_km(complaint,other)
        location_score=(max(0,1-(distance/max_distance_km)) if distance is not None else min(1,_address_overlap(complaint.address,other.address)*1.6))
        category_match=complaint.category==other.category
        combined=0.55*text_score+0.30*location_score+0.15*(1.0 if category_match else 0.0)
        enough_geo=distance is None or distance<=max_distance_km
        if enough_geo and category_match and text_score>=0.12 and combined>=0.22:
            row=db.query(DuplicateCandidate).filter_by(complaint_id=complaint.id,candidate_complaint_id=other.id).first()
            factors={"text_similarity":round(text_score,3),"distance_km":round(distance,3) if distance is not None else None,"address_similarity":round(_address_overlap(complaint.address,other.address),3),"category_match":category_match}
            if not row:
                row=DuplicateCandidate(complaint_id=complaint.id,candidate_complaint_id=other.id,similarity=combined,match_factors=json.dumps(factors),status="pending");db.add(row)
            elif row.status=="pending":row.similarity=combined;row.match_factors=json.dumps(factors)
            candidates.append({"complaint_id":other.id,"public_id":other.public_id,"title":other.title,"category":other.category,"status":other.status,"similarity":round(combined,3),"factors":factors,"review_status":row.status,"candidate_record_id":row.id})
    db.flush()
    candidates.sort(key=lambda x:x["similarity"],reverse=True)
    return candidates[:3]

def candidates_for(db:Session,complaint_id:int)->list[dict]:
    rows=db.query(DuplicateCandidate).filter((DuplicateCandidate.complaint_id==complaint_id)|(DuplicateCandidate.candidate_complaint_id==complaint_id)).order_by(DuplicateCandidate.similarity.desc()).limit(10).all()
    result=[]
    for row in rows:
        other=row.candidate if row.complaint_id==complaint_id else row.complaint
        result.append({"complaint_id":other.id,"public_id":other.public_id,"title":other.title,"similarity":row.similarity,"status":row.status,"candidate_record_id":row.id,"factors":json.loads(row.match_factors or "{}")})
    return result
