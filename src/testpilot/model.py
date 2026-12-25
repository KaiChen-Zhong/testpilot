"""OpenAI-compatible LLM & VLM client with schema retries and token/cost telemetry."""

from __future__ import annotations

import base64
import json
import os
import time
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
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    reason: str = Field(default="", max_length=300)


class GeneratedTestPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    test_code: str = Field(min_length=20)
    rationale: str = Field(default="", max_length=500)


class ReflectionDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    classification: str = Field(
        pattern=r"^(test_code_error|coverage_gap|suspected_product_bug|converged)$"
    )
    reason: str = Field(min_length=1, max_length=400)
    additional_test_code: str = Field(default="")


class ModelClient:
    def __init__(
        self,
        endpoint: str,
        model: str,
        key: str | None,
        *,
        vlm_model: str | None = None,
        max_schema_retries: int = 1,
    ):
        self.url = endpoint.rstrip("/") + "/chat/completions"
        self.model = model
        self.vlm_model = vlm_model or model
        self.key = key
        self.max_schema_retries = max_schema_retries
        self.telemetry: dict = {
            "calls": 0,
            "schema_retries": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "reasoning_tokens": 0,
            "image_tokens": 0,
            "total_tokens": 0,
            "total_latency_ms": 0.0,
            "estimated_cost_usd": 0.0,
            "model": model,
            "vlm_model": self.vlm_model,
        }

    @classmethod
    def from_env(cls):
        endpoint = os.environ.get("TESTPILOT_MODEL_BASE_URL")
        model = os.environ.get("TESTPILOT_MODEL_NAME")
        if bool(endpoint) != bool(model):
            raise ValueError("Set both TESTPILOT_MODEL_BASE_URL and TESTPILOT_MODEL_NAME")
        if not endpoint:
            return None
        return cls(
            endpoint,
            model,
            os.environ.get("TESTPILOT_MODEL_API_KEY"),
            vlm_model=os.environ.get("TESTPILOT_VLM_MODEL_NAME"),
        )

    def snapshot_telemetry(self) -> dict:
        return dict(self.telemetry)

    def _record_usage(self, data: dict, elapsed_ms: float) -> None:
        usage = data.get("usage") or {}
        prompt_t = int(usage.get("prompt_tokens", 0) or 0)
        comp_t = int(usage.get("completion_tokens", 0) or 0)
        total_t = int(usage.get("total_tokens", prompt_t + comp_t) or (prompt_t + comp_t))
        prompt_details = usage.get("prompt_tokens_details") or {}
        comp_details = usage.get("completion_tokens_details") or {}
        reasoning_t = int(comp_details.get("reasoning_tokens", 0) or 0)
        image_t = int(prompt_details.get("image_tokens", 0) or 0)
        self.telemetry["calls"] += 1
        self.telemetry["prompt_tokens"] += prompt_t
        self.telemetry["completion_tokens"] += comp_t
        self.telemetry["reasoning_tokens"] += reasoning_t
        self.telemetry["image_tokens"] += image_t
        self.telemetry["total_tokens"] += total_t
        self.telemetry["total_latency_ms"] = round(
            self.telemetry["total_latency_ms"] + elapsed_ms, 3
        )
        # Reference cost estimation ($0.15/1M input, $0.60/1M output)
        cost = (prompt_t * 0.15 + comp_t * 0.60) / 1_000_000.0
        self.telemetry["estimated_cost_usd"] = round(self.telemetry["estimated_cost_usd"] + cost, 6)

    def complete(
        self,
        schema,
        instruction: str,
        payload: dict,
        images: list[Path] = (),
        *,
        use_vlm: bool = False,
    ):
        prompt = instruction + "\nRespond with a JSON object matching this schema:\n"
        content = [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]
        for path in images:
            encoded = base64.b64encode(path.read_bytes()).decode()
            content.append(
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{encoded}"},
                }
            )
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        messages: list[dict] = [
            {
                "role": "system",
                "content": prompt + json.dumps(schema.model_json_schema()),
            },
            {"role": "user", "content": content if images else content[0]["text"]},
        ]
        chosen_model = self.vlm_model if use_vlm else self.model

        last_err: Exception | None = None
        for attempt in range(self.max_schema_retries + 1):
            started = time.monotonic()
            try:
                response = httpx.post(
                    self.url,
                    headers=headers,
                    json={
                        "model": chosen_model,
                        "messages": messages,
                        "response_format": {"type": "json_object"},
                    },
                    timeout=180,
                )
                response.raise_for_status()
                body = response.json()
                self._record_usage(body, (time.monotonic() - started) * 1000.0)
                raw_content = (body["choices"][0]["message"].get("content") or "").strip()
                if raw_content.startswith("```"):
                    lines = raw_content.splitlines()
                    if lines and lines[0].startswith("```"):
                        lines = lines[1:]
                    if lines and lines[-1].strip() == "```":
                        lines = lines[:-1]
                    raw_content = "\n".join(lines).strip()
                return schema.model_validate_json(raw_content)
            except httpx.HTTPError as exc:
                last_err = exc
                break
            except (ValueError, KeyError, IndexError, TypeError) as exc:
                last_err = exc
                if attempt < self.max_schema_retries:
                    self.telemetry["schema_retries"] += 1
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                f"Previous response failed JSON schema validation: {exc}. "
                                "Return only valid JSON matching the exact schema."
                            ),
                        }
                    )
                    continue
                break
        raise ValueError(
            "Model request failed or returned an invalid structured result"
        ) from last_err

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

    def vote(self, baseline: Path, candidates: list[Path], details: list[dict]) -> VisualVote:
        return self.complete(
            VisualVote,
            "Image 1 is the persisted green-build baseline UI control. Following images start at "
            "candidate index 0. Identify the semantically equivalent UI control after release "
            "redesign, or return candidate=null if none match.",
            {"candidates": details},
            [baseline, *candidates],
            use_vlm=True,
        )

    def generate_code_tests(self, module_spec: dict, source_code: str) -> GeneratedTestPlan:
        mod_name = module_spec.get("module_name", "")
        return self.complete(
            GeneratedTestPlan,
            f"Generate a standalone pytest test file importing directly from `{mod_name}` "
            "covering equivalence classes, numeric/string boundaries, state transitions, "
            "and exception paths. Every test_* function must have meaningful assertions or "
            "pytest.raises. Never use skip/xfail, assert True, subprocess, network, or "
            "file writes.",
            {"spec": module_spec, "source": source_code[:14000]},
        )

    def reflect_on_tests(
        self,
        source_code: str,
        current_tests: str,
        failures: list[dict],
        uncovered_branches: list[dict],
        spec_clauses: list[str],
    ) -> ReflectionDecision:
        return self.complete(
            ReflectionDecision,
            "Analyze pytest failures and uncovered branches. If a failure violates an explicit "
            "spec clause, classify as suspected_product_bug and DO NOT weaken assertions. "
            "Otherwise: if there are test_code_error failures, return the FULL corrected test "
            "file preserving all previously passing test_* functions; if all tests pass and "
            "uncovered_branches remain, return new test_* functions (with distinct names) that "
            "specifically cover those missing branches and kill boundary mutants. Never use "
            "pytest.mark.skip/xfail, assert True, or delete passing tests.",
            {
                "source": source_code[:12000],
                "current_tests": current_tests[:10000],
                "failures": failures,
                "uncovered_branches": uncovered_branches,
                "spec_clauses": spec_clauses,
            },
        )
