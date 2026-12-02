"""Authenticated load profile for single-user, concurrent, and scaling demonstrations."""

import os
import random

from locust import HttpUser, between, task
from locust.exception import StopUser

LOGIN_CODE = os.getenv("AI_SUPPORT_DEMO_LOGIN_CODE", "")
LOAD_PROFILE = os.getenv("AI_SUPPORT_LOAD_PROFILE", "mixed")

IDENTITIES = {
    "student": ("S100001", "S100002"),
    "staff": ("E100001", "E100002"),
}
QUESTIONS = {
    "student": (
        "I cannot see my timetable. What should I do?",
        "How can I pay my tuition fees?",
        "How do I reset my university password?",
    ),
    "staff": (
        "How do I reset my university password?",
        "What is the annual leave policy?",
        "How do I report a facilities problem?",
    ),
}


class SupportUser(HttpUser):
    """One verified synthetic session with realistic pauses between requests."""

    wait_time = between(
        float(os.getenv("AI_SUPPORT_LOAD_WAIT_MIN", "2")),
        float(os.getenv("AI_SUPPORT_LOAD_WAIT_MAX", "5")),
    )

    def on_start(self) -> None:
        if not LOGIN_CODE:
            raise RuntimeError("AI_SUPPORT_DEMO_LOGIN_CODE is required for the load test")
        self.audience = random.choice(("student", "staff"))
        self.user_id = random.choice(IDENTITIES[self.audience])
        with self.client.post(
            "/v1/auth/login",
            name="POST /v1/auth/login",
            json={"user_id": self.user_id, "login_code": LOGIN_CODE},
            catch_response=True,
        ) as response:
            if response.status_code != 200:
                response.failure(f"login failed with status {response.status_code}")
                raise StopUser()
            token = response.json().get("access_token")
            if not token:
                response.failure("login response did not include an access token")
                raise StopUser()
        self.headers = {"Authorization": f"Bearer {token}"}

    def _router(self) -> None:
        question = random.choice(QUESTIONS[self.audience])
        self.client.post(
            f"/v1/router/{self.audience}/predict",
            name="POST /v1/router/[audience]/predict",
            headers=self.headers,
            json={"ticket_subject": question[:80], "ticket_description": question},
        )

    def _rag(self) -> None:
        self.client.post(
            f"/v1/rag/{self.audience}/search",
            name="POST /v1/rag/[audience]/search",
            headers=self.headers,
            json={"query": random.choice(QUESTIONS[self.audience])},
        )

    def _chat(self) -> None:
        self.client.post(
            "/v1/chat",
            name="POST /v1/chat",
            headers=self.headers,
            json={"message": random.choice(QUESTIONS[self.audience])},
            timeout=120,
        )

    def _profile(self) -> None:
        message = "Show my profile" if self.audience == "student" else "Show my job title"
        self.client.post(
            "/v1/chat",
            name="POST /v1/chat (profile)",
            headers=self.headers,
            json={"message": message},
        )

    @task
    def exercise_selected_profile(self) -> None:
        if LOAD_PROFILE == "router":
            self._router()
            return
        if LOAD_PROFILE == "rag":
            self._rag()
            return
        if LOAD_PROFILE == "chat":
            self._chat()
            return
        random.choices(
            (self._chat, self._router, self._rag, self._profile),
            weights=(5, 2, 2, 1),
            k=1,
        )[0]()
