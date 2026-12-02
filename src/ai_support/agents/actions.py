"""Short-lived confirmation actions and privacy-safe audit records."""

import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

import psycopg
from psycopg.types.json import Jsonb

from ai_support.agents.schema import EmailDraft, PendingAction
from ai_support.security.auth import Principal


class ActionAuthorizationError(PermissionError):
    """Raised when a pending action does not belong to the authenticated session."""


class ActionStore(Protocol):
    def add(self, draft: EmailDraft, principal: Principal) -> None: ...

    def get(self, action_id: str, principal: Principal) -> EmailDraft: ...

    def claim(self, action_id: str, principal: Principal) -> EmailDraft: ...

    def release(self, action_id: str, principal: Principal) -> None: ...

    def complete(self, action_id: str, principal: Principal) -> None: ...


class AuditStore(Protocol):
    def record(self, event: dict) -> None: ...


class FeedbackRegistry(Protocol):
    def register(self, message_id: str, principal: Principal) -> None: ...

    def record(self, message_id: str, helpful: bool, principal: Principal) -> None: ...


class PendingActionStore:
    def __init__(self, clock=lambda: datetime.now(UTC)) -> None:
        self._actions: dict[str, PendingAction] = {}
        self._claimed: set[str] = set()
        self._lock = threading.Lock()
        self.clock = clock

    def add(self, draft: EmailDraft, principal: Principal) -> None:
        with self._lock:
            self._actions[draft.action_id] = PendingAction(
                draft=draft,
                session_id=principal.session_id,
                audience=principal.audience,
                created_at=self.clock(),
            )

    def get(self, action_id: str, principal: Principal) -> EmailDraft:
        with self._lock:
            action = self._actions.get(action_id)
        if (
            action is None
            or action_id in self._claimed
            or action.session_id != principal.session_id
            or action.audience != principal.audience
        ):
            raise ActionAuthorizationError("pending action is not available for this session")
        if action.draft.expires_at <= self.clock():
            with self._lock:
                self._actions.pop(action_id, None)
            raise ActionAuthorizationError("pending action has expired")
        return action.draft

    def claim(self, action_id: str, principal: Principal) -> EmailDraft:
        draft = self.get(action_id, principal)
        with self._lock:
            if action_id in self._claimed:
                raise ActionAuthorizationError("pending action is not available for this session")
            self._claimed.add(action_id)
        return draft

    def release(self, action_id: str, principal: Principal) -> None:
        with self._lock:
            self._claimed.discard(action_id)

    def complete(self, action_id: str, principal: Principal) -> None:
        with self._lock:
            self._claimed.discard(action_id)
            self._actions.pop(action_id, None)

    def consume(self, action_id: str, principal: Principal) -> EmailDraft:
        draft = self.claim(action_id, principal)
        self.complete(action_id, principal)
        return draft


_RUNTIME_SCHEMA = """
CREATE TABLE IF NOT EXISTS app_pending_actions (
    action_id text PRIMARY KEY,
    session_id text NOT NULL,
    audience text NOT NULL CHECK (audience IN ('student', 'staff')),
    draft jsonb NOT NULL,
    expires_at timestamptz NOT NULL,
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'processing'))
);
CREATE TABLE IF NOT EXISTS app_message_owners (
    message_id text PRIMARY KEY,
    session_id text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS app_audit_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    event jsonb NOT NULL
);
"""


def initialize_runtime_schema(database_url: str) -> None:
    with psycopg.connect(database_url) as connection:
        connection.execute(_RUNTIME_SCHEMA)


class PostgresPendingActionStore:
    """Shared, atomic confirmation actions for horizontally scaled API processes."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        initialize_runtime_schema(database_url)

    def add(self, draft: EmailDraft, principal: Principal) -> None:
        with psycopg.connect(self.database_url) as connection:
            connection.execute(
                """INSERT INTO app_pending_actions
                   (action_id, session_id, audience, draft, expires_at)
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (action_id) DO NOTHING""",
                (
                    draft.action_id,
                    principal.session_id,
                    principal.audience,
                    Jsonb(draft.model_dump(mode="json")),
                    draft.expires_at,
                ),
            )

    def _authorized_draft(self, action_id: str, principal: Principal, *, claim: bool) -> EmailDraft:
        operation = """UPDATE app_pending_actions SET state = 'processing'
                       WHERE action_id = %s AND session_id = %s AND audience = %s
                         AND state = 'pending' AND expires_at > now()
                       RETURNING draft"""
        if not claim:
            operation = """SELECT draft FROM app_pending_actions
                           WHERE action_id = %s AND session_id = %s AND audience = %s
                             AND state = 'pending' AND expires_at > now()"""
        with psycopg.connect(self.database_url) as connection:
            row = connection.execute(
                operation, (action_id, principal.session_id, principal.audience)
            ).fetchone()
        if row is None:
            raise ActionAuthorizationError("pending action is not available for this session")
        return EmailDraft.model_validate(row[0])

    def get(self, action_id: str, principal: Principal) -> EmailDraft:
        return self._authorized_draft(action_id, principal, claim=False)

    def claim(self, action_id: str, principal: Principal) -> EmailDraft:
        return self._authorized_draft(action_id, principal, claim=True)

    def release(self, action_id: str, principal: Principal) -> None:
        with psycopg.connect(self.database_url) as connection:
            connection.execute(
                """UPDATE app_pending_actions SET state = 'pending'
                   WHERE action_id = %s AND session_id = %s AND audience = %s
                     AND state = 'processing'""",
                (action_id, principal.session_id, principal.audience),
            )

    def complete(self, action_id: str, principal: Principal) -> None:
        with psycopg.connect(self.database_url) as connection:
            connection.execute(
                """DELETE FROM app_pending_actions
                   WHERE action_id = %s AND session_id = %s AND audience = %s
                     AND state = 'processing'""",
                (action_id, principal.session_id, principal.audience),
            )


class JsonlAuditStore:
    """Append operational metadata without prompts, profile values, or secrets."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def record(self, event: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        safe = {**event, "recorded_at": datetime.now(UTC).isoformat()}
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(safe, sort_keys=True) + "\n")


class PostgresAuditStore:
    """Shared privacy-safe audit events for every API replica."""

    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        initialize_runtime_schema(database_url)

    def record(self, event: dict) -> None:
        safe = {**event, "recorded_at": datetime.now(UTC).isoformat()}
        with psycopg.connect(self.database_url) as connection:
            connection.execute("INSERT INTO app_audit_events (event) VALUES (%s)", (Jsonb(safe),))


class FeedbackAuthorizationError(PermissionError):
    """Raised when feedback targets a response from another session."""


class FeedbackStore:
    def __init__(self, audit: AuditStore) -> None:
        self.audit = audit
        self._owners: dict[str, str] = {}
        self._lock = threading.Lock()

    def register(self, message_id: str, principal: Principal) -> None:
        with self._lock:
            self._owners[message_id] = principal.session_id

    def record(self, message_id: str, helpful: bool, principal: Principal) -> None:
        with self._lock:
            owner = self._owners.get(message_id)
        if owner != principal.session_id:
            raise FeedbackAuthorizationError("message is not available for this session")
        self.audit.record(
            {
                "event": "answer_feedback",
                "audience": principal.audience,
                "message_id": message_id,
                "helpful": helpful,
            }
        )


class PostgresFeedbackStore:
    """Shared message ownership so feedback can reach a different API replica."""

    def __init__(self, database_url: str, audit: AuditStore) -> None:
        self.database_url = database_url
        self.audit = audit
        initialize_runtime_schema(database_url)

    def register(self, message_id: str, principal: Principal) -> None:
        with psycopg.connect(self.database_url) as connection:
            connection.execute(
                """INSERT INTO app_message_owners (message_id, session_id)
                   VALUES (%s, %s)
                   ON CONFLICT (message_id) DO UPDATE SET session_id = EXCLUDED.session_id""",
                (message_id, principal.session_id),
            )

    def record(self, message_id: str, helpful: bool, principal: Principal) -> None:
        with psycopg.connect(self.database_url) as connection:
            row = connection.execute(
                "SELECT session_id FROM app_message_owners WHERE message_id = %s",
                (message_id,),
            ).fetchone()
        if row is None or row[0] != principal.session_id:
            raise FeedbackAuthorizationError("message is not available for this session")
        self.audit.record(
            {
                "event": "answer_feedback",
                "audience": principal.audience,
                "message_id": message_id,
                "helpful": helpful,
            }
        )
