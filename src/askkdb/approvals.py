"""Records of what was approved, by whom, and until when."""

import hashlib
import json
from contextlib import AbstractContextManager
from datetime import datetime
from uuid import UUID

from psycopg.rows import class_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from askkdb.config import DbRole, Settings
from askkdb.db.connection import Conn, connect
from askkdb.db.writes import Effects
from askkdb.proposal import Param


class Proposal(BaseModel):
    """Everything an approval covers. If any of it changes, the approval is void."""

    sql: str
    params: list[Param]
    database: str
    schema_fingerprint: str
    policy_version: int
    effects: Effects

    def digest(self) -> str:
        content = self.model_dump(mode="json", exclude={"effects"})
        content["effects"] = self.effects.fingerprint()
        return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


class Approval(BaseModel):
    approval_id: UUID
    run_id: str
    requested_by: str
    proposal: Proposal
    proposal_hash: str
    created_at: datetime
    expires_at: datetime
    decision: str | None = None
    decided_by: str | None = None
    decided_at: datetime | None = None
    outcome: str | None = None

    def is_intact(self) -> bool:
        return self.proposal.digest() == self.proposal_hash


class ApprovalStore:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def _connect(self) -> AbstractContextManager[Conn]:
        return connect(self._settings, DbRole.CONTROL)

    def create(self, approval: Approval) -> None:
        """Save a request. Saving the same one twice is harmless."""
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO approvals (approval_id, run_id, requested_by, proposal,
                                          proposal_hash, created_at, expires_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                [
                    approval.approval_id,
                    approval.run_id,
                    approval.requested_by,
                    Jsonb(approval.proposal.model_dump(mode="json")),
                    approval.proposal_hash,
                    approval.created_at,
                    approval.expires_at,
                ],
            )

    def get(self, approval_id: UUID) -> Approval:
        with self._connect() as conn, conn.cursor(row_factory=class_row(Approval)) as cursor:
            cursor.execute("SELECT * FROM approvals WHERE approval_id = %s", [approval_id])
            found = cursor.fetchone()
        if found is None:
            raise LookupError(f"no approval {approval_id}")
        return found

    def pending(self, now: datetime) -> list[Approval]:
        with self._connect() as conn, conn.cursor(row_factory=class_row(Approval)) as cursor:
            cursor.execute(
                "SELECT * FROM approvals WHERE decision IS NULL AND expires_at > %s"
                " ORDER BY created_at",
                [now],
            )
            return cursor.fetchall()

    def decide(self, approval_id: UUID, *, approved: bool, by: str, now: datetime) -> str:
        """Record the first decision and return it. Later ones do not overwrite it."""
        with self._connect() as conn:
            conn.execute(
                """UPDATE approvals SET decision = %s, decided_by = %s, decided_at = %s
                   WHERE approval_id = %s AND decision IS NULL""",
                ["approved" if approved else "rejected", by, now, approval_id],
            )
            row = conn.execute(
                "SELECT decision FROM approvals WHERE approval_id = %s", [approval_id]
            ).fetchone()
        assert row is not None
        return str(row[0])

    def finish(self, approval_id: UUID, outcome: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE approvals SET outcome = %s WHERE approval_id = %s", [outcome, approval_id]
            )
