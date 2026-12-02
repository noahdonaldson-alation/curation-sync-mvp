import logging
from urllib.parse import parse_qs

import pytest
import responses
from responses import matchers

from curation_sync.alation_client import OAUTH_TOKEN_PATH, TABLE_PATH, AlationClient
from curation_sync.config import ObjectRef
from curation_sync.errors import AlationAuthError
from tests.conftest import ACCESS_TOKEN, CLIENT_ID, CLIENT_SECRET

BASE = "https://lab.example.test"
VIEW = {"id": 11, "key": "1.VIEW_SCHEMA.vw_member_summary", "name": "vw_member_summary",
        "ds_id": 1, "table_type": "VIEW"}
REF = ObjectRef(1, "VIEW_SCHEMA", "vw_member_summary")
BEARER = {"Authorization": f"Bearer {ACCESS_TOKEN}"}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def client(clock):
    return AlationClient(BASE, client_id=CLIENT_ID, client_secret=CLIENT_SECRET, env_name="lab",
                         max_retries=2, page_size=50, sleep=lambda _: None, clock=clock)


def token_ok(token=ACCESS_TOKEN, expires_in=3600):
    return responses.post(BASE + OAUTH_TOKEN_PATH,
                          json={"access_token": token, "expires_in": expires_in,
                                "token_type": "bearer"})


def table_ok(token=ACCESS_TOKEN):
    return responses.get(BASE + TABLE_PATH, json=[VIEW],
                         match=[matchers.header_matcher({"Authorization": f"Bearer {token}"})])


@responses.activate
def test_token_request_is_client_credentials_form(client):
    token_ok()
    table_ok()
    client.find_object(REF)
    req = responses.calls[0].request
    assert req.headers["Content-Type"] == "application/x-www-form-urlencoded"
    assert parse_qs(req.body) == {"grant_type": ["client_credentials"],
                                  "client_id": [CLIENT_ID], "client_secret": [CLIENT_SECRET]}
    assert "TOKEN" not in responses.calls[1].request.headers


@responses.activate
def test_token_reused_until_near_expiry(client, clock):
    token_ok(expires_in=3600)
    table_ok()
    client.find_object(REF)
    clock.now += 3000          # still inside lifetime minus refresh margin
    client.find_object(REF)
    assert sum(OAUTH_TOKEN_PATH in c.request.url for c in responses.calls) == 1


@responses.activate
def test_token_refreshed_before_expiry(client, clock):
    token_ok("first", expires_in=3600)
    responses.get(BASE + TABLE_PATH, json=[VIEW])
    client.find_object(REF)
    clock.now += 3550          # within the 60s refresh margin
    responses.replace(responses.POST, BASE + OAUTH_TOKEN_PATH,
                      json={"access_token": "second", "expires_in": 3600})
    client.find_object(REF)
    assert responses.calls[-1].request.headers["Authorization"] == "Bearer second"


@responses.activate
def test_401_refreshes_token_once_then_succeeds(client):
    responses.post(BASE + OAUTH_TOKEN_PATH, json={"access_token": "stale", "expires_in": 3600})
    responses.post(BASE + OAUTH_TOKEN_PATH, json={"access_token": ACCESS_TOKEN, "expires_in": 3600})
    responses.get(BASE + TABLE_PATH, status=401,
                  match=[matchers.header_matcher({"Authorization": "Bearer stale"})])
    table_ok()
    assert client.find_object(REF).id == 11


@responses.activate
def test_401_after_refresh_is_auth_error(client):
    token_ok()
    responses.get(BASE + TABLE_PATH, status=401)
    with pytest.raises(AlationAuthError, match="ALATION_CLIENT_ID / ALATION_CLIENT_SECRET"):
        client.find_object(REF)
    assert sum(OAUTH_TOKEN_PATH in c.request.url for c in responses.calls) == 2


@pytest.mark.parametrize("status", [400, 401])
@responses.activate
def test_bad_client_credentials(client, status):
    responses.post(BASE + OAUTH_TOKEN_PATH, status=status, json={"error": "invalid_client"})
    with pytest.raises(AlationAuthError, match="OAuth token request -> HTTP"):
        client.find_object(REF)
    assert len(responses.calls) == 1  # no retry, no API call without a token


@responses.activate
def test_token_response_without_access_token(client):
    responses.post(BASE + OAUTH_TOKEN_PATH, json={"token_type": "bearer"})
    with pytest.raises(AlationAuthError, match="access_token"):
        client.find_object(REF)


@responses.activate
def test_token_endpoint_5xx_is_retried(client):
    responses.post(BASE + OAUTH_TOKEN_PATH, status=503)
    token_ok()
    table_ok()
    assert client.find_object(REF).id == 11


@responses.activate
def test_secret_and_access_token_never_logged(client, caplog):
    token_ok()
    table_ok()
    with caplog.at_level(logging.DEBUG, logger="curation_sync"):
        client.find_object(REF)
    assert "OAuth access token obtained" in caplog.text
    assert CLIENT_SECRET not in caplog.text and ACCESS_TOKEN not in caplog.text


def test_requires_some_credentials():
    with pytest.raises(ValueError):
        AlationClient(BASE)
