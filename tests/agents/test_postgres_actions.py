"""Shared PostgreSQL runtime state used by horizontally scaled API pods."""

from datetime import UTC, datetime, timedelta

import pytest

from ai_support.agents.actions import (
    ActionAuthorizationError,
    FeedbackAuthorizationError,
    PostgresAuditStore,
    PostgresFeedbackStore,
    PostgresPendingActionStore,
)
from ai_support.agents.schema import EmailDraft
from ai_support.security.auth import Principal


class Result:
    def __init__(self, row=None) -> None:
        self.row = row

    def fetchone(self):
        return self.row


class FakeDatabase:
    def __init__(self) -> None:
        self.pending = {}
        self.owners = {}
        self.audit = []

    def connect(self, _url):
        return FakeConnection(self)


class FakeConnection:
    def __init__(self, database: FakeDatabase) -> None:
        self.database = database

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def execute(self, statement, parameters=None):
        sql = " ".join(statement.split())
        if sql.startswith("CREATE TABLE"):
            return Result()
        if sql.startswith("INSERT INTO app_pending_actions"):
            action_id, session_id, audience, draft, expires_at = parameters
            self.database.pending[action_id] = {
                "session_id": session_id,
                "audience": audience,
                "draft": draft.obj,
                "expires_at": expires_at,
                "state": "pending",
            }
            return Result()
        if sql.startswith("UPDATE app_pending_actions SET state = 'pending'"):
            action_id, session_id, audience = parameters
            record = self.database.pending.get(action_id)
            if record and (record["session_id"], record["audience"]) == (session_id, audience):
                record["state"] = "pending"
            return Result()
        if sql.startswith("SELECT draft FROM app_pending_actions") or sql.startswith(
            "UPDATE app_pending_actions SET state = 'processing'"
        ):
            action_id, session_id, audience = parameters
            record = self.database.pending.get(action_id)
            authorized = (
                record
                and record["session_id"] == session_id
                and record["audience"] == audience
                and record["state"] == "pending"
                and record["expires_at"] > datetime.now(UTC)
            )
            if not authorized:
                return Result()
            if "processing" in sql:
                record["state"] = "processing"
            return Result((record["draft"],))
        if sql.startswith("DELETE FROM app_pending_actions"):
            action_id, session_id, audience = parameters
            record = self.database.pending.get(action_id)
            if record and (record["session_id"], record["audience"]) == (session_id, audience):
                self.database.pending.pop(action_id)
            return Result()
        if sql.startswith("INSERT INTO app_audit_events"):
            self.database.audit.append(parameters[0].obj)
            return Result()
        if sql.startswith("INSERT INTO app_message_owners"):
            self.database.owners[parameters[0]] = parameters[1]
            return Result()
        if sql.startswith("SELECT session_id FROM app_message_owners"):
            owner = self.database.owners.get(parameters[0])
            return Result((owner,) if owner else None)
        raise AssertionError(f"unexpected SQL: {sql}")


@pytest.fixture
def database(monkeypatch) -> FakeDatabase:
    value = FakeDatabase()
    monkeypatch.setattr("ai_support.agents.actions.psycopg.connect", value.connect)
    return value


def draft(action_id: str = "action-1", expires_in: int = 300) -> EmailDraft:
    return EmailDraft(
        action_id=action_id,
        department="Registry",
        recipient="registry@example.test",
        subject="Clarification",
        body="Synthetic question",
        expires_at=datetime.now(UTC) + timedelta(seconds=expires_in),
    )


def test_postgres_action_is_authorized_claimed_released_and_completed(database) -> None:
    store = PostgresPendingActionStore("postgresql://test")
    owner = Principal("S100001", "student", "owner-session")
    other = Principal("S100001", "student", "other-session")
    value = draft()

    store.add(value, owner)
    assert store.get(value.action_id, owner) == value
    with pytest.raises(ActionAuthorizationError):
        store.get(value.action_id, other)

    assert store.claim(value.action_id, owner) == value
    with pytest.raises(ActionAuthorizationError):
        store.get(value.action_id, owner)
    store.release(value.action_id, owner)
    assert store.claim(value.action_id, owner) == value
    store.complete(value.action_id, owner)
    with pytest.raises(ActionAuthorizationError):
        store.get(value.action_id, owner)


def test_postgres_action_rejects_expired_draft(database) -> None:
    store = PostgresPendingActionStore("postgresql://test")
    owner = Principal("S100001", "student", "owner-session")
    value = draft("expired", expires_in=-1)
    store.add(value, owner)

    with pytest.raises(ActionAuthorizationError):
        store.claim(value.action_id, owner)


def test_postgres_feedback_and_audit_are_shared_and_session_bound(database) -> None:
    audit = PostgresAuditStore("postgresql://test")
    feedback = PostgresFeedbackStore("postgresql://test", audit)
    owner = Principal("S100001", "student", "owner-session")
    other = Principal("S100001", "student", "other-session")

    audit.record({"event": "knowledge_gap", "audience": "student"})
    feedback.register("message-1", owner)
    feedback.record("message-1", True, owner)

    assert [event["event"] for event in database.audit] == [
        "knowledge_gap",
        "answer_feedback",
    ]
    with pytest.raises(FeedbackAuthorizationError):
        feedback.record("message-1", False, other)
    with pytest.raises(FeedbackAuthorizationError):
        feedback.record("missing", False, owner)
