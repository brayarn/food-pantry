from sqlalchemy import insert, select

from app import accounts
from app.cli import create_admin, latency_report
from app.db import referral_sheets, users, utcnow


def scripted(*answers):
    """A stand-in for input()/getpass() that replays the given answers."""
    it = iter(answers)
    return lambda _prompt: next(it)


def run(engine, *answers):
    messages = []
    replay = scripted(*answers)
    code = create_admin(engine, ask=replay, ask_secret=replay, out=messages.append)
    return code, messages


def test_creates_admin_with_hashed_password(engine):
    code, messages = run(engine, "boss", "correct horse", "correct horse")
    assert code == 0
    assert "Created admin account 'boss'." in messages
    with engine.connect() as conn:
        row = conn.execute(select(users)).one()
    assert row.role == "admin"
    assert row.password_hash != "correct horse"


def test_refuses_when_an_admin_exists(engine):
    with engine.begin() as conn:
        accounts.create_user(conn, "boss", "correct horse", "admin")
    code, messages = run(engine)  # must not prompt at all
    assert code == 1
    assert "already exists" in messages[0]
    with engine.connect() as conn:
        assert len(conn.execute(select(users)).all()) == 1


def test_retries_after_mismatched_passwords(engine):
    code, messages = run(
        engine,
        "boss", "correct horse", "typo horse",
        "boss", "correct horse", "correct horse",
    )
    assert code == 0
    assert "Passwords did not match. Try again." in messages


def test_gives_up_after_three_bad_attempts(engine):
    code, _ = run(engine, *(["boss", "short", "short"] * 3))
    assert code == 1
    with engine.connect() as conn:
        assert conn.execute(select(users)).first() is None


def test_latency_report_with_no_sheets(engine):
    assert "No model replies yet" in latency_report(engine)


def test_latency_report_summarizes_saved_sheets(engine):
    with engine.begin() as conn:
        user = accounts.create_user(conn, "alice", "alice password", "user")
        for latency_ms, tokens, problems in [
            (4000, 80, "[]"),
            (6000, 90, '["Phone number (555) 010-9999 is not in the directory."]'),
            (8000, 100, "[]"),
        ]:
            conn.execute(
                insert(referral_sheets).values(
                    user_id=user.id, created_at=utcnow(), area="20747", weekday=5,
                    start_min=540, end_min=720, facts_json="[]", model_text="x",
                    model_name="tiny-model", check_problems_json=problems,
                    latency_ms=latency_ms, completion_tokens=tokens,
                )
            )
    report = latency_report(engine)
    assert "Model replies measured: 3 (model: tiny-model)" in report
    assert "median 6.0 s" in report
    assert "min 4.0 s, max 8.0 s" in report
    assert "median 15.0 tokens/s" in report  # 20, 15, 12.5 tokens/s
    assert "flagged by the output check before review: 1 of 3 (33%)" in report
