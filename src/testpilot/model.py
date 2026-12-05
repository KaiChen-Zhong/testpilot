import base64
import json
import os
from pathlib import Path

import httpx
from pydantic import BaseModel, ConfigDict, Field

from testpilot.contracts import Contract


class TriageReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    category: str = Field(pattern=r"^(product_defect|script_issue|environment_flake|unknown)$")
    evidence_ids: list[str] = Field(min_length=1, max_length=12)
    reason: str = Field(min_length=1, max_length=300)


class VisualVote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    candidate: int | None = Field(default=None, ge=0, le=11)


class ModelClient:
    def __init__(self, endpoint: str, model: str, key: str | None):
        self.url = endpoint.rstrip("/") + "/chat/completions"
        self.model = model
        self.key = key

    @classmethod
    def from_env(cls):
        endpoint = os.environ.get("TESTPILOT_MODEL_BASE_URL")
        model = os.environ.get("TESTPILOT_MODEL_NAME")
        if bool(endpoint) != bool(model):
            raise ValueError("Set both TESTPILOT_MODEL_BASE_URL and TESTPILOT_MODEL_NAME")
        return cls(endpoint, model, os.environ.get("TESTPILOT_MODEL_API_KEY")) if endpoint else None

    def complete(self, schema, instruction: str, payload: dict, images: list[Path] = ()):
        prompt = instruction + "\nRespond with a JSON object matching this schema:\n"
        content = [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]
        for path in images:
            encoded = base64.b64encode(path.read_bytes()).decode()
            content.append(
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:image/png;base64,{encoded}",
                    },
                }
            )
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        try:
            response = httpx.post(
                self.url,
                headers=headers,
                json={
                    "model": self.model,
                    "messages": [
                        {
                            "role": "system",
                            "content": prompt + json.dumps(schema.model_json_schema()),
                        },
                        {"role": "user", "content": content if images else content[0]["text"]},
                    ],
                    "response_format": {"type": "json_object"},
                },
                timeout=30,
            )
            response.raise_for_status()
            return schema.model_validate_json(response.json()["choices"][0]["message"]["content"])
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
            raise ValueError(
                "Model request failed or returned an invalid structured result"
            ) from None

    def parse(self, requirement: str) -> Contract:
        return self.complete(
            Contract,
            "Extract the explicit order requirements. Do not fill gaps or infer a business rule.",
            {"requirement": requirement},
        )

    def triage(self, evidence: dict) -> TriageReview:
        return self.complete(
            TriageReview,
            "Classify the QA failure. Cite evidence IDs. Use unknown for weak evidence.",
            evidence,
        )

    def vote(self, baseline: Path, candidates: list[Path], details: list[dict]) -> int | None:
        return self.complete(
            VisualVote,
            "Image 1 is the original UI control. Following images start at candidate index 0. "
            "Identify the same control from the screenshots and metadata, or return null.",
            {"candidates": details},
            [baseline, *candidates],
        ).candidate
