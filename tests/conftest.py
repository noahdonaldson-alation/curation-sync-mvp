from pathlib import Path

import pytest

TOKEN = "tok-SECRET-123456"

CONFIG_TOML = """
[source]
ds_id = 1
schema = "VIEW_SCHEMA"
object = "vw_member_summary"

[target]
ds_id = 2
schema = "TABLE_SCHEMA"
object = "t_member_summary"

[mapping]
source_prefix = "vw_"
target_prefix = "t_"

[run]
max_retries = 2
timeout_seconds = 5
page_size = 2
"""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A project dir with a lab environment: .env.lab + config.lab.toml."""
    (tmp_path / "config.lab.toml").write_text(CONFIG_TOML)
    (tmp_path / ".env.lab").write_text(
        f"ALATION_BASE_URL=https://lab.example.test/\nALATION_API_TOKEN={TOKEN}\n"
    )
    return tmp_path

CLIENT_ID = "lab-client-id"
CLIENT_SECRET = "cs-SECRET-abcdef"
ACCESS_TOKEN = "at-JWT-SECRET-987654"


@pytest.fixture
def oauth_project(project: Path) -> Path:
    """Same lab environment, but authenticated with OAuth client credentials."""
    (project / ".env.lab").write_text(
        "ALATION_BASE_URL=https://lab.example.test\n"
        f"ALATION_CLIENT_ID={CLIENT_ID}\nALATION_CLIENT_SECRET={CLIENT_SECRET}\n"
    )
    return project
