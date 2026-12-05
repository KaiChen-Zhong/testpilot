"""Publish one verified locator change on an isolated draft-PR branch."""

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import quote

import httpx

from testpilot.storage import json_text
from testpilot.ui import Manifest, Repair, run_ui


class GitHub:
    def __init__(self, repo: str, token: str):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
            raise ValueError("GitHub repository must be OWNER/REPO")
        self.owner, _ = repo.split("/")
        self.http = httpx.Client(
            base_url=f"https://api.github.com/repos/{repo}/",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=30,
        )

    def request(self, method, path, *, params=None, body=None, missing_ok=False):
        response = self.http.request(method, path, params=params, json=body)
        if response.status_code == 404 and missing_ok:
            return None
        response.raise_for_status()
        return response.json()

    def branch(self, name, missing_ok=False):
        return self.request("GET", "git/ref/heads/" + quote(name, safe="/"), missing_ok=missing_ok)

    def file(self, path, ref):
        result = self.request("GET", "contents/" + path, params={"ref": ref})
        if result["type"] != "file" or result["encoding"] != "base64":
            raise ValueError("Expected a regular file from GitHub")
        return base64.b64decode(result["content"]).decode("utf-8")


def github_token():
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        return token
    if shutil.which("gh"):
        result = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=8)
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    raise ValueError("Set GH_TOKEN or authenticate gh before publishing")


def verify_repair(repair: Repair):
    if repair.before == repair.after:
        raise ValueError("A repair must change the locator")
    with tempfile.TemporaryDirectory(prefix="testpilot-publish-") as directory:
        result = run_ui(repair.variant, Path(directory), manifest=repair.before)
        if result.repair != repair:
            raise ValueError("Fresh browser replay did not reproduce the exact verified repair")


def get_existing_pr(api, branch, base):
    pulls = api.request(
        "GET",
        "pulls",
        params={
            "head": f"{api.owner}:{branch}",
            "base": base,
            "state": "all",
            "per_page": 100,
        },
    )
    return pulls[0] if pulls else None


def publish(api: GitHub, base: str, repair: Repair) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9_-]+(?:[./][A-Za-z0-9_-]+)*", base):
        raise ValueError("Unsupported GitHub base branch")
    verify_repair(repair)
    digest = hashlib.sha256(
        (base + "\n" + json_text(repair.model_dump(mode="json"))).encode()
    ).hexdigest()
    branch = f"testpilot/repair-{digest[:20]}"
    existing = get_existing_pr(api, branch, base)
    if existing:
        return {"url": existing["html_url"], "number": existing["number"], "reused": True}

    base_ref = api.branch(base)["object"]["sha"]
    before = Manifest.model_validate_json(api.file(repair.path, base_ref))
    if before != repair.before:
        raise ValueError("Remote base locator differs from the verified baseline")
    expected_text = json_text(repair.after.model_dump())
    head = api.branch(branch, missing_ok=True)
    if head is None:
        base_tree = api.request("GET", "git/commits/" + base_ref)["tree"]["sha"]
        tree = api.request(
            "POST",
            "git/trees",
            body={
                "base_tree": base_tree,
                "tree": [
                    {
                        "path": repair.path,
                        "mode": "100644",
                        "type": "blob",
                        "content": expected_text,
                    }
                ],
            },
        )["sha"]
        commit_sha = api.request(
            "POST",
            "git/commits",
            body={
                "message": "fix: update Playwright order cancellation locator",
                "tree": tree,
                "parents": [base_ref],
            },
        )["sha"]
        try:
            head = api.request(
                "POST", "git/refs", body={"ref": "refs/heads/" + branch, "sha": commit_sha}
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (409, 422):
                raise
            head = api.branch(branch, missing_ok=True)
            if head is None:
                raise

    commit_sha = head["object"]["sha"]
    commit = api.request("GET", "commits/" + commit_sha)
    changed = [(item["filename"], item["status"]) for item in commit["files"]]
    parents = [item["sha"] for item in commit["parents"]]
    if changed != [(repair.path, "modified")] or parents != [base_ref]:
        raise ValueError("Existing repair branch has an unexpected base or file diff")
    if api.file(repair.path, commit_sha) != expected_text:
        raise ValueError("Existing repair branch has an unexpected locator")

    try:
        pull = api.request(
            "POST",
            "pulls",
            body={
                "base": base,
                "head": branch,
                "draft": True,
                "title": f"fix: heal order cancellation locator ({repair.variant})",
                "body": (
                    "TestPilot reproduced the missing locator and verified the replacement "
                    "in fresh Chromium. The API payload, UI status and server state matched.\n\n"
                    f"Previous locator: `{repair.before.cancel_order.value}`\n\n"
                    f"Replacement: `{repair.after.cancel_order.value}`\n"
                ),
            },
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 422:
            raise
        pull = get_existing_pr(api, branch, base)
        if pull is None:
            raise
        return {"url": pull["html_url"], "number": pull["number"], "reused": True}
    return {"url": pull["html_url"], "number": pull["number"], "reused": False}


def publish_proposal(path: Path, repo: str, base: str):
    repair = Repair.model_validate(json.loads(path.read_text(encoding="utf-8")))
    api = GitHub(repo, github_token())
    try:
        return publish(api, base, repair)
    finally:
        api.http.close()
