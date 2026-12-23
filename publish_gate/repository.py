import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from .models import Platform, PublishAttempt, PublishErrorCategory


class PublishRepositoryError(RuntimeError):
    pass


class PublishAttemptRepository:
    def __init__(self, database_path: str | Path):
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=10000")
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS publish_attempts (
                    id TEXT PRIMARY KEY,
                    campaign_id TEXT NOT NULL,
                    platform TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    plan_json TEXT NOT NULL,
                    provider_metadata_json TEXT NOT NULL DEFAULT '{}',
                    approval_hash TEXT,
                    approval_expires_at TEXT,
                    external_container_id TEXT,
                    external_post_id TEXT,
                    published_at TEXT,
                    error_category TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(publish_attempts)")
            }
            if "provider_metadata_json" not in columns:
                connection.execute(
                    "ALTER TABLE publish_attempts "
                    "ADD COLUMN provider_metadata_json TEXT NOT NULL DEFAULT '{}'"
                )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS publish_attempt_campaign_idx "
                "ON publish_attempts(campaign_id, created_at DESC)"
            )
            connection.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS publish_attempt_active_idx "
                "ON publish_attempts(campaign_id, platform) "
                "WHERE status IN ('PREPARED', 'PUBLISHING')"
            )

    def save(self, attempt: PublishAttempt) -> PublishAttempt:
        try:
            with self._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                if attempt.status == "PREPARED":
                    rows = connection.execute(
                        "SELECT * FROM publish_attempts WHERE campaign_id=? AND platform=? AND id<>?",
                        (attempt.campaign_id, attempt.platform.value, attempt.id),
                    ).fetchall()
                    if any(self._from_row(row).status == "PUBLISHED" or self._needs_confirmation(row) for row in rows):
                        raise PublishRepositoryError("Previous publication requires confirmation")
                connection.execute(
                    """
                    INSERT INTO publish_attempts (
                        id, campaign_id, platform, account_id, status, plan_json,
                        provider_metadata_json, approval_hash, approval_expires_at, external_container_id,
                        external_post_id, published_at, error_category,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        status=excluded.status,
                        plan_json=excluded.plan_json,
                        provider_metadata_json=excluded.provider_metadata_json,
                        approval_hash=excluded.approval_hash,
                        approval_expires_at=excluded.approval_expires_at,
                        external_container_id=excluded.external_container_id,
                        external_post_id=excluded.external_post_id,
                        published_at=excluded.published_at,
                        error_category=excluded.error_category,
                        updated_at=excluded.updated_at
                    """,
                    self._values(attempt),
                )
        except sqlite3.Error as error:
            raise PublishRepositoryError("Could not save publish attempt") from error
        return attempt

    def get(self, attempt_id: str) -> PublishAttempt | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM publish_attempts WHERE id = ?",
                (attempt_id,),
            ).fetchone()
        return self._from_row(row) if row else None

    def list_for_campaign(self, campaign_id: str) -> list[PublishAttempt]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM publish_attempts WHERE campaign_id = ? "
                "ORDER BY created_at DESC, platform ASC",
                (campaign_id,),
            ).fetchall()
        return [self._from_row(row) for row in rows]

    def has_published(self, campaign_id: str, platform: Platform | None = None) -> bool:
        query = "SELECT 1 FROM publish_attempts WHERE campaign_id = ? AND status = 'PUBLISHED'"
        parameters: tuple[str, ...] = (campaign_id,)
        if platform:
            query += " AND platform = ?"
            parameters = (campaign_id, platform.value)
        with self._connect() as connection:
            return connection.execute(query + " LIMIT 1", parameters).fetchone() is not None

    def has_active(self, campaign_id: str) -> bool:
        with self._connect() as connection:
            return connection.execute(
                "SELECT 1 FROM publish_attempts WHERE campaign_id = ? "
                "AND status IN ('PREPARED', 'PUBLISHING') LIMIT 1",
                (campaign_id,),
            ).fetchone() is not None

    def claim_all(self, attempt_ids: list[str], updated_at: datetime) -> bool:
        if not attempt_ids:
            return False
        placeholders = ",".join("?" for _ in attempt_ids)
        with self._connect() as connection:
            cursor = connection.execute(
                "UPDATE publish_attempts SET status = 'PUBLISHING', updated_at = ? "
                f"WHERE id IN ({placeholders}) AND status = 'PREPARED'",
                (updated_at.isoformat(), *attempt_ids),
            )
            if cursor.rowcount != len(attempt_ids):
                connection.rollback()
                return False
        return True

    @staticmethod
    def _needs_confirmation(row) -> bool:
        if row["status"] == "UNKNOWN":
            return True
        if row["status"] != "FAILED":
            return False
        # Preserve the evidence in older records that stored ambiguous outcomes as FAILED.
        try:
            metadata = json.loads(row["provider_metadata_json"])
            return metadata.get("failure", {}).get("provider_error", {}).get("ambiguous") is True
        except (TypeError, ValueError, AttributeError):
            return True

    def has_unresolved(self, campaign_id: str, platforms: set[Platform]) -> bool:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM publish_attempts WHERE campaign_id=?", (campaign_id,),
            ).fetchall()
        return any(row["platform"] in platforms and self._needs_confirmation(row) for row in rows)

    def cancel_prepared(self, campaign_id: str, approval_hash: str, now: datetime) -> bool:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute("SELECT id,provider_metadata_json FROM publish_attempts WHERE campaign_id=? AND approval_hash=? AND status='PREPARED'", (campaign_id, approval_hash)).fetchall()
            for row in rows:
                metadata = json.loads(row["provider_metadata_json"])
                metadata["approval_cancelled"] = True
                connection.execute("UPDATE publish_attempts SET status='FAILED',error_category=NULL,approval_hash=NULL,approval_expires_at=NULL,provider_metadata_json=?,updated_at=? WHERE id=? AND status='PREPARED'", (json.dumps(metadata), now.isoformat(), row["id"]))
        return bool(rows)

    def expire_stale(self, campaign_id: str, now: datetime) -> None:
        publishing_cutoff = now - timedelta(minutes=30)
        with self._connect() as connection:
            connection.execute(
                "UPDATE publish_attempts SET status='FAILED', error_category='PUBLISH_FAILED', "
                "approval_hash=NULL, updated_at=? WHERE campaign_id=? "
                "AND status='PREPARED' AND approval_expires_at < ?",
                (now.isoformat(), campaign_id, now.isoformat()),
            )
            # An interrupted worker may already have published. Time is not proof of failure.
            connection.execute(
                "UPDATE publish_attempts SET status='UNKNOWN', error_category='PUBLISH_FAILED', "
                "approval_hash=NULL, updated_at=? WHERE campaign_id=? "
                "AND status='PUBLISHING' AND updated_at < ?",
                (now.isoformat(), campaign_id, publishing_cutoff.isoformat()),
            )

    @staticmethod
    def _values(attempt: PublishAttempt) -> tuple[object, ...]:
        return (
            attempt.id,
            attempt.campaign_id,
            attempt.platform.value,
            attempt.account_id,
            attempt.status,
            attempt.plan_json,
            attempt.provider_metadata_json,
            attempt.approval_hash,
            attempt.approval_expires_at.isoformat() if attempt.approval_expires_at else None,
            attempt.external_container_id,
            attempt.external_post_id,
            attempt.published_at.isoformat() if attempt.published_at else None,
            attempt.error_category.value if attempt.error_category else None,
            attempt.created_at.isoformat(),
            attempt.updated_at.isoformat(),
        )

    @staticmethod
    def _from_row(row: sqlite3.Row) -> PublishAttempt:
        return PublishAttempt(
            id=row["id"],
            campaign_id=row["campaign_id"],
            platform=row["platform"],
            account_id=row["account_id"],
            status="UNKNOWN" if PublishAttemptRepository._needs_confirmation(row) else row["status"],
            plan_json=row["plan_json"],
            provider_metadata_json=row["provider_metadata_json"],
            approval_hash=row["approval_hash"],
            approval_expires_at=row["approval_expires_at"],
            external_container_id=row["external_container_id"],
            external_post_id=row["external_post_id"],
            published_at=row["published_at"],
            error_category=PublishErrorCategory(row["error_category"])
            if row["error_category"] else None,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
