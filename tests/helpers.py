from fastapi.testclient import TestClient


def browser(app) -> TestClient:
    """A separate browser session with its own cookie jar."""
    return TestClient(app, follow_redirects=False)


def login(client: TestClient, username: str, password: str):
    return client.post("/login", data={"username": username, "password": password})
