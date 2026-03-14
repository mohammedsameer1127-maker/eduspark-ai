"""
Whisper speech-to-text service.
Loads the model lazily on first use to avoid blocking startup.
"""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

# Lazy singleton — loaded once, reused thereafter
_whisper_model = None
_model_load_error: str | None = None


def _get_model():
    """Load (or return cached) whisper model."""
    global _whisper_model, _model_load_error

    if _whisper_model is not None:
        return _whisper_model

    if _model_load_error is not None:
        raise RuntimeError(_model_load_error)

    try:
        import whisper
        from core.config import WHISPER_MODEL_SIZE

        logger.info("Loading Whisper model '%s' …", WHISPER_MODEL_SIZE)
        _whisper_model = whisper.load_model(WHISPER_MODEL_SIZE)
        logger.info("Whisper model loaded successfully.")
        return _whisper_model
    except Exception as exc:
        _model_load_error = str(exc)
        logger.error("Failed to load Whisper: %s", exc)
        raise


def is_whisper_available() -> bool:
    """Check whether whisper package and ffmpeg are both available."""
    try:
        import whisper  # noqa
        # Also verify ffmpeg is on PATH (required by whisper for audio decoding)
        import subprocess
        result = subprocess.run(
            ["ffmpeg", "-version"],
            capture_output=True,
            timeout=5,
        )
        return result.returncode == 0
    except Exception:
        return False


def transcribe(audio_path: str | Path) -> str:
    """
    Transcribe an audio file and return the text.
    Uses fp16=False to avoid half-precision errors on CPU.
    """
    model = _get_model()
    logger.info("Transcribing %s …", audio_path)
    try:
        # fp16=False is required when running on CPU (no CUDA)
        result = model.transcribe(str(audio_path), fp16=False)
    except Exception as exc:
        # Provide a clear error message for missing ffmpeg
        if "ffmpeg" in str(exc).lower() or "No such file" in str(exc):
            raise RuntimeError(
                "ffmpeg is not installed or not on PATH. "
                "Install it from https://ffmpeg.org/download.html and add it to your PATH."
            ) from exc
        raise
    text: str = result.get("text", "").strip()
    if not text:
        raise ValueError(
            "Whisper could not extract any speech from the audio file. "
            "Please check the file is a valid audio recording with audible speech."
        )
    logger.info("Transcription complete (%d chars).", len(text))
    return text
