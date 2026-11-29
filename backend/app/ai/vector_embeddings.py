import hashlib
import math
import os
import re
from functools import lru_cache

DIMENSIONS=384

@lru_cache(maxsize=1)
def _sentence_encoder():
    if os.getenv("AI_USE_SENTENCE_TRANSFORMERS","false").lower() not in {"1","true","yes"}:
        return None
    try:
        from sentence_transformers import SentenceTransformer
        return SentenceTransformer(os.getenv("SENTENCE_TRANSFORMER_MODEL","all-MiniLM-L6-v2"), local_files_only=True)
    except Exception:
        return None

def embed(text: str) -> tuple[list[float],str]:
    encoder=_sentence_encoder()
    if encoder is not None:
        vector=encoder.encode([text],normalize_embeddings=True)[0].tolist()
        return vector,"sentence-transformers"
    # Stable signed feature hashing keeps embeddings local/offline; lexical fallback remains available.
    vector=[0.0]*DIMENSIONS
    tokens=re.findall(r"[a-z0-9]+",(text or "").casefold())
    features=tokens+[f"{a}_{b}" for a,b in zip(tokens,tokens[1:])]
    for feature in features:
        digest=hashlib.blake2b(feature.encode(),digest_size=8).digest()
        number=int.from_bytes(digest[:4],"little")%DIMENSIONS
        sign=1.0 if digest[4]&1 else -1.0
        vector[number]+=sign
    norm=math.sqrt(sum(x*x for x in vector)) or 1
    return [x/norm for x in vector],"sqlite-hashed-vector"

def cosine(a:list[float],b:list[float])->float:
    if len(a)!=len(b) or not a:return 0.0
    return max(-1.0,min(1.0,sum(x*y for x,y in zip(a,b))))

def lexical_similarity(a:str,b:str)->float:
    wa=set(re.findall(r"[a-z0-9]{3,}",(a or "").casefold()))
    wb=set(re.findall(r"[a-z0-9]{3,}",(b or "").casefold()))
    return len(wa&wb)/len(wa|wb) if wa|wb else 0.0
