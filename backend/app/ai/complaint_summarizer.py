from .ai_schemas import ComplaintUnderstanding
from .prompts import SUMMARIZER_INSTRUCTION
from .llm_client import GeminiClient


def summarize_complaint(client: GeminiClient, analysis: ComplaintUnderstanding, address: str, has_image: bool) -> dict:
    # The unified validated multimodal call already generated these fields, avoiding
    # extra provider calls and conserving free-tier quota.
    evidence=analysis.evidence_available or ("Citizen description" + (" and uploaded photograph" if has_image else ""))
    return {"what_happened":analysis.problem_description,"where":address,"likely_cause":analysis.likely_cause,
            "recommended_action":analysis.recommended_action,"evidence":evidence,
            "field_inspection_required":analysis.field_inspection_required,
            "advisory_notice":"AI-generated advisory summary; not an official inspection report."}
