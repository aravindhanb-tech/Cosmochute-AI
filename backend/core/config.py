import os
import re
from dataclasses import dataclass
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT_DIR / "data"
DOCS_DIR = ROOT_DIR / "docs"
SEED_DIR = ROOT_DIR / "seed"
SAMPLES_DIR = ROOT_DIR / "samples"
STATE_DIR = ROOT_DIR / "state"
AGENTIC_DB_PATH = STATE_DIR / "agentic_os.db"


def load_env(path: Path | None = None) -> None:
    """Load KEY=value settings from .env without overriding real environment variables."""
    env_path = path or (ROOT_DIR / ".env")
    if not env_path.exists():
        return
    for raw in env_path.read_text("utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            val = v.strip().strip('"').strip("'")
            if val:
                os.environ.setdefault(k.strip(), val)


@dataclass(frozen=True)
class RuntimeConfig:
    dev_mock_auth: bool
    aws_region: str
    bedrock_model_id: str
    aurora_pg_dsn: str
    microsoft_tenant_id: str
    microsoft_client_id: str
    microsoft_client_secret: str
    microsoft_redirect_uri: str
    sharepoint_site_id: str
    sharepoint_drive_id: str
    teams_team_id: str
    teams_channel_id: str
    microsoft_webhook_client_state: str
    waypoint_api_url: str
    waypoint_service_token: str
    waypoint_db_url: str
    waypoint_webhook_secret: str
    waypoint_service_email: str
    waypoint_service_password: str
    waypoint_project_map: str
    waypoint_restricted_projects: str
    github_api_url: str
    github_repo: str
    github_token: str
    github_webhook_secret: str
    future_tools_enabled: bool

    @property
    def ms_graph_tenant_id(self) -> str:
        return self.microsoft_tenant_id

    @property
    def cloud_bedrock_enabled(self) -> bool:
        return bool(self.bedrock_model_id and (os.environ.get("AWS_ACCESS_KEY_ID") or os.environ.get("AWS_EXECUTION_ENV")))

    @property
    def aurora_enabled(self) -> bool:
        return bool(self.aurora_pg_dsn)

    @property
    def microsoft_account_configured(self) -> bool:
        return bool(self.microsoft_tenant_id and self.microsoft_client_id and self.microsoft_client_secret)

    @property
    def m365_live_configured(self) -> bool:
        return bool(self.microsoft_account_configured and self.sharepoint_site_id and self.sharepoint_drive_id)

    @property
    def teams_live_configured(self) -> bool:
        return bool(self.microsoft_account_configured and self.teams_team_id and self.teams_channel_id)

    @property
    def waypoint_live_configured(self) -> bool:
        return bool(self.waypoint_api_live or self.waypoint_db_url)

    @property
    def waypoint_api_live(self) -> bool:
        """WayPoint REST API usable: a static bearer token or service-account login credentials."""
        return bool(self.waypoint_api_url and (self.waypoint_service_token or (self.waypoint_service_email and self.waypoint_service_password)))

    @property
    def github_live_configured(self) -> bool:
        return bool(self.github_repo and self.github_token)

    def connector_readiness(self) -> dict[str, bool]:
        return {
            "microsoft_account": self.microsoft_account_configured,
            "m365": self.m365_live_configured,
            "teams": self.teams_live_configured,
            "waypoint": self.waypoint_live_configured,
            "github": self.github_live_configured,
            "aws_bedrock": self.cloud_bedrock_enabled,
        }

    @property
    def runtime_mode(self) -> str:
        if self.cloud_bedrock_enabled and self.aurora_enabled:
            return "AWS Bedrock + Aurora pgvector"
        if self.cloud_bedrock_enabled:
            return "AWS Bedrock + Local Store"
        return "Local Mode (Connected Account Store + SQLite FTS5/Vector)"


_GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


def _github_repo() -> str:
    """GITHUB_REPO ("owner/name"), else GITHUB_REPOSITORY (set by GitHub Actions). Placeholders are ignored."""
    for key in ("GITHUB_REPO", "GITHUB_REPOSITORY"):
        val = os.environ.get(key, "").strip()
        if val and val.lower() != "owner/repo" and _GITHUB_REPO_RE.match(val):
            return val
    return ""


def get_config() -> RuntimeConfig:
    load_env()
    ms_tenant = os.environ.get("MICROSOFT_TENANT_ID", "")
    wp_url = os.environ.get("WAYPOINT_API_BASE_URL", "") or os.environ.get("WAYPOINT_API_URL", "")
    return RuntimeConfig(
        dev_mock_auth=os.environ.get("DEV_MOCK_AUTH", "true").lower() != "false",
        aws_region=os.environ.get("AWS_REGION", "us-east-1"),
        bedrock_model_id=os.environ.get("BEDROCK_MODEL_ID", ""),
        aurora_pg_dsn=os.environ.get("AURORA_PG_DSN", ""),
        microsoft_tenant_id=ms_tenant,
        microsoft_client_id=os.environ.get("MICROSOFT_CLIENT_ID", ""),
        microsoft_client_secret=os.environ.get("MICROSOFT_CLIENT_SECRET", ""),
        microsoft_redirect_uri=os.environ.get("MICROSOFT_REDIRECT_URI", "http://localhost:3000/api/auth/callback"),
        sharepoint_site_id=os.environ.get("SHAREPOINT_SITE_ID", ""),
        sharepoint_drive_id=os.environ.get("SHAREPOINT_DRIVE_ID", ""),
        teams_team_id=os.environ.get("TEAMS_TEAM_ID", ""),
        teams_channel_id=os.environ.get("TEAMS_CHANNEL_ID", ""),
        microsoft_webhook_client_state=os.environ.get("MICROSOFT_WEBHOOK_CLIENT_STATE", ""),
        waypoint_api_url=wp_url,
        waypoint_service_token=os.environ.get("WAYPOINT_SERVICE_TOKEN", ""),
        waypoint_db_url=os.environ.get("WAYPOINT_DB_URL", ""),
        waypoint_webhook_secret=os.environ.get("WAYPOINT_WEBHOOK_SECRET", ""),
        waypoint_service_email=os.environ.get("WAYPOINT_SERVICE_EMAIL", ""),
        waypoint_service_password=os.environ.get("WAYPOINT_SERVICE_PASSWORD", ""),
        waypoint_project_map=os.environ.get("WAYPOINT_PROJECT_MAP", ""),
        waypoint_restricted_projects=os.environ.get("WAYPOINT_RESTRICTED_PROJECTS", ""),
        github_api_url=os.environ.get("GITHUB_API_URL", "https://api.github.com"),
        github_repo=_github_repo(),
        github_token=os.environ.get("GITHUB_TOKEN", ""),
        github_webhook_secret=os.environ.get("GITHUB_WEBHOOK_SECRET", ""),
        future_tools_enabled=os.environ.get("FUTURE_TOOL_CONNECTORS_ENABLED", "true").lower() != "false",
    )
