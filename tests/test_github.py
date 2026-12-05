import json

import pytest

from testpilot.github import publish, verify_repair
from testpilot.storage import json_text
from testpilot.ui import Locator, Manifest, Repair


class FakeGitHub:
    owner = "test-owner"

    def __init__(self, manifest):
        self.manifest = manifest
        self.head = None
        self.existing = None
        self.posts = []

    def branch(self, name, missing_ok=False):
        if name == "main":
            return {"object": {"sha": "base"}}
        return self.head

    def file(self, path, ref):
        if ref == "base":
            return json_text(self.manifest.model_dump())
        return self.updated

    def request(self, method, path, *, body=None, params=None):
        if method == "POST":
            self.posts.append(path)
        if path == "pulls" and method == "GET":
            return [self.existing] if self.existing else []
        if path == "git/commits/base":
            return {"tree": {"sha": "old-tree"}}
        if path == "git/trees":
            assert len(body["tree"]) == 1
            assert body["tree"][0]["path"] == "examples/locators.json"
            self.updated = body["tree"][0]["content"]
            return {"sha": "new-tree"}
        if path == "git/commits":
            assert body["parents"] == ["base"]
            return {"sha": "new-commit"}
        if path == "git/refs":
            self.head = {"object": {"sha": body["sha"]}}
            return self.head
        if path == "commits/new-commit":
            return {
                "files": [{"filename": "examples/locators.json", "status": "modified"}],
                "parents": [{"sha": "base"}],
            }
        if path == "pulls":
            assert body["draft"] is True
            self.existing = {"html_url": "https://example.test/pull/1", "number": 1}
            return self.existing
        raise AssertionError(path)


def repair_for(value):
    return Repair(
        variant="renamed",
        before=Manifest(),
        after=Manifest(cancel_order=Locator(value=value)),
    )


def test_publisher_only_changes_verified_manifest_and_reuses_pr():
    api = FakeGitHub(Manifest())
    repair = repair_for("order-cancel-v2")
    assert publish(api, "main", repair)["reused"] is False
    assert json.loads(api.updated) == repair.after.model_dump()
    assert publish(api, "main", repair)["reused"] is True
    assert api.posts == ["git/trees", "git/commits", "git/refs", "pulls"]


def test_remote_base_conflict_never_writes():
    api = FakeGitHub(Manifest(cancel_order=Locator(value="newer-base")))
    with pytest.raises(ValueError, match="Remote base"):
        publish(api, "main", repair_for("order-cancel-v2"))
    assert api.posts == []


def test_publish_rejects_proposal_for_wrong_control():
    with pytest.raises(ValueError, match="did not reproduce"):
        verify_repair(repair_for("cancel-edit"))
