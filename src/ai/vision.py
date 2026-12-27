from __future__ import annotations

import json
from typing import Any

from google import genai
from google.genai import types
from pydantic import BaseModel

from ai.model_selection import (
    GEMINI_MODEL_CANDIDATES,
    VISION_ATTEMPT_CEILING_MS,
    VISION_ATTEMPT_TIMEOUT_S,
    VISION_BUDGET_S,
    json_config,
    resolve_budget_s,
    try_model_candidates,
)
from core.pictures import BadPicture, clean_jpeg

# Above a 12 MP phone photo, so an ordinary one keeps every detail.
_MAX_SIDE = 4096


class VisionError(Exception):
    """The bag could not be read. The message is safe to show the user."""


class CoffeeData(BaseModel):
    """What the model must return for a bag photo."""

    roaster: str | None
    name: str | None
    origin: str | None
    process: str | None
    roast_level: str | None
    roast_date: str | None


def _build_prompt() -> str:
    """Build the extraction prompt for coffee bag image analysis."""
    return (
        "You are an expert barista. Analyze this coffee bag packaging and "
        "extract the specific details. "
        "The source text may be Hungarian or another non-English language. "
        "Always normalize extracted values to English in the JSON fields. "
        "Translate process/style terms to standard English coffee terms "
        "(for example, 'mosott' -> 'Washed', 'vilagos porkoles' -> 'Light')."
    )


def _parse_coffee_data_response(text: str) -> dict[str, Any] | None:
    """Parse and validate model JSON response into a stable dict payload."""
    try:
        payload = json.loads(text)
        model = CoffeeData.model_validate(payload)
        return model.model_dump()
    except Exception:
        return None


def analyze_coffee_bag(image: bytes) -> dict[str, Any]:
    """Read a coffee bag photo into normalised coffee metadata.

    Raises VisionError on failure. The error travels with the call rather
    than through module state: routes run on a thread pool, so a shared
    "last error" could hand one user's failure to another's scan.
    """
    # Decoding locally is the validation: a file that cannot be read never
    # costs a Gemini call.
    try:
        photo = clean_jpeg(image, _MAX_SIDE, quality=92)
    except BadPicture as exc:
        raise VisionError(f"Failed to read image: {exc}") from exc

    try:
        # The ceiling is not the budget -- the API rejects a deadline under
        # 10s. try_model_candidates enforces the real budget; this only stops
        # an abandoned attempt holding its connection indefinitely.
        client = genai.Client(
            http_options=types.HttpOptions(timeout=VISION_ATTEMPT_CEILING_MS)
        )
    except Exception as exc:  # no API key, most likely
        raise VisionError(f"The bag reader is not available: {exc}") from exc

    prompt = _build_prompt()
    parsed_payload: dict[str, Any] | None = None
    contents: list[types.ContentUnionDict] = [
        prompt,
        types.Part.from_bytes(data=photo, mime_type="image/jpeg"),
    ]

    def call_model(model_name: str) -> Any:
        return client.models.generate_content(
            model=model_name,
            contents=contents,
            config=json_config(model_name, CoffeeData, temperature=0.1),
        )

    def evaluate_response(response: Any) -> tuple[bool, str | None]:
        nonlocal parsed_payload

        text = getattr(response, "text", None)
        if text is None:
            return False, "empty response"

        parsed = _parse_coffee_data_response(text)
        if parsed is None:
            return False, "invalid JSON schema in response"

        parsed_payload = parsed
        return True, None

    _response, last_error = try_model_candidates(
        GEMINI_MODEL_CANDIDATES,
        call_model=call_model,
        evaluate_result=evaluate_response,
        # Reading a bag photo is legitimately slower than writing prose
        # about numbers that are already decided, and there is no
        # deterministic fallback for OCR -- failing fast here would just
        # mean the user retypes the bag by hand. Hence a wider budget than
        # the rationale call's, and a per-attempt cap wide enough for a
        # real reading (12.6-19.3s measured) rather than the prose call's.
        budget_s=resolve_budget_s(VISION_BUDGET_S, "WCDA_VISION_BUDGET_S"),
        attempt_timeout_s=VISION_ATTEMPT_TIMEOUT_S,
        # Deferred, not `finally`: an abandoned attempt still holds this client.
        on_all_done=client.close,
    )

    if parsed_payload is None:
        raise VisionError(last_error or "Unknown extraction error")
    return parsed_payload
