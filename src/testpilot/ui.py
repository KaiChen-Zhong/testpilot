import re
from pathlib import Path
from typing import Literal

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from testpilot.contracts import Variant
from testpilot.demo import API, URL, OrderFixture
from testpilot.healing import (
    MAX_CANDIDATES,
    MIN_MARGIN,
    MIN_SCORE,
    capture,
    choose,
    score_candidate,
)
from testpilot.storage import write_json

MANIFEST_PATH = "examples/locators.json"
DEFAULT_EXPECTED = {"status": "cancelled", "code": "cancelled"}
Classification = Literal["none", "script_issue", "product_defect", "environment_flake", "unknown"]


class Locator(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    value: str = Field(default="cancel-order", pattern=r"^[a-z][a-z0-9-]{1,63}$")


class Manifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    cancel_order: Locator = Field(default_factory=Locator)


class Repair(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    path: Literal["examples/locators.json"] = MANIFEST_PATH
    variant: Variant
    before: Manifest
    after: Manifest


class UIResult(BaseModel):
    status: Literal["passed", "healed", "failed"]
    category: Classification
    reason: str
    evidence: list[dict]
    candidates: list[dict] = Field(default_factory=list)
    model_observation: dict | None = None
    thresholds: dict = Field(default_factory=lambda: {"score": MIN_SCORE, "margin": MIN_MARGIN})
    repair: Repair | None = None


def load_manifest(path: Path) -> Manifest:
    return Manifest.model_validate_json(path.read_text(encoding="utf-8"))


def matching(page, value: str):
    return page.get_by_test_id(value)


def run_attempt(
    browser,
    fixture,
    root: Path,
    label: str,
    value: str,
    expected: dict,
    *,
    transient=False,
    inspect=False,
) -> tuple[dict, list[dict]]:
    directory = root / label
    directory.mkdir(parents=True, exist_ok=True)
    fixture.reset()
    context = browser.new_context(viewport={"width": 1000, "height": 650}, service_workers="block")
    context.route("**/*", lambda route: fixture.route(route, transient=transient))
    page = context.new_page()
    page.set_default_timeout(1800)
    console = []
    responses = []
    page.on("console", lambda message: console.append({"type": message.type, "text": message.text}))
    page.on("pageerror", lambda error: console.append({"type": "pageerror", "text": str(error)}))
    page.on(
        "response",
        lambda response: responses.append(
            {"url": response.url, "status": response.status, "method": response.request.method}
        ),
    )
    evidence = {"id": label, "locator": value, "console": console, "responses": responses}
    candidates = []
    try:
        page.goto(URL, wait_until="domcontentloaded")
        page.screenshot(path=str(directory / "before.png"))
        (directory / "aria.yml").write_text(page.locator("body").aria_snapshot(), encoding="utf-8")
        (directory / "dom.html").write_text(page.content(), encoding="utf-8")
        locator = matching(page, value)
        count = locator.count()
        if count == 0:
            evidence["outcome"] = "locator_missing"
            if inspect:
                buttons = page.get_by_role("button")
                if buttons.count() > MAX_CANDIDATES:
                    evidence["candidate_limit_exceeded"] = True
                else:
                    for index, button in enumerate(buttons.all()):
                        key = button.get_attribute("data-testid")
                        if key and re.fullmatch(r"[a-z][a-z0-9-]{1,63}", key):
                            if matching(page, key).count() == 1 and button.is_visible():
                                candidates.append(
                                    capture(button, directory / f"candidate-{index}.png")
                                )
        elif count > 1:
            evidence["outcome"] = "locator_non_unique"
        else:
            try:
                with page.expect_response(
                    lambda response: response.url == API and response.request.method == "POST"
                ) as response_info:
                    locator.click()
                response = response_info.value
                payload = response.json()
                evidence["api"] = {"status": response.status, "payload": payload}
                if response.status in (429, 502, 503, 504):
                    evidence["outcome"] = "transient_http"
                elif response.status != 200:
                    evidence["outcome"] = "http_failure"
                else:
                    try:
                        page.wait_for_function(
                            "status => document.querySelector('#status').textContent === status",
                            arg=expected["status"],
                            timeout=650,
                        )
                    except PlaywrightTimeout:
                        pass
                    ui_state = page.locator("#status").text_content()
                    evidence.update(
                        ui_state=ui_state, server_state=fixture.orders[42], expected=expected
                    )
                    passed = (
                        payload == expected and ui_state == fixture.orders[42] == expected["status"]
                    )
                    evidence["outcome"] = "passed" if passed else "business_mismatch"
            except PlaywrightTimeout:
                evidence["outcome"] = "action_timeout"
        page.screenshot(path=str(directory / "after.png"))
        evidence["files"] = [str(path.relative_to(root)) for path in sorted(directory.iterdir())]
    finally:
        context.close()
    write_json(directory / "attempt.json", evidence)
    return evidence, candidates


def fingerprint_original(browser, root: Path, value: str) -> dict | None:
    fixture = OrderFixture("original")
    context = browser.new_context(viewport={"width": 1000, "height": 650}, service_workers="block")
    context.route("**/*", fixture.route)
    try:
        page = context.new_page()
        page.goto(URL, wait_until="domcontentloaded")
        locator = matching(page, value)
        if locator.count() != 1:
            return None
        result = capture(locator, root / "baseline.png")
        write_json(root / "baseline.json", result)
        return result
    finally:
        context.close()


def replay_candidates(browser, fixture, root, manifest, expected, raw, model):
    baseline = fingerprint_original(browser, root, manifest.cancel_order.value)
    if baseline is None:
        return [], None, "baseline_unavailable", None
    scored = [
        score_candidate(baseline, item, root / "baseline.png", root / "initial" / item["image"])
        for item in raw
    ]
    observation = None
    if model and scored:
        try:
            raw_vote = model.vote(
                root / "baseline.png", [root / "initial" / item["image"] for item in scored], scored
            )
            vote_idx = raw_vote.candidate if hasattr(raw_vote, "candidate") else raw_vote
            observation = {
                "visual_candidate": vote_idx,
                "confidence": getattr(raw_vote, "confidence", None),
                "reason": getattr(raw_vote, "reason", None),
            }
            if vote_idx is not None and 0 <= vote_idx < len(scored):
                scored[vote_idx]["score"] = min(1.0, round(scored[vote_idx]["score"] + 0.03, 5))
        except ValueError:
            observation = {"visual_review": "unavailable"}
    candidate, reason = choose(scored)
    if candidate is None:
        return scored, None, reason, observation
    verified, _ = run_attempt(browser, fixture, root, "verification", candidate["value"], expected)
    return scored, verified, reason, observation


def replay(browser, fixture, root, manifest, expected, heal, model) -> UIResult:
    value = manifest.cancel_order.value
    initial, raw = run_attempt(
        browser,
        fixture,
        root,
        "initial",
        value,
        expected,
        transient=fixture.variant == "transient",
        inspect=heal,
    )
    evidence = [initial]
    outcome = initial["outcome"]
    if outcome == "passed":
        return UIResult(status="passed", category="none", reason="initial_pass", evidence=evidence)
    if outcome == "transient_http":
        retry, _ = run_attempt(browser, fixture, root, "retry", value, expected)
        evidence.append(retry)
        if retry["outcome"] == "passed":
            return UIResult(
                status="passed",
                category="environment_flake",
                reason="transient_response_cleared",
                evidence=evidence,
            )
        return UIResult(
            status="failed", category="unknown", reason="retry_failed", evidence=evidence
        )
    if outcome == "business_mismatch":
        return UIResult(
            status="failed", category="product_defect", reason=outcome, evidence=evidence
        )
    if outcome == "locator_missing" and heal:
        scored, verified, reason, observation = replay_candidates(
            browser,
            fixture,
            root,
            manifest,
            expected,
            raw,
            model,
        )
        if verified is not None:
            evidence.append(verified)
            if verified["outcome"] == "passed":
                repair = Repair(
                    variant=fixture.variant,
                    before=manifest,
                    after=Manifest(
                        cancel_order=Locator(value=verified["locator"]),
                    ),
                )
                return UIResult(
                    status="healed",
                    category="script_issue",
                    reason="repair_verified",
                    evidence=evidence,
                    candidates=scored,
                    repair=repair,
                    model_observation=observation,
                )
            if verified["outcome"] == "business_mismatch":
                return UIResult(
                    status="failed",
                    category="product_defect",
                    reason="candidate_business_mismatch",
                    evidence=evidence,
                    candidates=scored,
                    model_observation=observation,
                )
            reason = "verification_failed"
        return UIResult(
            status="failed",
            category="script_issue",
            reason=reason,
            evidence=evidence,
            candidates=scored,
            model_observation=observation,
        )
    category = "script_issue" if outcome in ("locator_missing", "locator_non_unique") else "unknown"
    return UIResult(status="failed", category=category, reason=outcome, evidence=evidence)


def run_ui(
    variant: str, root: Path, *, expected=None, manifest=None, heal=True, model=None
) -> UIResult:
    variant = TypeAdapter(Variant).validate_python(variant)
    root.mkdir(parents=True, exist_ok=True)
    (root / "repair.json").unlink(missing_ok=True)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                result = replay(
                    browser,
                    OrderFixture(variant),
                    root,
                    manifest or Manifest(),
                    expected or DEFAULT_EXPECTED,
                    heal,
                    model,
                )
            finally:
                browser.close()
    except PlaywrightError as exc:
        result = UIResult(
            status="failed",
            category="unknown",
            reason="browser_execution_error",
            evidence=[{"id": "browser", "error": type(exc).__name__}],
        )
    if model and result.category != "none":
        try:
            verified_ids = {row["id"] for row in result.evidence}
            review = model.triage(
                {
                    "rule_category": result.category,
                    "reason": result.reason,
                    "attempts": result.evidence,
                }
            )
            if set(review.evidence_ids) <= verified_ids:
                result.model_observation = {
                    **(result.model_observation or {}),
                    "triage": review.model_dump(),
                    "agrees_with_rule": review.category == result.category,
                }
        except ValueError:
            result.model_observation = {
                **(result.model_observation or {}),
                "triage": "unavailable",
            }
    write_json(root / "ui-result.json", result.model_dump(mode="json"))
    if result.repair:
        write_json(root / "repair.json", result.repair.model_dump(mode="json"))
    return result
