from enum import Enum
from typing import Optional
from pydantic import BaseModel, Field, ConfigDict

class IssueCategory(str, Enum):
    ROAD = "Road damage / Potholes"
    LIGHTING = "Broken streetlights"
    GARBAGE = "Garbage accumulation"
    DRAINAGE = "Drainage and sewage"
    WATER = "Water supply"
    INFRASTRUCTURE = "Public infrastructure"

class PriorityLevel(str, Enum):
    CRITICAL = "Critical"
    HIGH = "High"
    MEDIUM = "Medium"
    LOW = "Low"

class Severity(str, Enum):
    LOW = "Low"
    MEDIUM = "Medium"
    HIGH = "High"
    CRITICAL = "Critical"
    UNKNOWN = "Unknown"

class ImageUnderstanding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str = Field(max_length=600)
    predicted_category: Optional[IssueCategory] = None
    visual_severity: Severity = Severity.UNKNOWN
    confidence: float = Field(ge=0, le=1)
    human_inspection_required: bool = True

class ComplaintUnderstanding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: IssueCategory
    subcategory: str = Field(max_length=100)
    problem_description: str = Field(max_length=700)
    severity: Severity
    safety_risks: list[str] = Field(max_length=8)
    affected_people: Optional[int] = Field(default=None, ge=0)
    duration_hours: Optional[float] = Field(default=None, ge=0)
    location_sensitivity: str = Field(description="ordinary, school, hospital, transit, public gathering, or unknown", max_length=30)
    recommended_department: str = Field(max_length=120, description="Advisory only; backend routing rules decide final department")
    suggested_priority: PriorityLevel
    confidence: float = Field(ge=0, le=1)
    missing_information: list[str] = Field(max_length=8)
    explanation: str = Field(max_length=500)
    image_analysis: Optional[ImageUnderstanding] = None
    likely_cause: str = Field(max_length=250)
    recommended_action: str = Field(max_length=350)
    evidence_available: str = Field(max_length=250)
    field_inspection_required: bool = True

class AssistantReply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answer: str = Field(max_length=1600)
    source_titles: list[str] = Field(max_length=5)
    confidence: float = Field(ge=0, le=1)
    needs_human_support: bool = False
