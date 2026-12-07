"""Password hashing, input rules, and session tokens.

Passwords use bcrypt (slow and salted, per Lecture 14). The bcrypt library is
used directly because passlib is unmaintained and breaks with bcrypt 4.1+.
"""

import hashlib
import re
import secrets

import bcrypt

USERNAME_RE = re.compile(r"^[a-z0-9_.-]{3,32}$")
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_BYTES = 72  # bcrypt ignores everything past 72 bytes


class ValidationError(ValueError):
    """Input that breaks the username or password rules."""


def normalize_username(username: str) -> str:
    return username.strip().lower()


def validate_username(username: str) -> str:
    name = normalize_username(username)
    if not USERNAME_RE.fullmatch(name):
        raise ValidationError(
            "Usernames are 3-32 characters: letters, digits, '.', '_' or '-'."
        )
    return name


def validate_password(password: str) -> str:
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValidationError(
            f"Passwords must be at least {MIN_PASSWORD_LENGTH} characters."
        )
    if len(password.encode("utf-8")) > MAX_PASSWORD_BYTES:
        raise ValidationError(
            f"Passwords must be at most {MAX_PASSWORD_BYTES} bytes."
        )
    return password


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(
            password.encode("utf-8")[:MAX_PASSWORD_BYTES],
            password_hash.encode("ascii"),
        )
    except ValueError:
        return False


# Checked against when the username does not exist, so a failed login takes
# about as long either way and timing does not reveal which usernames exist.
DUMMY_PASSWORD_HASH = hash_password(secrets.token_urlsafe(16))


def new_session_token() -> str:
    """A random, unguessable token for the session cookie."""
    return secrets.token_urlsafe(32)


def hash_session_token(token: str) -> str:
    """What the database stores instead of the raw token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
