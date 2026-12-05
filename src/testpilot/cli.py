import argparse
import json
from pathlib import Path

import httpx

from testpilot.contracts import VARIANTS
from testpilot.github import publish_proposal
from testpilot.graph import plan, resume, start
from testpilot.model import ModelClient
from testpilot.storage import json_text
from testpilot.ui import load_manifest, run_ui


def read_requirement(path: Path):
    if path.stat().st_size > 32_768:
        raise ValueError("Requirement document exceeds 32 KiB")
    content = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        result = json.loads(content)
        if not isinstance(result, dict):
            raise ValueError("Requirement JSON must be an object")
        return result
    return content


def main() -> int:
    parser = argparse.ArgumentParser(prog="testpilot")
    parser.add_argument("--root", type=Path, default=Path(".testpilot") / "runs")
    commands = parser.add_subparsers(dest="command", required=True)
    planning = commands.add_parser("plan", help="Parse a requirement and generate mapped cases")
    planning.add_argument("requirement", type=Path)
    workflow = commands.add_parser("run", help="Run the five-stage workflow")
    workflow.add_argument("requirement", type=Path)
    workflow.add_argument("--review", action="store_true")
    workflow.add_argument("--variant", choices=VARIANTS, default="original")
    workflow.add_argument("--manifest", type=Path)
    continuation = commands.add_parser("resume", help="Resume a saved workflow")
    continuation.add_argument("run_id")
    continuation.add_argument("decision", choices=("approve", "reject"))
    browser = commands.add_parser("ui", help="Replay a demo browser release")
    browser.add_argument("variant", choices=VARIANTS)
    browser.add_argument("--out", type=Path, required=True)
    browser.add_argument("--manifest", type=Path)
    browser.add_argument("--no-heal", action="store_true")
    github = commands.add_parser("publish", help="Verify a locator proposal and open a draft PR")
    github.add_argument("proposal", type=Path)
    github.add_argument("--repo", required=True)
    github.add_argument("--base", default="main")
    args = parser.parse_args()
    try:
        model = ModelClient.from_env() if args.command != "publish" else None
        if args.command == "plan":
            result = plan(read_requirement(args.requirement), model)
        elif args.command == "run":
            manifest = load_manifest(args.manifest) if args.manifest else None
            result = start(
                args.root,
                read_requirement(args.requirement),
                args.variant,
                args.review,
                model,
                manifest,
            )
        elif args.command == "resume":
            result = resume(args.root, args.run_id, args.decision == "approve", model)
        elif args.command == "ui":
            manifest = load_manifest(args.manifest) if args.manifest else None
            result = run_ui(
                args.variant, args.out, manifest=manifest, heal=not args.no_heal, model=model
            ).model_dump(mode="json")
        else:
            result = publish_proposal(args.proposal, args.repo, args.base)
    except (ValueError, OSError, httpx.HTTPError) as exc:
        parser.exit(2, f"testpilot: {exc}\n")
    print(json_text(result), end="")
    return int(result.get("status") == "failed")
