"""Load and validate configuration.

Everything environment-specific is variable driven so the same code runs against
a lab tenant or any other one by swapping files/vars, never by editing code.

Resolution order (later wins):
  defaults < config TOML < .env file < real environment variables < CLI flags

Environment selection: ``--env NAME`` or ``CURATION_SYNC_ENV=NAME`` loads
``.env.NAME`` and, unless a config path is given, ``config.NAME.toml``.
Without a name, ``.env`` (optional) and ``config.toml`` are used.
"""

from __future__ import annotations

import csv
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from curation_sync.errors import ConfigError

ENV_NAME_VAR = "CURATION_SYNC_ENV"
CONFIG_PATH_VAR = "CURATION_SYNC_CONFIG"
BASE_URL_VAR = "ALATION_BASE_URL"
TOKEN_VAR = "ALATION_API_TOKEN"
CLIENT_ID_VAR = "ALATION_CLIENT_ID"
CLIENT_SECRET_VAR = "ALATION_CLIENT_SECRET"
VERIFY_SSL_VAR = "ALATION_VERIFY_SSL"
OVERRIDE_PREFIX = "CURATION_SYNC__"

DEFAULTS: dict[str, dict[str, Any]] = {
    "source": {"ds_id": 0, "schema": "", "object": ""},
    "target": {"ds_id": 0, "schema": "", "object": ""},
    "mapping": {"match": "name", "overrides_csv": "", "source_prefix": "", "target_prefix": ""},
    "run": {
        "batch_size": 200,
        "max_retries": 4,
        "timeout_seconds": 30,
        "page_size": 500,
        "job_poll_seconds": 2,
        "job_timeout_seconds": 300,
        "log_file": "logs/curation_sync.log",
        "backup_dir": "backups",
    },
}


@dataclass(frozen=True)
class ObjectRef:
    ds_id: int
    schema: str
    object: str

    @property
    def label(self) -> str:
        return f"{self.schema}.{self.object}"


@dataclass(frozen=True)
class RunSettings:
    batch_size: int
    max_retries: int
    timeout_seconds: float
    page_size: int
    job_poll_seconds: int
    job_timeout_seconds: int
    log_file: Path
    backup_dir: Path


@dataclass(frozen=True)
class Config:
    env_name: str
    base_url: str
    auth_mode: str                                # "oauth" (client credentials) or "token"
    token: str = field(repr=False)                # static API token; "" in oauth mode
    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)
    verify_ssl: bool | str
    source: ObjectRef
    target: ObjectRef
    match: str
    overrides: dict[str, str]
    run: RunSettings
    config_path: Path

    @property
    def secrets(self) -> list[str]:
        """Values the log redaction filter must mask."""
        return [s for s in (self.token, self.client_secret) if s]


def parse_dotenv(text: str) -> dict[str, str]:
    """Minimal KEY=VALUE parser: comments, blank lines, optional ``export`` and quotes."""
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def load_config(
    config_path: str | Path | None = None,
    env_name: str | None = None,
    environ: Mapping[str, str] | None = None,
    base_dir: Path | None = None,
) -> Config:
    environ = dict(os.environ if environ is None else environ)
    base_dir = base_dir or Path.cwd()
    env_name = env_name or environ.get(ENV_NAME_VAR) or ""

    env = {**_load_dotenv(base_dir, env_name), **environ}
    path = _resolve_config_path(config_path, env, env_name, base_dir)
    raw = _read_toml(path)
    merged = _merge(raw, _env_overrides(env))
    return _build(merged, env, env_name or "default", path)


def _load_dotenv(base_dir: Path, env_name: str) -> dict[str, str]:
    path = base_dir / (f".env.{env_name}" if env_name else ".env")
    if not path.is_file():
        if env_name:
            raise ConfigError(
                f"environment '{env_name}' selected but {path.name} not found in {base_dir}"
            )
        return {}
    return parse_dotenv(path.read_text(encoding="utf-8"))


def _resolve_config_path(
    explicit: str | Path | None, env: Mapping[str, str], env_name: str, base_dir: Path
) -> Path:
    if explicit:
        path = Path(explicit)
    elif env.get(CONFIG_PATH_VAR):
        path = Path(env[CONFIG_PATH_VAR])
    elif env_name and (base_dir / f"config.{env_name}.toml").is_file():
        path = Path(f"config.{env_name}.toml")
    else:
        path = Path("config.toml")
    if not path.is_absolute():
        path = base_dir / path
    if not path.is_file():
        raise ConfigError(f"config file not found: {path}")
    return path


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as fh:
            return tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path.name}: invalid TOML: {exc}") from exc


def _env_overrides(env: Mapping[str, str]) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for name, value in env.items():
        if not name.startswith(OVERRIDE_PREFIX):
            continue
        parts = name[len(OVERRIDE_PREFIX):].lower().split("__")
        if len(parts) != 2 or not all(parts):
            raise ConfigError(f"{name}: expected {OVERRIDE_PREFIX}<SECTION>__<KEY>")
        out.setdefault(parts[0], {})[parts[1]] = value
    return out


def _merge(raw: dict[str, Any], overrides: dict[str, dict[str, str]]) -> dict[str, dict[str, Any]]:
    merged = {section: dict(values) for section, values in DEFAULTS.items()}
    for section, values in raw.items():
        if section == "alation":
            continue
        if section not in DEFAULTS or not isinstance(values, dict):
            raise ConfigError(f"unknown config section [{section}]")
        merged[section].update(values)
    for section, values in overrides.items():
        if section not in DEFAULTS:
            raise ConfigError(f"{OVERRIDE_PREFIX}{section.upper()}__*: unknown section")
        for key, value in values.items():
            if key not in DEFAULTS[section]:
                raise ConfigError(f"{OVERRIDE_PREFIX}{section.upper()}__{key.upper()}: unknown key")
            merged[section][key] = _coerce(value, DEFAULTS[section][key], f"{section}.{key}")
    for section, values in merged.items():
        for key in values:
            if key not in DEFAULTS[section]:
                raise ConfigError(f"unknown config key {section}.{key}")
    return merged


def _coerce(value: str, default: Any, name: str) -> Any:
    if isinstance(default, int):
        try:
            return int(value)
        except ValueError as exc:
            raise ConfigError(f"{name}: expected an integer, got {value!r}") from exc
    return value


def _build(merged: dict[str, dict[str, Any]], env: Mapping[str, str], env_name: str,
           path: Path) -> Config:
    base_url = env.get(BASE_URL_VAR, "").strip().rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        raise ConfigError(f"{BASE_URL_VAR} must be set to an http(s) URL")
    auth_mode, token, client_id, client_secret = _auth(env)

    _apply_naming_convention(merged)
    source = _object_ref(merged["source"], "source")
    target = _object_ref(merged["target"], "target")
    if (source.ds_id, source.schema.lower(), source.object.lower()) == (
        target.ds_id, target.schema.lower(), target.object.lower()
    ):
        raise ConfigError("source and target are the same object")

    mapping = merged["mapping"]
    if mapping["match"] != "name":
        raise ConfigError(f"mapping.match: only 'name' is supported, got {mapping['match']!r}")

    run = merged["run"]
    for key in ("batch_size", "max_retries", "timeout_seconds", "page_size",
                "job_poll_seconds", "job_timeout_seconds"):
        _require_int(run[key], f"run.{key}", minimum=0 if key == "max_retries" else 1)

    root = path.parent
    return Config(
        env_name=env_name,
        base_url=base_url,
        auth_mode=auth_mode,
        token=token,
        client_id=client_id,
        client_secret=client_secret,
        verify_ssl=_verify_ssl(env.get(VERIFY_SSL_VAR, "true")),
        source=source,
        target=target,
        match=mapping["match"],
        overrides=_load_overrides(mapping["overrides_csv"], root),
        run=RunSettings(
            batch_size=run["batch_size"],
            max_retries=run["max_retries"],
            timeout_seconds=run["timeout_seconds"],
            page_size=run["page_size"],
            job_poll_seconds=run["job_poll_seconds"],
            job_timeout_seconds=run["job_timeout_seconds"],
            log_file=_rooted(run["log_file"], root),
            backup_dir=_rooted(run["backup_dir"], root),
        ),
        config_path=path,
    )


def _apply_naming_convention(merged: dict[str, dict[str, Any]]) -> None:
    """Object naming convention, e.g. view ``vw_<name>`` maps to table ``t_<name>``.

    With both prefixes set, a blank target.object is derived from source.object,
    and an explicit target.object must match the derived name (case-insensitive).
    """
    mapping = merged["mapping"]
    src_prefix = str(mapping["source_prefix"]).strip()
    tgt_prefix = str(mapping["target_prefix"]).strip()
    if not src_prefix and not tgt_prefix:
        return
    if not (src_prefix and tgt_prefix):
        raise ConfigError("set both mapping.source_prefix and mapping.target_prefix, or neither")
    src_obj = str(merged["source"]["object"]).strip()
    if not src_obj.casefold().startswith(src_prefix.casefold()) or src_obj == src_prefix:
        raise ConfigError(
            f"source.object {src_obj!r} does not follow mapping.source_prefix {src_prefix!r}"
        )
    # Mirror the case style of the view's prefix: VW_ -> T_, vw_ -> t_.
    used_prefix = src_obj[:len(src_prefix)]
    if used_prefix.isupper():
        tgt_prefix = tgt_prefix.upper()
    elif used_prefix.islower():
        tgt_prefix = tgt_prefix.lower()
    expected = tgt_prefix + src_obj[len(src_prefix):]
    tgt_obj = str(merged["target"]["object"]).strip()
    if not tgt_obj:
        merged["target"]["object"] = expected
    elif tgt_obj.casefold() != expected.casefold():
        raise ConfigError(
            f"target.object {tgt_obj!r} does not follow the naming convention: expected "
            f"{expected!r} (clear mapping.source_prefix/target_prefix to map explicitly)"
        )


def _auth(env: Mapping[str, str]) -> tuple[str, str, str, str]:
    """OAuth client credentials win when both are set; else the static API token."""
    client_id = env.get(CLIENT_ID_VAR, "").strip()
    client_secret = env.get(CLIENT_SECRET_VAR, "").strip()
    token = env.get(TOKEN_VAR, "").strip()
    if bool(client_id) != bool(client_secret):
        missing = CLIENT_SECRET_VAR if client_id else CLIENT_ID_VAR
        raise ConfigError(f"{missing} must be set when using OAuth client credentials")
    if client_id:
        return "oauth", "", client_id, client_secret
    if token:
        return "token", token, "", ""
    raise ConfigError(f"set {CLIENT_ID_VAR} + {CLIENT_SECRET_VAR} (OAuth) or {TOKEN_VAR}")


def _object_ref(values: dict[str, Any], section: str) -> ObjectRef:
    _require_int(values["ds_id"], f"{section}.ds_id", minimum=1)
    for key in ("schema", "object"):
        if not isinstance(values[key], str) or not values[key].strip():
            raise ConfigError(f"{section}.{key} must be a non-empty string")
    return ObjectRef(values["ds_id"], values["schema"].strip(), values["object"].strip())


def _require_int(value: Any, name: str, minimum: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ConfigError(f"{name} must be an integer >= {minimum}, got {value!r}")


def _verify_ssl(value: str) -> bool | str:
    lowered = value.strip().lower()
    if lowered in ("", "1", "true", "yes"):
        return True
    if lowered in ("0", "false", "no"):
        return False
    if not Path(value).is_file():
        raise ConfigError(f"{VERIFY_SSL_VAR}: CA bundle not found: {value}")
    return value


def _rooted(value: str, root: Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else root / path


def _load_overrides(csv_path: str, root: Path) -> dict[str, str]:
    if not csv_path:
        return {}
    path = _rooted(csv_path, root)
    if not path.is_file():
        raise ConfigError(f"mapping.overrides_csv not found: {path}")
    overrides: dict[str, str] = {}
    with path.open(newline="", encoding="utf-8") as fh:
        for lineno, row in enumerate(csv.reader(fh), start=1):
            if not row or all(not cell.strip() for cell in row):
                continue
            if len(row) != 2:
                raise ConfigError(f"{path.name}:{lineno}: expected source_column,target_column")
            src, tgt = row[0].strip(), row[1].strip()
            if lineno == 1 and (src.lower(), tgt.lower()) == ("source_column", "target_column"):
                continue
            if not src or not tgt:
                raise ConfigError(f"{path.name}:{lineno}: empty column name")
            if src.casefold() in {k.casefold() for k in overrides}:
                raise ConfigError(f"{path.name}:{lineno}: duplicate source column {src!r}")
            overrides[src] = tgt
    return overrides
