from .ai_schemas import ImageUnderstanding, ComplaintUnderstanding


def extract_image_analysis(result: ComplaintUnderstanding) -> ImageUnderstanding | None:
    """Return the validated multimodal image assessment from the unified model response."""
    return result.image_analysis
