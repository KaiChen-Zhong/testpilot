import argparse
import json
from pathlib import Path
from uuid import UUID

import httpx
import uvicorn

from testpilot.baseline_store import BaselineStore
from testpilot.code_agent import resume_code_run, start_code_run
from testpilot.contracts import VARIANTS
from testpilot.github import publish_proposal
from testpilot.graph import plan, resume, run_path, start
from testpilot.live_ui import capture_green_baseline, run_live_ui
from testpilot.model import ModelClient
from testpilot.server import create_server
from testpilot.storage import json_text
from testpilot.ui import load_manifest, run_ui
from testpilot.webapp import LIVE_RELEASES, create_demo_app, live_demo_server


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


def _is_code_run(base: Path, run_id: str) -> bool:
    report_path = run_path(base, str(UUID(run_id))) / "report.json"
    if report_path.is_file():
        data = json.loads(report_path.read_text(encoding="utf-8"))
        return data.get("kind") == "code_agent"
    return False


def main() -> int:
    parser = argparse.ArgumentParser(prog="testpilot")
    parser.add_argument("--root", type=Path, default=Path(".testpilot") / "runs")
    commands = parser.add_subparsers(dest="command", required=True)

    planning = commands.add_parser("plan", help="Parse a requirement and generate mapped cases")
    planning.add_argument("requirement", type=Path)

    workflow = commands.add_parser("run", help="Run the five-stage order workflow")
    workflow.add_argument("requirement", type=Path)
    workflow.add_argument("--review", action="store_true")
    workflow.add_argument("--variant", choices=VARIANTS, default="original")
    workflow.add_argument("--manifest", type=Path)

    code_cmd = commands.add_parser(
        "code-run", help="Run Tree-sitter AST + LangGraph reflection loop on any Python module"
    )
    code_cmd.add_argument("target_file", type=Path)
    code_cmd.add_argument("--module-name")
    code_cmd.add_argument("--max-rounds", type=int, default=3)
    code_cmd.add_argument("--review", action="store_true")

    continuation = commands.add_parser("resume", help="Resume a saved workflow")
    continuation.add_argument("run_id")
    continuation.add_argument("decision", choices=("approve", "reject"))

    browser = commands.add_parser("ui", help="Replay a demo browser release")
    browser.add_argument("variant", choices=VARIANTS)
    browser.add_argument("--out", type=Path, required=True)
    browser.add_argument("--manifest", type=Path)
    browser.add_argument("--no-heal", action="store_true")

    cap_cmd = commands.add_parser(
        "capture-baseline", help="Capture persisted green-build UI baselines into SQLite"
    )
    cap_cmd.add_argument("--url", help="External app URL; omit to use bundled live checkout app")
    cap_cmd.add_argument("--db", type=Path, default=Path(".testpilot") / "baselines")
    cap_cmd.add_argument("--build-sha", default="v1_green")

    live_cmd = commands.add_parser(
        "live-ui", help="Replay a live HTTP checkout release against persisted SQLite baselines"
    )
    live_cmd.add_argument("release", choices=LIVE_RELEASES)
    live_cmd.add_argument("--out", type=Path, required=True)
    live_cmd.add_argument("--db", type=Path, default=Path(".testpilot") / "baselines")
    live_cmd.add_argument("--url", help="External app URL; omit to use bundled live checkout app")
    live_cmd.add_argument("--no-heal", action="store_true")

    github = commands.add_parser("publish", help="Verify a locator proposal and open a draft PR")
    github.add_argument("proposal", type=Path)
    github.add_argument("--repo", required=True)
    github.add_argument("--base", default="main")

    serve_cmd = commands.add_parser("serve", help="Start the FastAPI control plane & Web dashboard")
    serve_cmd.add_argument("--host", default="127.0.0.1")
    serve_cmd.add_argument("--port", type=int, default=8080)
    serve_cmd.add_argument("--data-dir", type=Path, default=Path(".testpilot"))

    demo_cmd = commands.add_parser("serve-demo", help="Start the live checkout target web app")
    demo_cmd.add_argument("--host", default="127.0.0.1")
    demo_cmd.add_argument("--port", type=int, default=8090)

    args = parser.parse_args()
    if args.command == "serve":
        uvicorn.run(create_server(args.data_dir), host=args.host, port=args.port)
        return 0
    if args.command == "serve-demo":
        uvicorn.run(create_demo_app(), host=args.host, port=args.port)
        return 0

    try:
        model = (
            ModelClient.from_env() if args.command not in ("publish", "capture-baseline") else None
        )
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
        elif args.command == "code-run":
            result = start_code_run(
                args.root,
                args.target_file,
                module_name=args.module_name,
                max_rounds=args.max_rounds,
                review=args.review,
                model=model,
            )
        elif args.command == "resume":
            if _is_code_run(args.root, args.run_id):
                result = resume_code_run(args.root, args.run_id, args.decision == "approve", model)
            else:
                result = resume(args.root, args.run_id, args.decision == "approve", model)
        elif args.command == "ui":
            manifest = load_manifest(args.manifest) if args.manifest else None
            result = run_ui(
                args.variant, args.out, manifest=manifest, heal=not args.no_heal, model=model
            ).model_dump(mode="json")
        elif args.command == "capture-baseline":
            store = BaselineStore(args.db)
            if args.url:
                records = capture_green_baseline(args.url, store, build_sha=args.build_sha)
            else:
                with live_demo_server() as url:
                    records = capture_green_baseline(url, store, build_sha=args.build_sha)
            result = {
                "status": "captured",
                "count": len(records),
                "baselines": [r.model_dump(mode="json") for r in records],
            }
        elif args.command == "live-ui":
            store = BaselineStore(args.db)
            if args.url:
                res = run_live_ui(
                    args.url,
                    args.release,
                    store,
                    args.out,
                    heal=not args.no_heal,
                    model=model,
                )
            else:
                with live_demo_server() as url:
                    if not store.list_baselines():
                        capture_green_baseline(url, store, build_sha="v1_green")
                    res = run_live_ui(
                        url,
                        args.release,
                        store,
                        args.out,
                        heal=not args.no_heal,
                        model=model,
                    )
            result = res.model_dump(mode="json")
        else:
            result = publish_proposal(args.proposal, args.repo, args.base)
    except (ValueError, OSError, httpx.HTTPError) as exc:
        parser.exit(2, f"testpilot: {exc}\n")
    print(json_text(result), end="")
    return int(result.get("status") in ("failed", "guard_blocked", "suspected_product_bug"))
