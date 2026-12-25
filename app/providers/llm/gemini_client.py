"""Optional multimodal Gemini REST client for structured JSON vision analysis."""
from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import httpx


class GeminiVisionClient:
    """Thin REST client using the Gemini generateContent API with JSON response mode."""

    def __init__(self, api_key: str, model: str = "gemini-2.5-flash") -> None:
        self.api_key = api_key
        self.model = model
        self.endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def generate_json_from_images(
        self,
        prompt: str,
        image_paths: list[Path],
        temperature: float = 0.2,
    ) -> dict[str, Any]:
        parts: list[dict[str, Any]] = [{"text": prompt}]
        for img_path in image_paths:
            raw = img_path.read_bytes()
            suffix = img_path.suffix.lower()
            mime = "image/png" if suffix == ".png" else ("image/webp" if suffix == ".webp" else "image/jpeg")
            parts.append(
                {
                    "inline_data": {
                        "mime_type": mime,
                        "data": base64.b64encode(raw).decode("ascii"),
                    }
                }
            )

        payload = {
            "contents": [{"parts": parts}],
            "generationConfig": {
                "temperature": temperature,
                "responseMimeType": "application/json",
            },
        }
        with httpx.Client(timeout=60.0) as client:
            resp = client.post(self.endpoint, params={"key": self.api_key}, json=payload)
            resp.raise_for_status()
            body = resp.json()

        text = (
            body.get("candidates", [{}])[0]
            .get("content", {})
            .get("parts", [{}])[0]
            .get("text", "{}")
        )
        return json.loads(text)
