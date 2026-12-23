"""What a name, an email and a new password may look like (issue #100).

Only for new values: login never uses these rules, so an owner whose saved password or email is older
than a rule can still log in. The web app repeats the password rules in `frontend/app/src/lib/account.ts`
to answer while the owner types; this file decides.
"""

import re
import unicodedata

MIN_PASSWORD = 8
MAX_PASSWORD = 200  # login refuses longer ones, so a longer one must never be saved
MIN_NAME, MAX_NAME = 2, 80

_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
_ATOM = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+"
_EMAIL = re.compile(rf"{_ATOM}(?:\.{_ATOM})*@(?:{_LABEL}\.)+[A-Za-z][A-Za-z0-9-]*[A-Za-z0-9]")

# The start of the most guessed passwords. "Password", "password123" and "password@1" are all refused.
_COMMON = (
    "password", "passw0rd", "passwd", "pass", "qwerty", "qwertyuiop", "asdfghjkl", "zxcvbnm",
    "welcome", "letmein", "iloveyou", "admin", "administrator", "login", "user", "test", "demo",
    "guest", "abc", "abcd", "abcdefgh", "india", "bharat", "catalyst", "clinic", "doctor",
    "dentist", "wholesale",
)  # fmt: skip


def readable(text: str) -> bool:
    """False for control characters (Postgres refuses to store NUL) and half-characters
    (surrogates, which can't be encoded). Either one would otherwise end in a 500."""
    return not any(unicodedata.category(c) in ("Cc", "Cs") for c in text)


def valid_email(email: str) -> bool:
    return _EMAIL.fullmatch(email.strip()) is not None


def clean_name(name: str) -> str:
    """The name to save. Raises ValueError with a sentence for the page."""
    name = name.strip()
    visible = sum(unicodedata.category(c)[0] not in "CZ" for c in name)
    if visible < MIN_NAME or len(name) > MAX_NAME:
        raise ValueError(f"Name must be between {MIN_NAME} and {MAX_NAME} characters.")
    if not readable(name):
        raise ValueError("That name has a character we can't read. Please type it again.")
    return name


def password_problem(password: str, email: str = "") -> str | None:
    """Why this can't be a new password, as one sentence for the page, or None when it's fine."""
    if len(password) < MIN_PASSWORD:
        return f"Choose a password of at least {MIN_PASSWORD} characters."
    if len(password) > MAX_PASSWORD:
        return f"Choose a password of at most {MAX_PASSWORD} characters."
    if not readable(password):
        return "That password has a character we can't read. Please type it again."
    if re.fullmatch(r"[\d\W_]+", password):
        return "Use some letters in your password too."
    low = password.lower()
    if email and low in (email.strip().lower(), email.strip().lower().partition("@")[0]):
        return "Don't use your email as your password."
    if len(set(low)) < 4 or re.sub(r"[\d\W_]+$", "", low) in _COMMON:
        return "That password is too easy to guess. Try three or four words together."
    return None
