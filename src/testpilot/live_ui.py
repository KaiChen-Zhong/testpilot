"""Multi-strategy, persisted-baseline live HTTP browser replay and UI self-healing."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

import httpx
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright
from pydantic import BaseModel, ConfigDict, Field

from testpilot.baseline_store import BaselineRecord, BaselineStore, SelectorSpec
from testpilot.healing import (
    MAX_CANDIDATES,
    capture,
    choose,
    score_candidate,
)
from testpilot.model import ModelClient
from testpilot.storage import write_json

APP_ID = "order-checkout-web"
PAGE_KEY = "order-42"

CONTROL_KINDS: dict[str, str] = {
    "coupon_input": "textbox",
    "apply_coupon_btn": "button",
    "shipping_select": "combobox",
    "cancel_order_btn": "button",
}


class LiveManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    coupon_input: SelectorSpec = Field(
        default_factory=lambda: SelectorSpec(strategy="testid", value="coupon-input")
    )
    apply_coupon_btn: SelectorSpec = Field(
        default_factory=lambda: SelectorSpec(strategy="testid", value="apply-coupon")
    )
    shipping_select: SelectorSpec = Field(
        default_factory=lambda: SelectorSpec(strategy="testid", value="shipping-select")
    )
    cancel_order_btn: SelectorSpec = Field(
        default_factory=lambda: SelectorSpec(strategy="testid", value="cancel-order")
    )


class LiveRepair(BaseModel):
    schema_version: Literal[2] = 2
    release: str
    baseline_build: str
    changed_controls: dict[str, dict]
    before: LiveManifest
    after: LiveManifest


class LiveUIResult(BaseModel):
    release: str
    status: Literal["passed", "healed", "failed"]
    category: Literal["none", "script_issue", "product_defect", "environment_flake", "unknown"]
    reason: str
    healed_controls: dict[str, dict] = Field(default_factory=dict)
    evidence: list[dict] = Field(default_factory=list)
    candidates_by_control: dict[str, list[dict]] = Field(default_factory=dict)
    model_observations: dict[str, dict] = Field(default_factory=dict)
    repair: LiveRepair | None = None


def resolve_locator(page, spec: SelectorSpec):
    if spec.strategy == "testid":
        return page.get_by_test_id(spec.value)
    if spec.strategy == "role":
        return page.get_by_role(spec.role or "button", name=spec.value, exact=True)
    if spec.strategy == "label":
        return page.get_by_label(spec.value, exact=True)
    if spec.strategy == "placeholder":
        return page.get_by_placeholder(spec.value, exact=True)
    return page.locator(spec.value)


def _propose_selector(page, element, fingerprint: dict) -> SelectorSpec | None:
    """Derive the cleanest unique Playwright selector for a candidate (not restricted to testid)."""
    testid = fingerprint.get("value")
    if testid and re.fullmatch(r"[a-z][a-z0-9-]{1,63}", testid):
        spec = SelectorSpec(strategy="testid", value=testid)
        if resolve_locator(page, spec).count() == 1:
            return spec

    role = fingerprint.get("role")
    label = fingerprint.get("label")
    placeholder = fingerprint.get("placeholder")
    name = (
        element.evaluate("el => (el.getAttribute('aria-label') || el.innerText || '').trim()") or ""
    )

    if role in ("textbox", "combobox") and label:
        raw_label = element.evaluate(
            """el => {
                if (el.id) {
                    const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                    if (l) return l.innerText.trim();
                }
                const w = el.closest('label');
                return w ? w.innerText.trim() : '';
            }"""
        )
        if raw_label:
            spec = SelectorSpec(strategy="label", value=raw_label)
            if resolve_locator(page, spec).count() == 1:
                return spec

    if role == "textbox" and placeholder:
        raw_ph = element.get_attribute("placeholder") or ""
        if raw_ph:
            spec = SelectorSpec(strategy="placeholder", value=raw_ph)
            if resolve_locator(page, spec).count() == 1:
                return spec

    if role == "button" and name:
        spec = SelectorSpec(strategy="role", value=name, role="button")
        if resolve_locator(page, spec).count() == 1:
            return spec

    elem_id = element.get_attribute("id")
    if elem_id:
        spec = SelectorSpec(strategy="css", value=f"#{elem_id}")
        if resolve_locator(page, spec).count() == 1:
            return spec
    return None


def capture_green_baseline(
    base_url: str,
    store: BaselineStore,
    *,
    release: str = "v1_green",
    build_sha: str = "v1_green",
    manifest: LiveManifest | None = None,
) -> list[BaselineRecord]:
    """Visit a green build in real Chromium and persist every control's baseline to SQLite."""
    manifest = manifest or LiveManifest()
    records: list[BaselineRecord] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            context = browser.new_context(viewport={"width": 1100, "height": 720})
            page = context.new_page()
            page.goto(f"{base_url}/orders/42?release={release}", wait_until="domcontentloaded")
            for control_key in CONTROL_KINDS:
                spec: SelectorSpec = getattr(manifest, control_key)
                loc = resolve_locator(page, spec)
                if loc.count() != 1:
                    raise ValueError(
                        f"Green build baseline {control_key} expected 1 match, got {loc.count()}"
                    )
                fp_path = store.images_dir / f"_tmp_{control_key}.png"
                fp = capture(loc, fp_path)
                png_bytes = fp_path.read_bytes()
                fp_path.unlink(missing_ok=True)
                rec = store.save_baseline(
                    app_id=APP_ID,
                    page_key=PAGE_KEY,
                    control_key=control_key,
                    build_sha=build_sha,
                    selector=spec,
                    fingerprint=fp,
                    screenshot_bytes=png_bytes,
                )
                records.append(rec)
            context.close()
        finally:
            browser.close()
    return records


def _collect_candidates_for_control(page, control_key: str, directory: Path) -> list[dict]:
    role = CONTROL_KINDS[control_key]
    locator = page.get_by_role(role)
    if locator.count() > MAX_CANDIDATES:
        return []
    candidates: list[dict] = []
    for idx, el in enumerate(locator.all()):
        if not el.is_visible():
            continue
        shot = directory / f"cand-{control_key}-{idx}.png"
        fp = capture(el, shot)
        proposed = _propose_selector(page, el, fp)
        if proposed is None:
            continue
        fp["proposed_selector"] = proposed.model_dump()
        # Use unique tie-breaker string in value field for healing.choose()
        fp["value"] = f"{proposed.strategy}:{proposed.role or ''}:{proposed.value}"
        candidates.append(fp)
    return candidates


def _execute_live_flow(
    browser,
    base_url: str,
    release: str,
    manifest: LiveManifest,
    root: Path,
    label: str,
    *,
    inspect_missing: bool = False,
    reset_transient: bool = False,
) -> tuple[dict, dict[str, list[dict]]]:
    directory = root / label
    directory.mkdir(parents=True, exist_ok=True)
    httpx.post(
        f"{base_url}/api/orders/42/reset",
        params={"reset_transient": str(reset_transient).lower()},
        timeout=5.0,
    ).raise_for_status()

    context = browser.new_context(viewport={"width": 1100, "height": 720})
    page = context.new_page()
    page.set_default_timeout(2500)
    console: list[dict] = []
    responses: list[dict] = []
    page.on("console", lambda m: console.append({"type": m.type, "text": m.text}))
    page.on("pageerror", lambda e: console.append({"type": "pageerror", "text": str(e)}))
    page.on(
        "response",
        lambda r: responses.append({"url": r.url, "status": r.status, "method": r.request.method}),
    )

    evidence: dict = {
        "id": label,
        "release": release,
        "manifest": manifest.model_dump(),
        "console": console,
        "responses": responses,
        "missing_controls": [],
        "non_unique_controls": [],
    }
    raw_candidates: dict[str, list[dict]] = {}

    try:
        page.goto(f"{base_url}/orders/42?release={release}", wait_until="domcontentloaded")
        page.screenshot(path=str(directory / "before.png"))
        (directory / "aria.yml").write_text(page.locator("body").aria_snapshot(), encoding="utf-8")
        (directory / "dom.html").write_text(page.content(), encoding="utf-8")

        # Pre-check all controls in manifest
        for control_key in CONTROL_KINDS:
            spec: SelectorSpec = getattr(manifest, control_key)
            cnt = resolve_locator(page, spec).count()
            if cnt == 0:
                evidence["missing_controls"].append(control_key)
                if inspect_missing:
                    raw_candidates[control_key] = _collect_candidates_for_control(
                        page, control_key, directory
                    )
            elif cnt > 1:
                evidence["non_unique_controls"].append(control_key)

        if evidence["non_unique_controls"]:
            evidence["outcome"] = "locator_non_unique"
        elif evidence["missing_controls"]:
            evidence["outcome"] = "locator_missing"
        else:
            # Execute full end-to-end checkout flow: coupon -> shipping -> cancel
            try:
                resolve_locator(page, manifest.coupon_input).fill("SAVE10")
                with page.expect_response(
                    lambda r: "/api/orders/42/coupon" in r.url and r.request.method == "POST"
                ) as c_resp:
                    resolve_locator(page, manifest.apply_coupon_btn).click()
                if c_resp.value.status != 200:
                    evidence["outcome"] = "http_failure"
                    evidence["failed_step"] = "apply_coupon"
                else:
                    with page.expect_response(
                        lambda r: "/api/orders/42/shipping" in r.url and r.request.method == "POST"
                    ) as s_resp:
                        resolve_locator(page, manifest.shipping_select).select_option("express")
                    if s_resp.value.status != 200:
                        evidence["outcome"] = "http_failure"
                        evidence["failed_step"] = "shipping"
                    else:
                        with page.expect_response(
                            lambda r: (
                                "/api/orders/42/cancel" in r.url and r.request.method == "POST"
                            )
                        ) as k_resp:
                            resolve_locator(page, manifest.cancel_order_btn).click()
                        cancel_resp = k_resp.value
                        cancel_json = cancel_resp.json()
                        evidence["cancel_api"] = {
                            "status": cancel_resp.status,
                            "payload": cancel_json,
                        }
                        if cancel_resp.status in (429, 502, 503, 504):
                            evidence["outcome"] = "transient_http"
                        elif cancel_resp.status != 200:
                            evidence["outcome"] = "http_failure"
                        else:
                            try:
                                page.wait_for_function(
                                    "() => document.querySelector('#status').textContent"
                                    " === 'cancelled'",
                                    timeout=800,
                                )
                            except PlaywrightTimeout:
                                pass
                            ui_state = {
                                "status": page.locator("#status").text_content(),
                                "discount": page.locator("#discount").text_content(),
                                "shipping": page.locator("#shipping").text_content(),
                                "total": page.locator("#total").text_content(),
                            }
                            server_state = httpx.get(
                                f"{base_url}/api/orders/42", timeout=5.0
                            ).json()
                            evidence["ui_state"] = ui_state
                            evidence["server_state"] = server_state
                            ok = (
                                cancel_json == {"status": "cancelled", "code": "cancelled"}
                                and ui_state["status"] == "cancelled"
                                and ui_state["discount"] == "1000"
                                and ui_state["shipping"] == "express"
                                and ui_state["total"] == "11500"
                                and server_state["status"] == "cancelled"
                                and server_state["coupon"] == "SAVE10"
                                and server_state["shipping_method"] == "express"
                                and server_state["total_cents"] == 11500
                            )
                            evidence["outcome"] = "passed" if ok else "business_mismatch"
            except PlaywrightTimeout:
                evidence["outcome"] = "action_timeout"
        page.screenshot(path=str(directory / "after.png"))
        evidence["files"] = [str(p.relative_to(root)) for p in sorted(directory.iterdir())]
    finally:
        context.close()
    write_json(directory / "attempt.json", evidence)
    return evidence, raw_candidates


def run_live_ui(
    base_url: str,
    release: str,
    store: BaselineStore,
    root: Path,
    *,
    manifest: LiveManifest | None = None,
    heal: bool = True,
    model: ModelClient | None = None,
    vlm_weight: float = 0.14,
) -> LiveUIResult:
    """Replay live HTTP checkout app and heal missing controls from persisted SQLite baselines."""
    manifest = manifest or LiveManifest()
    root.mkdir(parents=True, exist_ok=True)
    evidence: list[dict] = []
    candidates_by_control: dict[str, list[dict]] = {}
    model_observations: dict[str, dict] = {}

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                initial, raw_by_ctrl = _execute_live_flow(
                    browser,
                    base_url,
                    release,
                    manifest,
                    root,
                    "initial",
                    inspect_missing=heal,
                    reset_transient=True,
                )
                evidence.append(initial)
                outcome = initial["outcome"]

                if outcome == "passed":
                    res = LiveUIResult(
                        release=release,
                        status="passed",
                        category="none",
                        reason="initial_pass",
                        evidence=evidence,
                    )
                elif outcome == "transient_http":
                    retry, _ = _execute_live_flow(
                        browser,
                        base_url,
                        release,
                        manifest,
                        root,
                        "retry",
                        inspect_missing=False,
                        reset_transient=False,
                    )
                    evidence.append(retry)
                    if retry["outcome"] == "passed":
                        res = LiveUIResult(
                            release=release,
                            status="passed",
                            category="environment_flake",
                            reason="transient_response_cleared",
                            evidence=evidence,
                        )
                    else:
                        res = LiveUIResult(
                            release=release,
                            status="failed",
                            category="unknown",
                            reason="retry_failed",
                            evidence=evidence,
                        )
                elif outcome == "business_mismatch":
                    res = LiveUIResult(
                        release=release,
                        status="failed",
                        category="product_defect",
                        reason="business_mismatch",
                        evidence=evidence,
                    )
                elif outcome == "locator_missing" and heal:
                    patched_fields = manifest.model_dump()
                    changed_controls: dict[str, dict] = {}
                    baseline_build = "unknown"
                    failure_reason: str | None = None

                    for control_key in initial["missing_controls"]:
                        baseline = store.get_latest(APP_ID, PAGE_KEY, control_key)
                        if baseline is None:
                            failure_reason = f"baseline_missing:{control_key}"
                            break
                        baseline_build = baseline.build_sha
                        raw = raw_by_ctrl.get(control_key, [])
                        scored = [
                            score_candidate(
                                baseline.fingerprint,
                                item,
                                Path(baseline.screenshot_path),
                                root / "initial" / item["image"],
                            )
                            for item in raw
                        ]
                        if model and scored:
                            try:
                                vote = model.vote(
                                    Path(baseline.screenshot_path),
                                    [root / "initial" / item["image"] for item in scored],
                                    scored,
                                )
                                model_observations[control_key] = vote.model_dump()
                                if vote.candidate is not None and 0 <= vote.candidate < len(scored):
                                    boost = round(vlm_weight * vote.confidence, 5)
                                    scored[vote.candidate]["score"] = min(
                                        1.0, round(scored[vote.candidate]["score"] + boost, 5)
                                    )
                                    scored[vote.candidate]["vlm_boost"] = boost
                            except ValueError:
                                model_observations[control_key] = {"visual_review": "unavailable"}

                        candidates_by_control[control_key] = scored
                        chosen, choose_reason = choose(scored)
                        if chosen is None:
                            failure_reason = f"{choose_reason}:{control_key}"
                            break
                        proposed_spec = SelectorSpec.model_validate(chosen["proposed_selector"])
                        patched_fields[control_key] = proposed_spec.model_dump()
                        changed_controls[control_key] = {
                            "before": getattr(manifest, control_key).model_dump(),
                            "after": proposed_spec.model_dump(),
                            "score": chosen["score"],
                            "channels": chosen["channels"],
                            "baseline_build": baseline.build_sha,
                        }

                    if failure_reason is not None:
                        res = LiveUIResult(
                            release=release,
                            status="failed",
                            category="script_issue",
                            reason=failure_reason,
                            evidence=evidence,
                            candidates_by_control=candidates_by_control,
                            model_observations=model_observations,
                        )
                    else:
                        patched_manifest = LiveManifest.model_validate(patched_fields)
                        verified, _ = _execute_live_flow(
                            browser,
                            base_url,
                            release,
                            patched_manifest,
                            root,
                            "verification",
                            inspect_missing=False,
                            reset_transient=False,
                        )
                        evidence.append(verified)
                        if verified["outcome"] == "passed":
                            repair = LiveRepair(
                                release=release,
                                baseline_build=baseline_build,
                                changed_controls=changed_controls,
                                before=manifest,
                                after=patched_manifest,
                            )
                            res = LiveUIResult(
                                release=release,
                                status="healed",
                                category="script_issue",
                                reason="repair_verified",
                                healed_controls=changed_controls,
                                evidence=evidence,
                                candidates_by_control=candidates_by_control,
                                model_observations=model_observations,
                                repair=repair,
                            )
                        elif verified["outcome"] == "business_mismatch":
                            res = LiveUIResult(
                                release=release,
                                status="failed",
                                category="product_defect",
                                reason="candidate_business_mismatch",
                                evidence=evidence,
                                candidates_by_control=candidates_by_control,
                                model_observations=model_observations,
                            )
                        else:
                            res = LiveUIResult(
                                release=release,
                                status="failed",
                                category="script_issue",
                                reason=f"verification_{verified['outcome']}",
                                evidence=evidence,
                                candidates_by_control=candidates_by_control,
                                model_observations=model_observations,
                            )
                else:
                    cat = (
                        "script_issue"
                        if outcome in ("locator_missing", "locator_non_unique")
                        else "unknown"
                    )
                    res = LiveUIResult(
                        release=release,
                        status="failed",
                        category=cat,
                        reason=outcome,
                        evidence=evidence,
                    )
            finally:
                browser.close()
    except PlaywrightError as exc:
        res = LiveUIResult(
            release=release,
            status="failed",
            category="unknown",
            reason=f"browser_error:{type(exc).__name__}",
            evidence=evidence,
        )

    write_json(root / "live-ui-result.json", res.model_dump(mode="json"))
    if res.repair:
        write_json(root / "live-repair.json", res.repair.model_dump(mode="json"))
    return res
