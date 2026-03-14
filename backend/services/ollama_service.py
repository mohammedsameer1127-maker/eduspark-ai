"""
Ollama integration service.
Calls the local Ollama REST API to generate structured JSON insights
from classroom observation text.  Includes embedding-based retrieval
for large documents.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

import numpy as np
import requests

from core.config import (
    OLLAMA_BASE_URL,
    OLLAMA_GENERATE_URL,
    OLLAMA_EMBED_URL,
    OLLAMA_LLM_MODEL,
    OLLAMA_EMBED_MODEL,
    CHUNK_SIZE,
    CHUNK_OVERLAP,
    RAG_TOP_K,
)
from models.schemas import InsightResult

logger = logging.getLogger(__name__)

# ── Prompt template ────────────────────────────────────────────────────────────
ANALYSIS_PROMPT = """\
You are an expert AI assistant specializing in early-childhood and K-12 classroom observation analysis.

Analyze the teacher's observation and any uploaded materials below.

IMPORTANT RULES:
1. Determine whether the observation indicates:
   - "positive" — healthy learning progress, strong skills, or good behaviour
   - "issue"    — a learning difficulty, gap, or area needing support
2. Do NOT assume every observation is a problem. If the student is doing well, say so.
3. Base your analysis on the ACTUAL content provided. Do not invent facts.
4. Return ONLY a JSON object with no markdown, no commentary.

The JSON must have exactly one key "insights" containing an array of objects.
Each object must have exactly these keys:

{{
  "insights": [
    {{
      "observation_type": "positive or issue",
      "identified_issue": "describe what was observed — positive behaviour OR difficulty",
      "curriculum_topic": "relevant subject area",
      "age_group": "appropriate age group",
      "suggested_activity": "activity to reinforce the strength OR address the difficulty",
      "required_materials": ["item1", "item2"],
      "activity_duration": "estimated time"
    }}
  ]
}}

---

{context_block}

---

Return ONLY the JSON object.
"""


# ── Helpers ────────────────────────────────────────────────────────────────────

def _get_pulled_models() -> list[str]:
    """Return list of pulled model names from Ollama."""
    try:
        resp = requests.get(f"{OLLAMA_BASE_URL}/api/tags", timeout=5)
        if resp.status_code != 200:
            return []
        return [m.get("name", "") for m in resp.json().get("models", [])]
    except Exception:
        return []


def is_ollama_available() -> bool:
    """Check that llama3 is pulled and reachable."""
    models = _get_pulled_models()
    return any("llama3" in m for m in models)


def is_nomic_available() -> bool:
    """Check that nomic-embed-text:latest is pulled and reachable."""
    models = _get_pulled_models()
    return any("nomic-embed-text" in m for m in models)


# ── Embeddings + chunking ──────────────────────────────────────────────────────

def generate_embedding(text: str) -> list[float]:
    """Generate a text embedding using nomic-embed-text:latest."""
    resp = requests.post(
        OLLAMA_EMBED_URL,
        json={"model": OLLAMA_EMBED_MODEL, "prompt": text},
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json().get("embedding", [])


def chunk_text(text: str) -> list[str]:
    """Split text into overlapping chunks."""
    chunks: list[str] = []
    start = 0
    while start < len(text):
        end = start + CHUNK_SIZE
        chunks.append(text[start:end])
        start += CHUNK_SIZE - CHUNK_OVERLAP
    return chunks


def retrieve_relevant_chunks(query: str, chunks: list[str], top_k: int = RAG_TOP_K) -> list[str]:
    """
    Embed the query and each chunk with nomic-embed-text, then return the
    top-k most similar chunks by cosine similarity.
    """
    try:
        query_vec = np.array(generate_embedding(query), dtype=np.float32)
        scored: list[tuple[float, str]] = []
        for chunk in chunks:
            chunk_vec = np.array(generate_embedding(chunk), dtype=np.float32)
            dot = float(np.dot(query_vec, chunk_vec))
            norm = float(np.linalg.norm(query_vec) * np.linalg.norm(chunk_vec))
            sim = dot / norm if norm > 0 else 0.0
            scored.append((sim, chunk))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [text for _, text in scored[:top_k]]
    except Exception as exc:
        logger.warning("Embedding retrieval failed, using first %d chunks: %s", top_k, exc)
        return chunks[:top_k]


# ── Main generation ────────────────────────────────────────────────────────────

def generate_insights(
    text: str,
    teacher_text: str = "",
    document_text: str = "",
) -> list[InsightResult]:
    """
    Build a rich context block and send it to Ollama for analysis.

    Parameters
    ----------
    text : str
        Simple combined text (used when no separate teacher/document split).
    teacher_text : str
        The teacher's own observation (typed or transcribed).
    document_text : str
        Text extracted from uploaded documents (PDF, image, etc.).
    """
    # Build context block
    parts: list[str] = []

    if teacher_text:
        parts.append(f"Teacher Observation:\n\"\"\"\n{teacher_text}\n\"\"\"")

    if document_text:
        parts.append(f"Uploaded Document Content:\n\"\"\"\n{document_text}\n\"\"\"")

    # Fallback: if the caller only passed `text` with no split
    if not parts:
        parts.append(f"Observation:\n\"\"\"\n{text}\n\"\"\"")

    context_block = "\n\n".join(parts)
    prompt = ANALYSIS_PROMPT.replace("{context_block}", context_block)

    try:
        response = requests.post(
            OLLAMA_GENERATE_URL,
            json={
                "model": OLLAMA_LLM_MODEL,
                "prompt": prompt,
                "stream": False,
                "format": "json",
            },
            timeout=180,
        )
        response.raise_for_status()
        body: dict[str, Any] = response.json()
        raw_text: str = body.get("response", "")
        return _parse_insights(raw_text)

    except requests.RequestException as exc:
        logger.error("Ollama request failed: %s", exc)
        raise RuntimeError(f"Ollama request failed: {exc}") from exc


# ── Internal parsing ───────────────────────────────────────────────────────────

def _parse_insights(raw: str) -> list[InsightResult]:
    """
    Best-effort extraction of the JSON from the LLM output.
    """
    logger.info("Raw LLM output: %s", raw[:500])
    match = re.search(r"\{.*\}", raw, re.DOTALL)
    if match:
        raw = str(match.group(0))

    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("Could not parse LLM output as JSON, returning raw as issue")
        return [
            InsightResult(
                observation_type="issue",
                identified_issue=raw.strip()[:300],
                curriculum_topic="Unknown",
                age_group="Unknown",
                suggested_activity="Please rephrase the observation and try again.",
                required_materials=[],
                activity_duration="N/A",
            )
        ]

    if isinstance(data, dict):
        if "insights" in data and isinstance(data["insights"], list):
            data = data["insights"]
        else:
            data = [data]

    results: list[InsightResult] = []
    if not isinstance(data, list):
        data = []

    for item in data:
        if isinstance(item, str):
            results.append(InsightResult(
                observation_type="issue",
                identified_issue=str(item)[:300],
                curriculum_topic="General Observation",
                age_group="All Ages",
                suggested_activity="The model returned a textual response instead of structured analysis.",
                required_materials=[],
                activity_duration="N/A",
            ))
            continue
        if not isinstance(item, dict):
            logger.warning("Skipping non-dict insight item: %s", item)
            continue
        try:
            raw_materials = item.get("required_materials")
            materials: list[str] = raw_materials if isinstance(raw_materials, list) else []

            obs_type = str(item.get("observation_type", "issue")).lower().strip()
            if obs_type not in ("positive", "issue"):
                obs_type = "issue"

            results.append(InsightResult(
                observation_type=obs_type,
                identified_issue=str(item.get("identified_issue") or "Observation analyzed."),
                curriculum_topic=str(item.get("curriculum_topic") or "General Observation"),
                age_group=str(item.get("age_group") or "Unknown/Any"),
                suggested_activity=str(item.get("suggested_activity") or "No specific activity was suggested."),
                required_materials=materials,
                activity_duration=str(item.get("activity_duration") or "N/A"),
            ))
        except Exception as e:
            logger.warning("Skipping malformed insight item: %s. Error: %s", item, e)

    if not results:
        results.append(
            InsightResult(
                observation_type="issue",
                identified_issue="Analysis completed but could not be structured.",
                curriculum_topic="Unknown",
                age_group="Unknown",
                suggested_activity="Please rephrase the observation and try again.",
                required_materials=[],
                activity_duration="N/A",
            )
        )

    return results
