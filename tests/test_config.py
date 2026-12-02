from pathlib import Path

import pytest

from curation_sync.config import load_config, parse_dotenv
from curation_sync.errors import ConfigError
from tests.conftest import CLIENT_SECRET, CONFIG_TOML, TOKEN


def test_named_environment_loads_env_and_config(project: Path):
    cfg = load_config(env_name="lab", environ={}, base_dir=project)
    assert cfg.env_name == "lab"
    assert cfg.base_url == "https://lab.example.test"
    assert cfg.token == TOKEN
    assert cfg.source.label == "VIEW_SCHEMA.vw_member_summary"
    assert cfg.target.ds_id == 2
    assert cfg.run.page_size == 2
    assert cfg.run.log_file == project / "logs" / "curation_sync.log"
    assert cfg.config_path == project / "config.lab.toml"


def test_env_name_from_variable(project: Path):
    cfg = load_config(environ={"CURATION_SYNC_ENV": "lab"}, base_dir=project)
    assert cfg.env_name == "lab"


def test_missing_named_env_file_fails(project: Path):
    with pytest.raises(ConfigError, match=r"\.env\.qa"):
        load_config(env_name="qa", environ={}, base_dir=project)


def test_real_env_beats_dotenv(project: Path):
    cfg = load_config(env_name="lab", environ={"ALATION_BASE_URL": "https://other.test"},
                      base_dir=project)
    assert cfg.base_url == "https://other.test"


def test_env_override_of_config_key(project: Path):
    cfg = load_config(env_name="lab", base_dir=project, environ={
        "CURATION_SYNC__TARGET__SCHEMA": "OTHER_SCHEMA",
        "CURATION_SYNC__TARGET__DS_ID": "9",
    })
    assert cfg.target.schema == "OTHER_SCHEMA" and cfg.target.ds_id == 9


@pytest.mark.parametrize("name,value,match", [
    ("CURATION_SYNC__TARGET__DS_ID", "abc", "target.ds_id"),
    ("CURATION_SYNC__TARGET__NOPE", "1", "NOPE"),
    ("CURATION_SYNC__NOPE__X", "1", "unknown section"),
])
def test_bad_env_override(project: Path, name, value, match):
    with pytest.raises(ConfigError, match=match):
        load_config(env_name="lab", environ={name: value}, base_dir=project)


def test_explicit_config_path_wins(project: Path):
    alt = project / "alt.toml"
    alt.write_text(CONFIG_TOML.replace('"TABLE_SCHEMA"', '"ALT_SCHEMA"'))
    cfg = load_config(config_path=alt, env_name="lab", environ={}, base_dir=project)
    assert cfg.target.schema == "ALT_SCHEMA"


def test_default_env_uses_config_toml(project: Path):
    (project / "config.toml").write_text(CONFIG_TOML)
    cfg = load_config(environ={"ALATION_BASE_URL": "https://x.test", "ALATION_API_TOKEN": "t"},
                      base_dir=project)
    assert cfg.env_name == "default"


@pytest.mark.parametrize("environ,match", [
    ({"ALATION_BASE_URL": "", "ALATION_API_TOKEN": "t"}, "ALATION_BASE_URL"),
    ({"ALATION_BASE_URL": "lab.test", "ALATION_API_TOKEN": "t"}, "ALATION_BASE_URL"),
    ({"ALATION_BASE_URL": "https://x.test", "ALATION_API_TOKEN": ""}, "ALATION_API_TOKEN"),
])
def test_missing_secrets(project: Path, environ, match):
    (project / "config.toml").write_text(CONFIG_TOML)
    with pytest.raises(ConfigError, match=match):
        load_config(environ=environ, base_dir=project)


@pytest.mark.parametrize("old,new,match", [
    ("ds_id = 1", "ds_id = 0", "source.ds_id"),
    ('schema = "VIEW_SCHEMA"', 'schema = ""', "source.schema"),
    ("max_retries = 2", "max_retries = -1", "run.max_retries"),
    ("[run]", "[run]\nbogus = 1", "run.bogus"),
    ("[mapping]", "[mapping]\nmatch = \"position\"", "mapping.match"),
])
def test_validation_names_bad_key(project: Path, old, new, match):
    (project / "config.lab.toml").write_text(CONFIG_TOML.replace(old, new, 1))
    with pytest.raises(ConfigError, match=match):
        load_config(env_name="lab", environ={}, base_dir=project)


def test_source_equal_to_target_rejected(project: Path):
    toml = CONFIG_TOML.replace("ds_id = 2", "ds_id = 1").replace(
        '"TABLE_SCHEMA"', '"view_schema"').replace('"t_member_summary"', '"VW_MEMBER_SUMMARY"')
    toml = toml.replace('source_prefix = "vw_"', 'source_prefix = ""').replace(
        'target_prefix = "t_"', 'target_prefix = ""')
    (project / "config.lab.toml").write_text(toml)
    with pytest.raises(ConfigError, match="same object"):
        load_config(env_name="lab", environ={}, base_dir=project)


def test_overrides_csv(project: Path):
    (project / "overrides.csv").write_text("source_column,target_column\nmbr_id, member_id\n\n")
    (project / "config.lab.toml").write_text(
        CONFIG_TOML.replace("[mapping]", '[mapping]\noverrides_csv = "overrides.csv"'))
    cfg = load_config(env_name="lab", environ={}, base_dir=project)
    assert cfg.overrides == {"mbr_id": "member_id"}


def test_overrides_csv_duplicate(project: Path):
    (project / "overrides.csv").write_text("a,b\nA,c\n")
    (project / "config.lab.toml").write_text(
        CONFIG_TOML.replace("[mapping]", '[mapping]\noverrides_csv = "overrides.csv"'))
    with pytest.raises(ConfigError, match="duplicate"):
        load_config(env_name="lab", environ={}, base_dir=project)


def test_verify_ssl_false(project: Path):
    cfg = load_config(env_name="lab", environ={"ALATION_VERIFY_SSL": "false"}, base_dir=project)
    assert cfg.verify_ssl is False


def test_token_not_in_repr(project: Path):
    cfg = load_config(env_name="lab", environ={}, base_dir=project)
    assert TOKEN not in repr(cfg)


def test_parse_dotenv():
    assert parse_dotenv('# c\nexport A="1"\nB = two\n\nC=\'x=y\'\nbad\n') == {
        "A": "1", "B": "two", "C": "x=y"}


# --- naming convention: view vw_<name> -> table t_<name> ------------------------

def _with(project: Path, toml: str) -> None:
    (project / "config.lab.toml").write_text(toml)


def test_target_derived_from_view_name(project: Path):
    _with(project, CONFIG_TOML.replace('object = "t_member_summary"', 'object = ""'))
    cfg = load_config(env_name="lab", environ={}, base_dir=project)
    assert cfg.target.object == "t_member_summary"


def test_target_derivation_keeps_base_name_case(project: Path):
    _with(project, CONFIG_TOML.replace('"vw_member_summary"', '"VW_Member_Summary"')
          .replace('object = "t_member_summary"', 'object = ""'))
    cfg = load_config(env_name="lab", environ={}, base_dir=project)
    assert cfg.target.object == "T_Member_Summary"  # prefix case follows VW_


def test_explicit_target_matching_convention_case_insensitive(project: Path):
    _with(project, CONFIG_TOML.replace('"t_member_summary"', '"T_MEMBER_SUMMARY"'))
    cfg = load_config(env_name="lab", environ={}, base_dir=project)
    assert cfg.target.object == "T_MEMBER_SUMMARY"


def test_target_breaking_convention_rejected(project: Path):
    _with(project, CONFIG_TOML.replace('"t_member_summary"', '"t_member_claims"'))
    with pytest.raises(ConfigError, match="expected 't_member_summary'"):
        load_config(env_name="lab", environ={}, base_dir=project)


def test_env_override_cannot_bypass_convention(project: Path):
    with pytest.raises(ConfigError, match="naming convention"):
        load_config(env_name="lab", base_dir=project,
                    environ={"CURATION_SYNC__TARGET__OBJECT": "t_other"})


def test_source_without_view_prefix_rejected(project: Path):
    _with(project, CONFIG_TOML.replace('"vw_member_summary"', '"member_summary"'))
    with pytest.raises(ConfigError, match="source_prefix"):
        load_config(env_name="lab", environ={}, base_dir=project)


def test_source_that_is_only_the_prefix_rejected(project: Path):
    _with(project, CONFIG_TOML.replace('"vw_member_summary"', '"vw_"'))
    with pytest.raises(ConfigError, match="source_prefix"):
        load_config(env_name="lab", environ={}, base_dir=project)


def test_only_one_prefix_rejected(project: Path):
    _with(project, CONFIG_TOML.replace('target_prefix = "t_"', 'target_prefix = ""'))
    with pytest.raises(ConfigError, match="both"):
        load_config(env_name="lab", environ={}, base_dir=project)


def test_convention_off_allows_explicit_mapping(project: Path):
    _with(project, CONFIG_TOML.replace('source_prefix = "vw_"', 'source_prefix = ""')
          .replace('target_prefix = "t_"', 'target_prefix = ""')
          .replace('"t_member_summary"', '"member_summary_etl"'))
    cfg = load_config(env_name="lab", environ={}, base_dir=project)
    assert cfg.target.object == "member_summary_etl"


def test_convention_off_requires_target_object(project: Path):
    _with(project, CONFIG_TOML.replace('source_prefix = "vw_"', 'source_prefix = ""')
          .replace('target_prefix = "t_"', 'target_prefix = ""')
          .replace('object = "t_member_summary"', 'object = ""'))
    with pytest.raises(ConfigError, match="target.object"):
        load_config(env_name="lab", environ={}, base_dir=project)


# --- auth selection -------------------------------------------------------------

def test_oauth_mode_from_client_credentials(oauth_project: Path):
    cfg = load_config(env_name="lab", environ={}, base_dir=oauth_project)
    assert (cfg.auth_mode, cfg.token) == ("oauth", "")
    assert cfg.secrets == [CLIENT_SECRET]
    assert CLIENT_SECRET not in repr(cfg)


def test_oauth_wins_over_api_token(oauth_project: Path):
    cfg = load_config(env_name="lab", environ={"ALATION_API_TOKEN": "x"}, base_dir=oauth_project)
    assert cfg.auth_mode == "oauth"


def test_token_mode(project: Path):
    cfg = load_config(env_name="lab", environ={}, base_dir=project)
    assert cfg.auth_mode == "token" and cfg.secrets == [TOKEN]


@pytest.mark.parametrize("environ,match", [
    ({"ALATION_CLIENT_ID": "id"}, "ALATION_CLIENT_SECRET must be set"),
    ({"ALATION_CLIENT_SECRET": "s"}, "ALATION_CLIENT_ID must be set"),
    ({}, "ALATION_CLIENT_ID \\+ ALATION_CLIENT_SECRET"),
])
def test_incomplete_credentials(project: Path, environ, match):
    (project / ".env.lab").write_text("ALATION_BASE_URL=https://lab.example.test\n")
    with pytest.raises(ConfigError, match=match):
        load_config(env_name="lab", environ=environ, base_dir=project)


def test_derived_target_mirrors_uppercase_prefix(project: Path):
    # Real lab shape: Snowflake db.schema and an upper-case view name.
    _with(project, CONFIG_TOML.replace('"vw_member_summary"', '"VW_MEMBER_CLAIMS"')
          .replace('"VIEW_SCHEMA"', '"ALATION_EDW.ND_INSUR_CURATION"')
          .replace('object = "t_member_summary"', 'object = ""'))
    cfg = load_config(env_name="lab", environ={}, base_dir=project)
    assert cfg.target.object == "T_MEMBER_CLAIMS"
    assert cfg.source.label == "ALATION_EDW.ND_INSUR_CURATION.VW_MEMBER_CLAIMS"
