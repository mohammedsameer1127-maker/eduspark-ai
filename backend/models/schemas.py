"""
Pydantic schemas that define the API request / response shapes.
These must match the frontend TypeScript interfaces exactly.
"""

from __future__ import annotations

from pydantic import BaseModel, Field


# ---------- Health ----------
class HealthModels(BaseModel):
    """Status of each AI sub-system."""
    ollama_llm: str = Field(alias="Ollama LLM (llama3:latest)")
    llava_vision: str = Field(alias="LLaVA Vision (llava:latest)")
    nomic_embed: str = Field(alias="Nomic Embed (nomic-embed-text:latest)")
    whisper_stt: str = Field(alias="Whisper (Speech-to-Text)")
    nllb_translation: str = Field(alias="NLLB-200 (Translation)")

    class Config:
        populate_by_name = True


class HealthResponse(BaseModel):
    status: str
    models: dict[str, str]


# ---------- Analyze ----------
class AnalyzeRequest(BaseModel):
    text: str
    language: str = "en"


class InsightResult(BaseModel):
    observation_type: str = "issue"  # "positive" or "issue"
    identified_issue: str
    curriculum_topic: str
    age_group: str
    suggested_activity: str
    required_materials: list[str]
    activity_duration: str
    extracted_text: str | None = None
