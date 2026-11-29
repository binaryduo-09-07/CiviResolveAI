from sqlalchemy.orm import Session
from .ai_schemas import AssistantReply
from .knowledge_base import retrieve
from .llm_client import GeminiClient,AIProviderError
from .prompts import ASSISTANT_PROMPT
from ..settings import env_bool


def answer_question(db:Session,question:str,client:GeminiClient)->dict:
    sources=retrieve(db,question,limit=4)
    if not sources:
        return {"answer":"I could not find relevant information in the local demonstration guidance. Please contact your assigned authority for help.","source_titles":[],"confidence":0.15,"needs_human_support":True,"mode":"local-rag-fallback"}
    context="\n\n".join(f"SOURCE: {item['title']}\n{item['text']}" for item in sources)
    if client.available and env_bool("CIVIC_EXTERNAL_PROCESSING_ENABLED", False):
        try:
            result=client.generate_structured(f"{ASSISTANT_PROMPT}\nRetrieved local guidance:\n{context}\n\nCitizen's question: {question}",AssistantReply)
            payload=result.model_dump(mode="json");payload["mode"]="gemini-rag";return payload
        except AIProviderError:
            pass
    # Local-only extractive answer keeps the assistant useful with AI disabled or quota exhausted.
    best=sources[0]
    answer=f"{best['title']}: {best['text'][:800]}\n\nThis is sample CivicResolve guidance, not verified government policy. Contact your department for case-specific help."
    return {"answer":answer,"source_titles":[s["title"] for s in sources],"confidence":min(.55,max(.2,best["score"])),"needs_human_support":True,"mode":"local-rag-fallback"}
