"""
High-level AI orchestration service.

Multimodal pipeline:
  1. analyze_text        — text-only observation
  2. analyze_file        — single uploaded file
  3. analyze_files       — multiple files + optional teacher text
  4. analyze_observation — unified entry point (text + files + language)
"""

from __future__ import annotations

import logging
from pathlib import Path

from core.config import RAG_CHAR_THRESHOLD
from models.schemas import InsightResult
from services import (
    ollama_service,
    whisper_service,
    translation_service,
    ocr_service,
    pdf_service,
    vector_service,
)
from database.db import SessionLocal
from database.models import Observation
from utils.file_utils import detect_file_type
import json

logger = logging.getLogger(__name__)


# ── Text extraction per file type ──────────────────────────────────────────────

def _extract_text_from_file(file_path: Path) -> str:
    """Detect the file type and extract text accordingly."""
    file_type = detect_file_type(file_path.name)
    logger.info("Processing file '%s' (type=%s)", file_path.name, file_type)

    if file_type == "audio":
        return whisper_service.transcribe(file_path)
    elif file_type == "image":
        return ocr_service.extract_text_from_image(file_path)
    elif file_type == "pdf":
        return pdf_service.extract_text_from_pdf(file_path)
    elif file_type == "text":
        return file_path.read_text(encoding="utf-8", errors="replace")
    else:
        raise ValueError(
            f"Unsupported file type: {file_path.suffix}. "
            "Please upload an audio, image, PDF, or text file."
        )


# ── RAG: chunk + retrieve relevant context ─────────────────────────────────────

def _maybe_retrieve(query: str, document_text: str) -> str:
    """
    If document_text is large, chunk it and use FAISS to retrieve
    only the most relevant sections. Otherwise return the full text.
    """
    if len(document_text) <= RAG_CHAR_THRESHOLD:
        return document_text

    logger.info(
        "Document is %d chars (> %d threshold), running FAISS embedding retrieval.",
        len(document_text),
        RAG_CHAR_THRESHOLD,
    )
    retrieved = vector_service.get_relevant_context(query, document_text)
    logger.info("Retrieved text length: %d chars.", len(retrieved))
    return retrieved


# ── Translation helpers ────────────────────────────────────────────────────────

def _translate_input(text: str, language: str) -> str:
    """Translate user text to English for LLM reasoning."""
    if language and language != "en":
        logger.info("Translating input from '%s' to English …", language)
        return translation_service.translate_to_english(text, language)
    return text


def _translate_results(results: list[InsightResult], language: str) -> list[InsightResult]:
    """Translate insight text fields back to the user's language."""
    if language == "en":
        return results

    translated: list[InsightResult] = []
    for r in results:
        try:
            translated.append(InsightResult(
                observation_type=r.observation_type,
                identified_issue=translation_service.translate_from_english(r.identified_issue, language),
                curriculum_topic=translation_service.translate_from_english(r.curriculum_topic, language),
                age_group=r.age_group,
                suggested_activity=translation_service.translate_from_english(r.suggested_activity, language),
                required_materials=[
                    translation_service.translate_from_english(m, language) for m in r.required_materials
                ],
                activity_duration=r.activity_duration,
                extracted_text=r.extracted_text,
            ))
        except Exception as exc:
            logger.warning("Result translation failed, keeping English: %s", exc)
            translated.append(r)
    return translated


# ── Public API ─────────────────────────────────────────────────────────────────

def analyze_text(text: str, language: str = "en") -> list[InsightResult]:
    """Pipeline: text -> translate -> LLM -> translate back -> Save to DB."""
    english_text = _translate_input(text, language)
    results = ollama_service.generate_insights(text=english_text)
    final_results = _translate_results(results, language)
    
    # Save to database
    db = SessionLocal()
    try:
        # Generate embedding for the text and save to DB
        embedding_vector = ollama_service.generate_embedding(text)
        
        obs = Observation(
            language=language,
            original_text=text,
            ai_result=json.dumps([r.dict() for r in final_results]),
            embedding=json.dumps(embedding_vector)
        )
        db.add(obs)
        db.commit()
    except Exception as e:
        logger.error(f"Failed to save observation to DB: {e}")
    finally:
        db.close()
        
    return final_results


def analyze_file(file_path: Path, language: str = "en") -> list[InsightResult]:
    """Pipeline for a single file."""
    text = _extract_text_from_file(file_path)

    if not text or not text.strip():
        raise ValueError(
            "Could not extract any text from the uploaded file. "
            "Please try a different file or enter your observation as text."
        )

    return analyze_text(text, language)


def analyze_observation(
    teacher_text: str = "",
    file_paths: list[Path] | None = None,
    language: str = "en",
) -> list[InsightResult]:
    """
    Unified multimodal pipeline.

    1. Extract text from every uploaded file.
    2. Combine into a document context.
    3. If the document is large, use RAG to retrieve relevant sections.
    4. Translate teacher text to English if needed.
    5. Send (teacher_text + document_text) to LLM.
    6. Translate results back to user language.
    """
    # ── Step 1: extract text from files ──
    doc_sections: list[str] = []
    if file_paths:
        for path in file_paths:
            try:
                file_type = detect_file_type(path.name)
                extracted = _extract_text_from_file(path)
                if extracted and extracted.strip():
                    label = {
                        "audio": "Audio Transcript",
                        "image": "Image Analysis",
                        "pdf": "PDF Content",
                        "text": "Text File",
                    }.get(file_type, "File Content")
                    doc_sections.append(f"[{label} — {path.name}]\n{extracted.strip()}")
            except Exception as exc:
                logger.warning("Failed to process file '%s': %s", path.name, exc)

    document_text = "\n\n---\n\n".join(doc_sections) if doc_sections else ""

    # ── Step 2: translate teacher text to English ──
    english_teacher = _translate_input(teacher_text, language) if teacher_text else ""

    # ── Step 3: nothing to analyse? ──
    if not english_teacher.strip() and not document_text.strip():
        raise ValueError("No observation text or extractable file content provided.")

    # ── Step 4: RAG for large documents ──
    query_for_rag = english_teacher or "classroom observation"
    document_context = _maybe_retrieve(query_for_rag, document_text) if document_text else ""

    logger.info(
        "Pipeline: teacher_text=%d chars, document_context=%d chars, lang=%s",
        len(english_teacher), len(document_context), language,
    )

    # ── Step 5: generate insights ──
    results = ollama_service.generate_insights(
        text="",
        teacher_text=english_teacher,
        document_text=document_context,
    )

    # ── Step 6: translate results back ──
    final_results = _translate_results(results, language)

    # ── Step 7: Save to database ──
    db = SessionLocal()
    try:
        # Determine transcribed text if there was audio
        transcribed_text = ""
        for sec in doc_sections:
            if "Audio Transcript" in sec:
                transcribed_text += sec + "\n"
        
        doc_text = "\n\n".join(doc_sections).strip()
        if final_results and doc_text:
            final_results[0].extracted_text = doc_text

        obs = Observation(
            language=language,
            original_text=teacher_text,
            transcribed_text=transcribed_text.strip() if transcribed_text else None,
            document_context=document_context,
            ai_result=json.dumps([r.dict() for r in final_results])
        )
        
        # Calculate embedding of the entire document context
        full_text = f"{teacher_text}\n{document_context}".strip()
        if full_text:
            try:
                embedding_vector = ollama_service.generate_embedding(full_text)
                obs.embedding = json.dumps(embedding_vector)
            except Exception as e:
                logger.error(f"Failed to generate embedding for storage: {e}")

        db.add(obs)
        db.commit()
    except Exception as e:
        logger.error(f"Failed to save multimodal observation to DB: {e}")
    finally:
        db.close()

    return final_results

def analyze_files(file_paths: list[Path], language: str = "en") -> list[InsightResult]:
    """Backward-compatible multi-file entry point."""
    return analyze_observation(teacher_text="", file_paths=file_paths, language=language)
