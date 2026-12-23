"""Login, signup, password and session checks: what must be refused, and what must end a session."""

import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from src import accounts
from src.core import config
from src.main import app
from tests.test_accounts import CLINIC, H, copy

EMAIL, PASSWORD, NEW = "owner@example.com", "correct horse", "battery staple 9"


def post(c, path, body, method="POST"):
    # json.dumps escapes broken characters (\\ud800), as a crafted request would. httpx refuses to.
    headers = {**H, "Content-Type": "application/json"}
    return c.request(method, path, content=json.dumps(body), headers=headers)


@pytest.fixture
def client(isolated):
    # raise_server_exceptions=False: a crash shows up as the 500 a browser would get.
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


@pytest.fixture
def owner(client):
    assert post(client, "/api/signup", CLINIC).status_code == 200
    return client


def login(c, password=PASSWORD, email=EMAIL):
    return post(c, "/api/login", {"email": email, "password": password})


def patch_me(c, **body):
    return post(c, "/api/me", body, method="PATCH")


def change(c, new, current=PASSWORD):
    return patch_me(c, current_password=current, new_password=new)


# --- Passwords ---


@pytest.mark.parametrize(
    "password",
    [
        "short",
        "        ",  # only spaces
        "aaaaaaaaaa",
        "password",
        "Password123",
        "12345678",
        "9876500001",  # their own WhatsApp number, printed on every bill
        "owner@example.com",
        "x" * 201,
        "bad\ud800password",
        "bad\x00password",
    ],
)
def test_signup_refuses_a_weak_or_unusable_password(client, password):
    r = post(client, "/api/signup", copy(CLINIC, **{"user.password": password}))
    assert r.status_code == 422, r.text
    assert r.json()["fields"]["user.password"]


@pytest.mark.parametrize(
    "password", ["पासवर्ड मेरा", "four plain words here", "Tr0ub4dor", "long words " * 18]
)
def test_signup_accepts_a_good_password_and_it_logs_in(client, password):
    r = post(client, "/api/signup", copy(CLINIC, **{"user.password": password}))
    assert r.status_code == 200, r.text
    assert login(client, password).status_code == 200


@pytest.mark.parametrize(
    "new", ["bad\ud800password", "", "short", "password123", "        ", "x" * 201, EMAIL, PASSWORD]
)
def test_change_password_refuses_a_bad_new_password(owner, new):
    """201 characters used to be saved, and then login (200 at most) could never accept it."""
    r = change(owner, new)
    assert r.status_code == 422, r.text
    assert r.json()["fields"]["new_password"]
    assert login(owner).status_code == 200  # the old one still works


def test_a_bad_name_does_not_change_the_password_halfway(owner):
    r = patch_me(owner, name="x", current_password=PASSWORD, new_password=NEW)
    assert r.status_code == 422
    assert login(owner).status_code == 200


# --- Sessions ---


def test_changing_the_password_logs_out_every_other_device(owner):
    with TestClient(app) as other:
        assert login(other).status_code == 200
        assert change(owner, NEW).status_code == 200
        assert other.get("/api/me").status_code == 401
        assert owner.get("/api/me").status_code == 200  # the device that changed it stays
        assert login(other).status_code == 401
        assert login(other, NEW).status_code == 200


def test_changing_only_the_name_keeps_other_devices(owner):
    with TestClient(app) as other:
        assert login(other).status_code == 200
        assert patch_me(owner, name="Asha R").status_code == 200
        assert other.get("/api/me").status_code == 200


def test_logging_in_again_ends_the_session_it_replaces(owner, raw):
    old = owner.cookies[accounts.COOKIE]
    assert login(owner).status_code == 200
    assert owner.cookies[accounts.COOKIE] != old
    with TestClient(app) as other:
        other.cookies.set(accounts.COOKIE, old)
        assert other.get("/api/me").status_code == 401


@pytest.mark.parametrize("path", ["/api/me", "/api/admin/businesses"])
def test_a_garbled_cookie_is_a_401_not_a_crash(client, path):
    for name in (accounts.COOKIE, accounts.ADMIN_COOKIE):
        r = client.get(path, headers={"Cookie": f"{name}=abc.\xe9\xe9".encode("latin-1")})
        assert r.status_code == 401, r.text


# --- Guessing the current password from a logged-in browser ---


@pytest.mark.parametrize("where", ["profile", "whatsapp"])
def test_five_wrong_current_passwords_lock(owner, monkeypatch, where):
    def attempt(password):
        if where == "profile":
            return change(owner, NEW, current=password)
        return post(
            owner,
            "/api/settings/owner-whatsapp",
            {"new_whatsapp": "9876500009", "password": password},
        )

    codes = [attempt("wrong password").status_code for _ in range(5)]
    assert codes == [401, 401, 401, 401, 429]
    r = attempt(PASSWORD)  # even the right one, until the lock ends
    assert r.status_code == 429 and r.json()["code"] == "LOCKED"
    later = config.now() + timedelta(minutes=16)
    monkeypatch.setattr(config, "now", lambda: later)
    assert attempt(PASSWORD).status_code == 200


def test_the_right_current_password_resets_the_count(owner):
    for _ in range(4):
        assert change(owner, NEW, current="wrong password").status_code == 401
    assert change(owner, NEW).status_code == 200
    assert login(owner, "wrong password").status_code == 401  # 1 of 5, not the 5th


# --- Names, emails and odd input ---


@pytest.mark.parametrize(
    "name", ["Asha\ud800Rao", "  ", " a ", "\u200b\u200b", "Asha\x00Rao", "x" * 81]
)
def test_signup_refuses_an_empty_or_broken_name(client, name):
    r = post(client, "/api/signup", copy(CLINIC, **{"user.name": name}))
    assert r.status_code == 422, r.text
    assert r.json()["fields"]["user.name"]


@pytest.mark.parametrize(
    "email",
    ["plain", "a@b", "a b@example.com", "a@example..com", "a@example.com.", ".a@example.com",
     "a@-example.com", "a,b@example.com", "<a@example.com>", "a\x00@example.com", "a@exam\ud800ple.com"],
)  # fmt: skip
def test_signup_refuses_a_broken_email(client, email):
    r = post(client, "/api/signup", copy(CLINIC, **{"user.email": email}))
    assert r.status_code == 422, r.text
    assert r.json()["fields"]["user.email"]


@pytest.mark.parametrize(
    "email", ["a.b+test@mail.example.co.in", "o'neil@example.com", "  X_1@Example.com "]
)
def test_signup_accepts_ordinary_emails(client, email):
    assert post(client, "/api/signup", copy(CLINIC, **{"user.email": email})).status_code == 200
    assert login(client, email=email.strip().upper()).status_code == 200


@pytest.mark.parametrize(("bad", "status"), [("a\ud800b", 422), ("a\x00b", 401)])
def test_login_with_broken_text_is_refused_not_a_crash(client, monkeypatch, bad, status):
    """Postgres refuses the second one in a query, so without a check it was a 500 there."""
    monkeypatch.setenv("ADMIN_PASSWORD", "a-long-admin-password")
    assert login(client, password=bad).status_code == status
    assert login(client, email=f"{bad}@example.com").status_code == status
    assert post(client, "/api/admin/login", {"password": bad}).status_code == status


def test_overlong_passwords_are_refused_everywhere(owner):
    long = "x" * 5000
    assert change(owner, NEW, current=long).status_code == 422
    r = post(
        owner,
        "/api/settings/owner-whatsapp",
        {"new_whatsapp": "9876500009", "password": long},
    )
    assert r.status_code == 422
