"""SQLite-backed persisted green-build UI baseline store."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class SelectorSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    strategy: str = Field(pattern=r"^(testid|role|label|placeholder|css)$")
    value: str = Field(min_length=1, max_length=200)
    role: str | None = Field(default=None, max_length=40)


class BaselineRecord(BaseModel):
    app_id: str
    page_key: str
    control_key: str
    build_sha: str
    captured_at: str
    selector: SelectorSpec
    fingerprint: dict
    screenshot_path: str
    screenshot_sha256: str


class BaselineStore:
    """Persist and query green-build UI element fingerprints and screenshots."""

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "baselines.sqlite3"
        self.images_dir = self.root / "images"
        self.images_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS baselines (
                    app_id TEXT NOT NULL,
                    page_key TEXT NOT NULL,
                    control_key TEXT NOT NULL,
                    build_sha TEXT NOT NULL,
                    captured_at TEXT NOT NULL,
                    selector_json TEXT NOT NULL,
                    fingerprint_json TEXT NOT NULL,
                    screenshot_path TEXT NOT NULL,
                    screenshot_sha256 TEXT NOT NULL,
                    PRIMARY KEY (app_id, page_key, control_key, build_sha)
                )
                """
            )

    def save_baseline(
        self,
        *,
        app_id: str,
        page_key: str,
        control_key: str,
        build_sha: str,
        selector: SelectorSpec,
        fingerprint: dict,
        screenshot_bytes: bytes,
    ) -> BaselineRecord:
        digest = hashlib.sha256(screenshot_bytes).hexdigest()
        img_name = f"{app_id}_{page_key}_{control_key}_{build_sha}_{digest[:12]}.png"
        img_path = self.images_dir / img_name
        img_path.write_bytes(screenshot_bytes)
        captured_at = datetime.now(UTC).isoformat()

        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO baselines (
                    app_id, page_key, control_key, build_sha, captured_at,
                    selector_json, fingerprint_json, screenshot_path, screenshot_sha256
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    app_id,
                    page_key,
                    control_key,
                    build_sha,
                    captured_at,
                    selector.model_dump_json(),
                    json.dumps(fingerprint, ensure_ascii=False, sort_keys=True),
                    str(img_path),
                    digest,
                ),
            )
        return BaselineRecord(
            app_id=app_id,
            page_key=page_key,
            control_key=control_key,
            build_sha=build_sha,
            captured_at=captured_at,
            selector=selector,
            fingerprint=fingerprint,
            screenshot_path=str(img_path),
            screenshot_sha256=digest,
        )

    def get_latest(
        self, app_id: str, page_key: str, control_key: str, *, build_sha: str | None = None
    ) -> BaselineRecord | None:
        with self._connect() as conn:
            if build_sha:
                row = conn.execute(
                    """
                    SELECT * FROM baselines
                    WHERE app_id = ? AND page_key = ? AND control_key = ? AND build_sha = ?
                    """,
                    (app_id, page_key, control_key, build_sha),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT * FROM baselines
                    WHERE app_id = ? AND page_key = ? AND control_key = ?
                    ORDER BY captured_at DESC LIMIT 1
                    """,
                    (app_id, page_key, control_key),
                ).fetchone()
        if row is None:
            return None
        return BaselineRecord(
            app_id=row["app_id"],
            page_key=row["page_key"],
            control_key=row["control_key"],
            build_sha=row["build_sha"],
            captured_at=row["captured_at"],
            selector=SelectorSpec.model_validate_json(row["selector_json"]),
            fingerprint=json.loads(row["fingerprint_json"]),
            screenshot_path=row["screenshot_path"],
            screenshot_sha256=row["screenshot_sha256"],
        )

    def list_baselines(self, app_id: str | None = None) -> list[dict]:
        with self._connect() as conn:
            if app_id:
                rows = conn.execute(
                    "SELECT * FROM baselines WHERE app_id = ? ORDER BY captured_at DESC",
                    (app_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM baselines ORDER BY captured_at DESC").fetchall()
        return [
            {
                "app_id": r["app_id"],
                "page_key": r["page_key"],
                "control_key": r["control_key"],
                "build_sha": r["build_sha"],
                "captured_at": r["captured_at"],
                "selector": json.loads(r["selector_json"]),
                "screenshot_path": r["screenshot_path"],
                "screenshot_sha256": r["screenshot_sha256"],
            }
            for r in rows
        ]
