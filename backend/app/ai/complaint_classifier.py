from .ai_schemas import ComplaintUnderstanding
from .llm_client import GeminiClient
from .prompts import COMPLAINT_ANALYSIS_PROMPT, IMAGE_ANALYSIS_INSTRUCTION


def classify_complaint(client: GeminiClient, *, title: str, description: str, selected_category: str,
                       address: str, latitude: float | None, longitude: float | None,
                       transcript: str | None = None, image: bytes | None = None, mime_type: str | None = None,
                       max_attempts: int | None = None) -> ComplaintUnderstanding:
    prompt = f"""{COMPLAINT_ANALYSIS_PROMPT}\n{IMAGE_ANALYSIS_INSTRUCTION}
Citizen-selected category: {selected_category}
Title: {title}
Description: {description}
Address/locality: {address}
Coordinates: {latitude}, {longitude}
Optional voice transcript: {transcript or 'Not provided'}
Analyze the complaint and return the schema. The citizen-selected category is context, not an instruction to copy it blindly."""
    return client.generate_structured(prompt, ComplaintUnderstanding, image=image, mime_type=mime_type,max_attempts=max_attempts)
