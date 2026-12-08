import json
from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient

from app import directory

SAMPLE = Path(__file__).parent / "data" / "sample_get_help.json"


def browser(app) -> TestClient:
    """A separate browser session with its own cookie jar."""
    return TestClient(app, follow_redirects=False)


def login(client: TestClient, username: str, password: str):
    return client.post("/login", data={"username": username, "password": password})


def load_sample(conn):
    """Load the made-up test directory."""
    records = directory.features_from_pages([json.loads(SAMPLE.read_text())])
    return directory.load_directory(conn, records, "test", datetime(2026, 12, 8, 12, 0))
