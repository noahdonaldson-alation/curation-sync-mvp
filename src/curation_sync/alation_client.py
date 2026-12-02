"""Alation HTTP client: auth, retries, paging, column description PATCH + job polling.

Auth is either OAuth 2.0 client credentials (M2M: client id + secret -> short-lived
bearer token, refreshed before expiry and once on 401) or a static API access token.
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable, Iterator
from typing import Any

import requests

from curation_sync.config import Config, ObjectRef
from curation_sync.errors import AlationAuthError, AlationError, AlationNotFoundError
from curation_sync.logging_setup import LOGGER_NAME, add_secret
from curation_sync.models import ColumnRecord, ObjectInfo

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Alation API constants (SPEC §8). UNVERIFIED until `check -vv` runs against the
# lab tenant. If reality differs, fix it here and record it in README "API notes".
# ---------------------------------------------------------------------------
AUTH_HEADER = "TOKEN"                     # static API access token mode
OAUTH_TOKEN_PATH = "/oauth/v2/token/"     # client-credentials grant, form-encoded
OAUTH_GRANT_TYPE = "client_credentials"
OAUTH_AUTH_HEADER = "Authorization"       # value: "Bearer <access_token>"
F_ACCESS_TOKEN = "access_token"
F_EXPIRES_IN = "expires_in"
TABLE_PATH = "/integration/v2/table/"
COLUMN_PATH = "/integration/v2/column/"

P_DS_ID = "ds_id"
P_LIMIT = "limit"
P_SKIP = "skip"
P_SCHEMA_NAME = "schema_name"
P_NAME = "name"
P_TABLE_ID = "table_id"

F_ID = "id"
F_KEY = "key"
F_NAME = "name"
F_DESCRIPTION = "description"
F_SCHEMA_NAME = "schema_name"
F_TABLE_ID = "table_id"
F_TABLE_TYPE = "table_type"
F_DS_ID = "ds_id"

# Writes (Integration v2 column PATCH needs Alation 2025.3+; async -> job id)
JOB_PATH = "/api/v1/bulk_metadata/job/"
P_JOB_ID = "id"
F_JOB_ID = "job_id"
F_JOB_STATUS = "status"
F_JOB_MSG = "msg"
F_JOB_RESULT = "result"
JOB_SUCCESS = "successful"
JOB_FAILED = "failed"
# ---------------------------------------------------------------------------

RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
BACKOFF_BASE_SECONDS = 1.0
BACKOFF_CAP_SECONDS = 30.0
BODY_LOG_CHARS = 500
TOKEN_REFRESH_MARGIN_SECONDS = 60
DEFAULT_TOKEN_LIFETIME_SECONDS = 3600


class AlationClient:
    def __init__(
        self,
        base_url: str,
        token: str | None = None,
        *,
        client_id: str | None = None,
        client_secret: str | None = None,
        env_name: str = "default",
        verify_ssl: bool | str = True,
        timeout: float = 30,
        max_retries: int = 4,
        page_size: int = 500,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if client_id and client_secret:
            self.auth_mode = "oauth"
        elif token:
            self.auth_mode = "token"
        else:
            raise ValueError("need client_id + client_secret, or token")
        self.base_url = base_url.rstrip("/")
        self.env_name = env_name
        self.timeout = timeout
        self.max_retries = max_retries
        self.page_size = page_size
        self._sleep = sleep
        self._clock = clock
        self._client_id = client_id
        self._client_secret = client_secret
        self._access_token: str | None = None
        self._token_expires_at = 0.0
        self._session = requests.Session()
        self._session.headers["Accept"] = "application/json"
        if self.auth_mode == "token":
            self._session.headers[AUTH_HEADER] = token  # type: ignore[assignment]
        self._session.verify = verify_ssl

    @classmethod
    def from_config(cls, cfg: Config) -> AlationClient:
        return cls(
            cfg.base_url,
            cfg.token or None,
            client_id=cfg.client_id or None,
            client_secret=cfg.client_secret or None,
            env_name=cfg.env_name,
            verify_ssl=cfg.verify_ssl,
            timeout=cfg.run.timeout_seconds,
            max_retries=cfg.run.max_retries,
            page_size=cfg.run.page_size,
        )

    # -- read API -----------------------------------------------------------

    def find_object(self, ref: ObjectRef) -> ObjectInfo:
        """Resolve a table or view by data source, schema and name (case-insensitive)."""
        lookup = f"{ref.ds_id}.{ref.schema}.{ref.object}"
        params = {P_DS_ID: ref.ds_id, P_SCHEMA_NAME: ref.schema, P_NAME: ref.object}
        rows = list(self._paged(TABLE_PATH, params))
        matches = [
            row for row in rows
            if str(row.get(F_NAME, "")).casefold() == ref.object.casefold()
            and _schema_of(row).casefold() == ref.schema.casefold()
        ]
        if len(rows) != len(matches):
            log.debug("table lookup %s: %d rows returned, %d match after client-side filter",
                      lookup, len(rows), len(matches))
        if len(matches) > 1:
            exact = [r for r in matches
                     if r.get(F_NAME) == ref.object and _schema_of(r) == ref.schema]
            if len(exact) != 1:
                keys = ", ".join(str(r.get(F_KEY)) for r in matches)
                raise AlationError(f"{lookup} is ambiguous in Alation: {keys}")
            matches = exact
        if not matches:
            raise AlationNotFoundError(f"object not found in Alation: {lookup}")
        return _object_info(matches[0], ref.ds_id)

    def list_columns(self, obj: ObjectInfo) -> list[ColumnRecord]:
        params = {P_DS_ID: obj.ds_id, P_TABLE_ID: obj.id}
        columns: list[ColumnRecord] = []
        skipped = 0
        for row in self._paged(COLUMN_PATH, params):
            # Defensive: if the server ignores table_id, keep only this object's columns.
            if F_TABLE_ID in row and row[F_TABLE_ID] != obj.id:
                skipped += 1
                continue
            columns.append(_column_record(row))
        if skipped:
            log.warning("column endpoint ignored %s filter; dropped %d rows client-side",
                        P_TABLE_ID, skipped)
        log.info("%s: %d columns", obj.key, len(columns))
        return columns

    # -- plumbing -------------------------------------------------------------

    # -- write API ------------------------------------------------------------

    def patch_column_descriptions(self, ds_id: int, items: list[dict[str, str]]) -> int:
        """PATCH one batch of {key, description}; returns the async job id."""
        resp = self.request("PATCH", COLUMN_PATH, params={P_DS_ID: ds_id}, json=items)
        try:
            return int(resp.json()[F_JOB_ID])
        except (ValueError, KeyError, TypeError) as exc:
            raise AlationError(
                f"PATCH {COLUMN_PATH}: no {F_JOB_ID!r} in response: {resp.text[:200]}"
            ) from exc

    def wait_for_job(self, job_id: int, timeout: float, poll: float) -> dict[str, Any]:
        """Poll the job until it is successful or failed; returns the final job body."""
        deadline = self._clock() + timeout
        while True:
            body = self.request("GET", JOB_PATH, params={P_JOB_ID: job_id}).json()
            status = str(body.get(F_JOB_STATUS, "")).lower()
            log.debug("job %s status=%s", job_id, status)
            if status in (JOB_SUCCESS, JOB_FAILED):
                return body
            if self._clock() >= deadline:
                raise AlationError(f"job {job_id} still '{status}' after {timeout:.0f}s")
            self._sleep(poll)

    def _paged(self, path: str, params: dict[str, Any]) -> Iterator[dict[str, Any]]:
        skip = 0
        seen: set[Any] = set()
        while True:
            page = self._get_list(path, {**params, P_LIMIT: self.page_size, P_SKIP: skip})
            # Guard against a server that ignores skip: a repeated row means no progress.
            ids = {row.get(F_ID, row.get(F_KEY)) for row in page}
            if ids & seen:
                raise AlationError(f"GET {path}: paging is not advancing ({P_SKIP} ignored?)")
            seen |= ids
            yield from page
            if len(page) < self.page_size:
                return
            skip += len(page)

    def _get_list(self, path: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        data = self.request("GET", path, params=params).json()
        if isinstance(data, list):
            return data
        raise AlationError(f"GET {path}: expected a JSON list, got {type(data).__name__}")

    # -- auth -----------------------------------------------------------------

    def _auth_headers(self) -> dict[str, str]:
        if self.auth_mode != "oauth":
            return {}
        if self._access_token is None or self._clock() >= self._token_expires_at:
            self._fetch_access_token()
        return {OAUTH_AUTH_HEADER: f"Bearer {self._access_token}"}

    def _fetch_access_token(self) -> None:
        data = {"grant_type": OAUTH_GRANT_TYPE, "client_id": self._client_id,
                "client_secret": self._client_secret}
        resp = self.request("POST", OAUTH_TOKEN_PATH, data=data, authenticated=False)
        try:
            body = resp.json()
            token = body[F_ACCESS_TOKEN]
            lifetime = float(body.get(F_EXPIRES_IN) or DEFAULT_TOKEN_LIFETIME_SECONDS)
        except (ValueError, KeyError, TypeError) as exc:
            raise AlationAuthError(f"OAuth token response missing {F_ACCESS_TOKEN!r}") from exc
        add_secret(logging.getLogger(LOGGER_NAME), token)
        self._access_token = token
        self._token_expires_at = self._clock() + max(lifetime - TOKEN_REFRESH_MARGIN_SECONDS, 0)
        log.info("OAuth access token obtained (expires in %.0fs)", lifetime)

    # -- transport --------------------------------------------------------------

    def request(self, method: str, path: str, *, authenticated: bool = True,
                **kwargs: Any) -> requests.Response:
        url = self.base_url + path
        attempt = 0
        refreshed = False
        extra_headers = kwargs.pop("headers", {})
        while True:
            log.debug("%s %s params=%s", method, path, kwargs.get("params"))
            headers = {**extra_headers, **(self._auth_headers() if authenticated else {})}
            started = time.monotonic()
            try:
                resp = self._session.request(method, url, timeout=self.timeout,
                                             headers=headers, **kwargs)
            except requests.exceptions.SSLError as exc:
                # Deterministic: retrying cannot help. Usually a TLS-inspecting proxy.
                raise AlationError(
                    f"{method} {path}: TLS certificate verification failed for "
                    f"{self.base_url}. If a corporate proxy (e.g. Zscaler) inspects TLS, run "
                    f"scripts/make_ca_bundle.sh and set ALATION_VERIFY_SSL to the bundle path "
                    f"in .env.{self.env_name}. Detail: {_ssl_reason(exc)}"
                ) from exc
            except (requests.ConnectionError, requests.Timeout) as exc:
                if attempt >= self.max_retries:
                    raise AlationError(
                        f"{method} {path}: cannot reach {self.base_url} ({type(exc).__name__})"
                    ) from exc
                delay = self._backoff(attempt)
                log.warning("%s %s: %s; retry %d/%d in %.1fs", method, path,
                            type(exc).__name__, attempt + 1, self.max_retries, delay)
                self._sleep(delay)
                attempt += 1
                continue

            elapsed_ms = (time.monotonic() - started) * 1000
            log.info("%s %s -> %d (%.0f ms)", method, path, resp.status_code, elapsed_ms)
            if path != OAUTH_TOKEN_PATH:  # never log the token response body
                log.debug("response body: %s", resp.text[:BODY_LOG_CHARS])

            if (resp.status_code == 401 and authenticated and self.auth_mode == "oauth"
                    and not refreshed):
                log.info("%s %s -> 401; refreshing OAuth token once", method, path)
                self._access_token = None
                refreshed = True
                continue

            if resp.status_code in RETRY_STATUSES and attempt < self.max_retries:
                delay = self._retry_after(resp) or self._backoff(attempt)
                log.warning("%s %s -> %d; retry %d/%d in %.1fs", method, path,
                            resp.status_code, attempt + 1, self.max_retries, delay)
                self._sleep(delay)
                attempt += 1
                continue
            self._raise_for_status(method, path, resp, authenticated)
            return resp

    def _raise_for_status(self, method: str, path: str, resp: requests.Response,
                          authenticated: bool = True) -> None:
        status = resp.status_code
        if status < 400:
            return
        if status in (401, 403) or (not authenticated and status == 400):
            creds = ("ALATION_CLIENT_ID / ALATION_CLIENT_SECRET" if self.auth_mode == "oauth"
                     else "ALATION_API_TOKEN")
            what = "OAuth token request" if not authenticated else f"{method} {path}"
            raise AlationAuthError(
                f"{what} -> HTTP {status} from {self.base_url}: check {creds} "
                f"for environment '{self.env_name}'"
            )
        if status == 405 and method == "PATCH":
            raise AlationError(
                f"PATCH {path} -> 405: column PATCH needs Alation 2025.3 or newer on "
                f"{self.base_url}"
            )
        if status == 404:
            raise AlationNotFoundError(f"{method} {path} -> 404 (endpoint or object not found)")
        raise AlationError(f"{method} {path} -> HTTP {status}: {resp.text[:200]}")

    @staticmethod
    def _retry_after(resp: requests.Response) -> float | None:
        value = resp.headers.get("Retry-After")
        if value is None:
            return None
        try:
            return min(max(float(value), 0.0), BACKOFF_CAP_SECONDS * 4)
        except ValueError:
            return None  # HTTP-date form: fall back to backoff

    @staticmethod
    def _backoff(attempt: int) -> float:
        ceiling = min(BACKOFF_CAP_SECONDS, BACKOFF_BASE_SECONDS * 2**attempt)
        return random.uniform(ceiling / 2, ceiling)


def _schema_of(row: dict[str, Any]) -> str:
    """Schema name from the row, else derived from key '<ds_id>.<schema>.<name>'."""
    if row.get(F_SCHEMA_NAME):
        return str(row[F_SCHEMA_NAME])
    key, name = str(row.get(F_KEY, "")), str(row.get(F_NAME, ""))
    prefix = f"{row.get(F_DS_ID, '')}."
    if key.startswith(prefix) and key.endswith(f".{name}"):
        return key[len(prefix): len(key) - len(name) - 1]
    return ""


def _object_info(row: dict[str, Any], ds_id: int) -> ObjectInfo:
    try:
        return ObjectInfo(
            id=int(row[F_ID]),
            key=str(row[F_KEY]),
            name=str(row[F_NAME]),
            schema=_schema_of(row),
            ds_id=int(row.get(F_DS_ID) or ds_id),
            table_type=row.get(F_TABLE_TYPE),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise AlationError(f"unexpected table response shape (missing {exc}): "
                           f"fields={sorted(row)}") from exc


def _column_record(row: dict[str, Any]) -> ColumnRecord:
    key = row.get(F_KEY)
    if not key:
        raise AlationError(f"column row has no '{F_KEY}': fields={sorted(row)}")
    name = row.get(F_NAME) or str(key).rsplit(".", 1)[-1]
    return ColumnRecord(
        name=str(name),
        key=str(key),
        description=row.get(F_DESCRIPTION),
        id=row.get(F_ID),
    )


def _ssl_reason(exc: BaseException) -> str:
    """Innermost SSL message, e.g. 'certificate verify failed: unable to get local issuer'."""
    text = str(exc)
    marker = "certificate verify failed"
    if marker in text:
        start = text.index(marker)
        end = text.find("(_ssl", start)
        return text[start: end if end != -1 else None].strip()
    return text[:200]
