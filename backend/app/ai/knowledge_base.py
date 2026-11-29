import json
import re
from pathlib import Path
from sqlalchemy.orm import Session
from ..models import KnowledgeChunk
from .vector_embeddings import embed,cosine,lexical_similarity

KNOWLEDGE_DIR=Path(__file__).with_name("knowledge")

def _documents()->list[tuple[str,str,str]]:
    docs=[]
    for path in sorted(KNOWLEDGE_DIR.glob("*.md")):
        text=path.read_text(encoding="utf-8")
        sections=re.split(r"(?m)^##\s+",text)
        for index,section in enumerate(sections):
            body=section.strip()
            if not body:continue
            lines=body.splitlines();title=lines[0].lstrip("# ").strip()[:180];content="\n".join(lines[1:]).strip()
            if content:docs.append((f"{path.stem}-{index}",title,content))
    return docs

def initialize_knowledge(db:Session)->None:
    for key,title,body in _documents():
        vector,_=embed(title+" "+body)
        row=db.query(KnowledgeChunk).filter_by(document_key=key).first()
        if row:row.title=title;row.body=body;row.embedding_json=json.dumps(vector)
        else:db.add(KnowledgeChunk(document_key=key,title=title,body=body,embedding_json=json.dumps(vector)))
    db.commit()

def retrieve(db:Session,question:str,limit:int=4)->list[dict]:
    query_vector,_=embed(question)
    qtokens=set(re.findall(r"[a-z0-9]+",question.casefold()))
    scored=[]
    for row in db.query(KnowledgeChunk).all():
        vector_score=max(0,cosine(query_vector,json.loads(row.embedding_json)))
        lexical=lexical_similarity(question,row.title+" "+row.body)
        score=.6*vector_score+.4*lexical
        if qtokens.intersection(set(re.findall(r"[a-z0-9]+",row.title.casefold()))):score+=.12
        scored.append((score,row))
    scored.sort(key=lambda pair:pair[0],reverse=True)
    return [{"title":row.title,"text":row.body,"score":round(score,3)} for score,row in scored[:limit] if score>0]
