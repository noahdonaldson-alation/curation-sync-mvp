import logging

import pytest
import requests
import responses
from responses import matchers

from curation_sync.alation_client import COLUMN_PATH, TABLE_PATH, AlationClient
from curation_sync.config import ObjectRef
from curation_sync.errors import AlationAuthError, AlationError, AlationNotFoundError
from curation_sync.models import ObjectInfo
from tests.conftest import TOKEN

BASE = "https://lab.example.test"
VIEW = {"id": 11, "key": "1.VIEW_SCHEMA.vw_member_summary", "name": "vw_member_summary",
        "ds_id": 1, "table_type": "VIEW"}
OBJ = ObjectInfo(id=11, key=VIEW["key"], name="vw_member_summary", schema="VIEW_SCHEMA", ds_id=1)


def column(name, desc=None, table_id=11):
    return {"id": f"col-{name}", "key": f"1.VIEW_SCHEMA.vw_member_summary.{name}",
            "name": name, "description": desc, "table_id": table_id}


@pytest.fixture
def sleeps():
    return []


@pytest.fixture
def client(sleeps):
    return AlationClient(BASE, TOKEN, env_name="lab", max_retries=2, page_size=2,
                         sleep=sleeps.append)


@responses.activate
def test_sends_token_header(client):
    responses.get(BASE + TABLE_PATH, json=[VIEW],
                  match=[matchers.header_matcher({"TOKEN": TOKEN})])
    assert client.find_object(ObjectRef(1, "VIEW_SCHEMA", "vw_member_summary")).id == 11


@responses.activate
def test_find_object_case_insensitive_and_schema_from_key(client):
    other = {**VIEW, "id": 12, "key": "1.OTHER.vw_member_summary"}
    responses.get(BASE + TABLE_PATH, json=[other, VIEW])
    responses.get(BASE + TABLE_PATH, json=[])
    info = client.find_object(ObjectRef(1, "view_schema", "VW_MEMBER_SUMMARY"))
    assert (info.id, info.schema, info.table_type) == (11, "VIEW_SCHEMA", "VIEW")


@responses.activate
def test_find_object_not_found_names_lookup_key(client):
    responses.get(BASE + TABLE_PATH, json=[])
    with pytest.raises(AlationNotFoundError, match=r"1\.VIEW_SCHEMA\.missing"):
        client.find_object(ObjectRef(1, "VIEW_SCHEMA", "missing"))


@responses.activate
def test_find_object_ambiguous(client):
    responses.get(BASE + TABLE_PATH, json=[
        {**VIEW, "id": 1, "key": "1.S.T", "name": "T", "schema_name": "S"},
        {**VIEW, "id": 2, "key": "1.s.t", "name": "t", "schema_name": "s"},
    ])
    responses.get(BASE + TABLE_PATH, json=[])
    with pytest.raises(AlationError, match="ambiguous"):
        client.find_object(ObjectRef(1, "S", "t"))


@responses.activate
def test_pagination(client):
    pages = [[column("a", "A"), column("b")], [column("c", "C"), column("d")], [column("e")]]
    for skip, page in zip((0, 2, 4), pages, strict=True):
        responses.get(BASE + COLUMN_PATH, json=page, match=[matchers.query_param_matcher(
            {"ds_id": "1", "table_id": "11", "limit": "2", "skip": str(skip)})])
    cols = client.list_columns(OBJ)
    assert [c.name for c in cols] == ["a", "b", "c", "d", "e"]
    assert cols[0].key == "1.VIEW_SCHEMA.vw_member_summary.a"
    assert cols[0].description == "A" and cols[1].description is None


@responses.activate
def test_pagination_stops_on_empty_page(client):
    responses.get(BASE + COLUMN_PATH, json=[column("a"), column("b")])
    responses.get(BASE + COLUMN_PATH, json=[])
    assert len(client.list_columns(OBJ)) == 2
    assert len(responses.calls) == 2


@responses.activate
def test_columns_filtered_client_side_when_server_ignores_table_id(client, caplog):
    responses.get(BASE + COLUMN_PATH, json=[column("a"), column("x", table_id=99)])
    responses.get(BASE + COLUMN_PATH, json=[])
    with caplog.at_level(logging.WARNING):
        cols = client.list_columns(OBJ)
    assert [c.name for c in cols] == ["a"]
    assert "ignored table_id" in caplog.text


@responses.activate
def test_name_derived_from_key_when_missing(client):
    row = column("a")
    del row["name"]
    responses.get(BASE + COLUMN_PATH, json=[row])
    assert client.list_columns(OBJ)[0].name == "a"


@responses.activate
def test_paging_that_does_not_advance_is_an_error(client):
    responses.get(BASE + COLUMN_PATH, json=[column("a"), column("b")])  # same page forever
    with pytest.raises(AlationError, match="not advancing"):
        client.list_columns(OBJ)


@pytest.mark.parametrize("status", [429, 503])
@responses.activate
def test_retry_then_success(client, sleeps, status):
    responses.get(BASE + TABLE_PATH, status=status)
    responses.get(BASE + TABLE_PATH, json=[VIEW])
    assert client.find_object(ObjectRef(1, "VIEW_SCHEMA", "vw_member_summary")).id == 11
    assert len(sleeps) == 1


@responses.activate
def test_retry_after_is_honored(client, sleeps):
    responses.get(BASE + TABLE_PATH, status=429, headers={"Retry-After": "7"})
    responses.get(BASE + TABLE_PATH, json=[VIEW])
    client.find_object(ObjectRef(1, "VIEW_SCHEMA", "vw_member_summary"))
    assert sleeps == [7.0]


@responses.activate
def test_retries_exhausted(client, sleeps):
    responses.get(BASE + TABLE_PATH, status=503)
    with pytest.raises(AlationError, match="503"):
        client.find_object(ObjectRef(1, "VIEW_SCHEMA", "vw_member_summary"))
    assert len(sleeps) == 2 and len(responses.calls) == 3


@responses.activate
def test_connection_error_retried_then_raised(client, sleeps):
    responses.get(BASE + TABLE_PATH, body=requests.ConnectionError("refused"))
    with pytest.raises(AlationError, match="cannot reach"):
        client.find_object(ObjectRef(1, "VIEW_SCHEMA", "vw_member_summary"))
    assert len(sleeps) == 2


@pytest.mark.parametrize("status", [401, 403])
@responses.activate
def test_auth_errors_not_retried(client, sleeps, status):
    responses.get(BASE + TABLE_PATH, status=status)
    with pytest.raises(AlationAuthError, match="check ALATION_API_TOKEN for environment 'lab'"):
        client.find_object(ObjectRef(1, "VIEW_SCHEMA", "vw_member_summary"))
    assert sleeps == []


@responses.activate
def test_404_endpoint(client):
    responses.get(BASE + TABLE_PATH, status=404)
    with pytest.raises(AlationNotFoundError):
        client.find_object(ObjectRef(1, "VIEW_SCHEMA", "vw_member_summary"))


@responses.activate
def test_non_list_response_is_an_api_error(client):
    responses.get(BASE + TABLE_PATH, json={"results": []})
    with pytest.raises(AlationError, match="expected a JSON list"):
        client.find_object(ObjectRef(1, "VIEW_SCHEMA", "vw_member_summary"))


@responses.activate
def test_token_never_logged(client, caplog):
    # Full DEBUG logging of requests, params and bodies must never include the token.
    responses.get(BASE + TABLE_PATH, status=503)
    responses.get(BASE + TABLE_PATH, json=[VIEW])
    responses.get(BASE + COLUMN_PATH, json=[column("a", "desc")])
    with caplog.at_level(logging.DEBUG, logger="curation_sync"):
        info = client.find_object(ObjectRef(1, "VIEW_SCHEMA", "vw_member_summary"))
        client.list_columns(info)
    assert caplog.records
    assert TOKEN not in caplog.text


@responses.activate
def test_ssl_error_fails_fast_with_remediation(client, sleeps):
    responses.get(BASE + TABLE_PATH, body=requests.exceptions.SSLError(
        "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local "
        "issuer certificate (_ssl.c:1010)"))
    with pytest.raises(AlationError) as excinfo:
        client.find_object(ObjectRef(1, "VIEW_SCHEMA", "vw_member_summary"))
    msg = str(excinfo.value)
    assert "make_ca_bundle.sh" in msg and "ALATION_VERIFY_SSL" in msg and ".env.lab" in msg
    assert "unable to get local issuer certificate" in msg
    assert sleeps == [] and len(responses.calls) == 1  # not retried


@responses.activate
def test_dotted_schema_derived_from_key(client):
    row = {"id": 5, "key": "109.ALATION_EDW.ND_INSUR_CURATION.VW_MEMBER_CLAIMS",
           "name": "VW_MEMBER_CLAIMS", "ds_id": 109}
    responses.get(BASE + TABLE_PATH, json=[row])
    info = client.find_object(ObjectRef(109, "ALATION_EDW.ND_INSUR_CURATION", "vw_member_claims"))
    assert info.schema == "ALATION_EDW.ND_INSUR_CURATION"
