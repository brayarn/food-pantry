import json
from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient

from app import directory
from app.llm import Generation, ModelUnavailable

SAMPLE = Path(__file__).parent / "data" / "sample_get_help.json"


def browser(app) -> TestClient:
    """A separate browser session with its own cookie jar."""
    return TestClient(app, follow_redirects=False)


def login(client: TestClient, username: str, password: str):
    return client.post("/login", data={"username": username, "password": password})


class FakeWriter:
    """Stands in for the vLLM server: returns fixed text and records prompts."""

    def __init__(self, text="Go to Test Pantry Alpha on Saturday at 9:00 AM.", fail=False):
        self.text, self.fail, self.calls = text, fail, []

    def write(self, messages):
        self.calls.append(messages)
        if self.fail:
            raise ModelUnavailable("connection refused")
        return Generation(text=self.text, model="fake-model", latency_ms=1234, completion_tokens=42)


def load_sample(conn):
    """Load the made-up test directory."""
    records = directory.features_from_pages([json.loads(SAMPLE.read_text())])
    return directory.load_directory(conn, records, "test", datetime(2026, 12, 8, 12, 0))
