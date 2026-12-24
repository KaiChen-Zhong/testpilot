from difflib import SequenceMatcher
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

MIN_SCORE = 0.72
MIN_MARGIN = 0.09
MAX_CANDIDATES = 12

FINGERPRINT = r"""
element => {
    const norm = s => (s || '').trim().toLowerCase().replace(/\s+/g, ' ');
    const box = element.getBoundingClientRect();
    const parent = element.parentElement || document.body;
    const region = parent.closest(
        'section[aria-label], form[aria-label], main[aria-label], section, main'
    );
    let labelText = '';
    if (element.id) {
        const lbl = document.querySelector(`label[for="${CSS.escape(element.id)}"]`);
        if (lbl) labelText = norm(lbl.innerText);
    }
    if (!labelText) {
        const wrapping = element.closest('label');
        if (wrapping) labelText = norm(wrapping.innerText);
    }
    const rawName = (
        element.getAttribute('aria-label')
        || labelText
        || element.getAttribute('placeholder')
        || element.innerText
        || element.value
        || ''
    );
    const roleMap = {button: 'button', a: 'link', input: 'textbox', select: 'combobox'};
    const role = (
        element.getAttribute('role')
        || roleMap[element.tagName.toLowerCase()]
        || element.tagName.toLowerCase()
    );
    return {
        name: norm(rawName),
        label: labelText,
        placeholder: norm(element.getAttribute('placeholder')),
        tag: element.tagName.toLowerCase(),
        role: role,
        input_type: norm(element.getAttribute('type')),
        parent: parent.tagName.toLowerCase(),
        region: norm(region?.getAttribute('aria-label')),
        neighbors: [...parent.children].filter(e => e !== element).map(e => e.tagName).slice(0, 8),
        x: box.x, y: box.y,
        width: box.width, height: box.height,
        value: element.getAttribute('data-testid')
    };
}
"""


def capture(locator, target: Path) -> dict:
    fingerprint = locator.evaluate(FINGERPRINT)
    fingerprint["aria"] = locator.aria_snapshot(timeout=1500)
    locator.screenshot(path=str(target), animations="disabled", timeout=1500)
    fingerprint["image"] = target.name
    return fingerprint


def image_similarity(left: Path, right: Path) -> float:
    with Image.open(left) as left_image, Image.open(right) as right_image:
        a = left_image.convert("RGB").resize((64, 24))
        b = right_image.convert("RGB").resize((64, 24))
        return 1 - sum(ImageStat.Stat(ImageChops.difference(a, b)).mean) / (3 * 255)


def name_similarity(left: str, right: str) -> float:
    return SequenceMatcher(None, left, right).ratio()


def score_candidate(baseline: dict, candidate: dict, left: Path, right: Path) -> dict:
    name = name_similarity(baseline["name"], candidate["name"])
    aria = name_similarity(baseline["aria"], candidate["aria"])
    dom = sum(
        weight
        for key, weight in (("region", 0.64), ("parent", 0.16), ("tag", 0.10), ("neighbors", 0.10))
        if baseline[key] == candidate[key]
    )
    visual = image_similarity(left, right)
    location = max(
        0.0, 1 - (abs(baseline["x"] - candidate["x"]) + abs(baseline["y"] - candidate["y"])) / 500
    )
    score = 0.27 * name + 0.23 * aria + 0.27 * dom + 0.18 * visual + 0.05 * location
    return {
        **candidate,
        "score": round(score, 5),
        "channels": {
            "name": round(name, 4),
            "aria": round(aria, 4),
            "dom": dom,
            "pixels": round(visual, 4),
            "location": round(location, 4),
        },
    }


def choose(candidates: list[dict]) -> tuple[dict | None, str]:
    if not candidates:
        return None, "no_eligible_candidates"
    first, *rest = sorted(candidates, key=lambda item: (-item["score"], item["value"]))
    if first["score"] < MIN_SCORE:
        return None, "below_confidence_threshold"
    if rest and first["score"] - rest[0]["score"] < MIN_MARGIN:
        return None, "ambiguous_candidates"
    return first, "candidate_selected"
