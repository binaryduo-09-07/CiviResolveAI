import re
import os
from .ai_schemas import ComplaintUnderstanding

CRITICAL_PATTERNS = [
    r"open manhole", r"exposed live wire", r"electric shock", r"building (?:is )?collaps(?:e|ed|ing)?", r"bridge (?:is )?collaps(?:e|ed|ing)?",
    r"road (?:has )?caved? in", r"sinkhole", r"sewage (?:entering|in) drinking water", r"water contaminated",
    r"fire hydrant (?:broken|leaking) near", r"major gas leak",
]


def assess_priority(analysis: ComplaintUnderstanding, title: str, description: str, address: str) -> dict:
    # Use resident-provided evidence only for the precautionary phrase trigger;
    # model-generated risk labels cannot independently trigger a critical flag.
    evidence = " ".join([title, description, address]).lower()
    # A phrase preceded by a short negation window is not evidence of an active hazard.
    matched = next((pattern for pattern in CRITICAL_PATTERNS
                    if any(not re.search(r"\b(?:no|not|never|without|isn't|isnt|wasn't|wasnt)\b(?:\W+\w+){0,3}\W*$", evidence[max(0,m.start()-45):m.start()])
                           for m in re.finditer(pattern, evidence))), None)
    if matched:
        return {"priority":"Critical","reasoning":"A safety phrase triggered a precautionary review flag; this is not a validated risk score. Authority review is required.","safety_override":True,"manual_review_required":True}
    score = {"Critical":4,"High":3,"Medium":2,"Low":1}.get(analysis.suggested_priority, 2)
    score = max(score, {"Critical":4,"High":3,"Medium":2,"Low":1}.get(analysis.severity.value, 2))
    if analysis.safety_risks: score=max(score,3)
    if analysis.affected_people is not None:
        if analysis.affected_people >= 100: score=max(score,3)
        elif analysis.affected_people >= 20: score=max(score,2)
    if analysis.duration_hours is not None and analysis.duration_hours >= 72: score=min(4,score+1)
    if analysis.location_sensitivity.lower() in {"school","hospital","transit","public gathering"}: score=min(4,score+1)
    priority={4:"Critical",3:"High",2:"Medium",1:"Low"}[score]
    reasons=[f"Model/validated severity: {analysis.severity.value.lower()}"]
    if analysis.safety_risks: reasons.append("reported safety risk present")
    if analysis.affected_people and analysis.affected_people>=20: reasons.append("multiple people potentially affected")
    if analysis.duration_hours and analysis.duration_hours>=72: reasons.append("reported duration is 72+ hours")
    if analysis.location_sensitivity.lower() in {"school","hospital","transit","public gathering"}: reasons.append("sensitive public location mentioned")
    try: threshold=min(1.0,max(0.0,float(os.getenv("AI_CONFIDENCE_THRESHOLD","0.65"))))
    except ValueError: threshold=0.65
    uncertain=analysis.confidence < threshold
    return {"priority":priority,"confidence":min(1.0,max(0.0,analysis.confidence)),"reasoning":"; ".join(reasons)+". Advisory estimate for authority review.","safety_override":False,"manual_review_required":uncertain}
