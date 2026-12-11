"""Ready-made remote MCP servers people can add in one click.

Every built-in entry is a Streamable HTTP endpoint that works without a pre-registered client: most
providers support OAuth with dynamic client registration (RFC 7591), so you add it and press Sign in.
An entry with `token_header` also takes an API key when it is added, sent as `<token_header>:
<token_prefix><key>`; the key is optional (a service that needs one answers 401 without it, and the
connection shows Sign in). `icon` names a logo the web app bundles (frontend/public/connections/<icon>.svg);
without one the app shows the name's first letter. Operators can add or override entries with a JSON file
(ACF_MCP_PRESETS_FILE):

    [{"id": "acme", "name": "Acme", "description": "Tickets and docs", "url": "https://mcp.acme.com/mcp",
      "token_header": "Authorization", "token_prefix": "Bearer ", "token_label": "Acme API key"}]
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass

from acf import config

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
_HEADER_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
_ICON_RE = re.compile(r"^[a-z0-9-]{1,40}$")


@dataclass(frozen=True)
class Preset:
    id: str  # also the server name in the user's config
    name: str
    description: str
    url: str
    token_header: str = ""  # set: the app takes an optional API key, sent in this header
    token_prefix: str = ""  # e.g. "Bearer "
    token_label: str = ""  # what the key is called in the form, e.g. "Parallel API key"
    icon: str = ""  # a bundled logo, frontend/public/connections/<icon>.svg; "" = the name's first letter

    def to_dict(self) -> dict:
        out = asdict(self)
        del out["token_prefix"]  # how the key is sent is the server's business
        return out

    def headers(self, token: str) -> dict[str, str]:
        return {self.token_header: self.token_prefix + token}


BUILTIN: list[Preset] = [
    Preset("linear", "Linear", "Issues, projects and cycles", "https://mcp.linear.app/mcp", icon="linear"),
    Preset("notion", "Notion", "Pages, databases and search", "https://mcp.notion.com/mcp", icon="notion"),
    Preset(
        "atlassian",
        "Jira & Confluence",
        "Atlassian issues and wiki pages",
        "https://mcp.atlassian.com/v1/mcp",
        icon="atlassian",
    ),
    Preset("sentry", "Sentry", "Errors, issues and releases", "https://mcp.sentry.dev/mcp", icon="sentry"),
    Preset("monday", "monday.com", "Boards, items and updates", "https://mcp.monday.com/mcp", icon="monday"),
    Preset("canva", "Canva", "Designs and brand assets", "https://mcp.canva.com/mcp"),
    Preset(
        "intercom", "Intercom", "Customer conversations and contacts", "https://mcp.intercom.com/mcp", icon="intercom"
    ),
    Preset("stripe", "Stripe", "Payments, customers and invoices", "https://mcp.stripe.com", icon="stripe"),
    Preset("vercel", "Vercel", "Projects, deployments and logs", "https://mcp.vercel.com"),
    Preset("huggingface", "Hugging Face", "Models, datasets and Spaces", "https://huggingface.co/mcp"),
    # Works without a key at lower rate limits (search and page reading); a key raises them.
    Preset(
        "parallel",
        "Parallel Search",
        "Web search and page reading. Free; an API key raises the limits",
        "https://mcp.parallel.ai/mcp",
        token_header="Authorization",
        token_prefix="Bearer ",
        token_label="Parallel API key",
    ),
    # Sign in with OAuth, or paste a Floo API key instead; the key is sent as a Bearer token.
    Preset(
        "floo",
        "Floo",
        "Build and run production web apps: hosting, Postgres, auth, scheduled jobs and storage",
        "https://api.getfloo.com/mcp",
        token_header="Authorization",
        token_prefix="Bearer ",
        token_label="Floo API key",
    ),
]


def _load_file(path: str) -> list[Preset]:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        raise ValueError(f"Could not read MCP presets file {path}: {e}") from e
    if not isinstance(data, list):
        raise ValueError(f"MCP presets file {path} must contain a JSON list")
    out = []
    for item in data:
        if not isinstance(item, dict):
            raise ValueError(f"MCP presets file {path}: every entry must be an object")
        pid, url = str(item.get("id", "")), str(item.get("url", ""))
        if not _ID_RE.match(pid) or not url.startswith(("http://", "https://")) or not item.get("name"):
            raise ValueError(
                f'MCP presets file {path}: entry "{pid}" needs an id (letters, numbers, - _), name and url'
            )
        header = str(item.get("token_header", ""))
        if header and not _HEADER_RE.match(header):
            raise ValueError(f'MCP presets file {path}: entry "{pid}" has an invalid token_header "{header}"')
        icon = str(item.get("icon", ""))
        if icon and not _ICON_RE.match(icon):
            raise ValueError(f'MCP presets file {path}: entry "{pid}" has an invalid icon "{icon}" (a-z, 0-9, -)')
        out.append(
            Preset(
                pid,
                str(item["name"]),
                str(item.get("description", "")),
                url,
                token_header=header,
                token_prefix=str(item.get("token_prefix", "")),
                token_label=str(item.get("token_label", "")) or ("API key" if header else ""),
                icon=icon,
            )
        )
    return out


def presets() -> list[Preset]:
    """Built-in presets, with entries from ACF_MCP_PRESETS_FILE overriding or extending them."""
    merged = {p.id: p for p in BUILTIN}
    if config.settings.mcp_presets_file:
        merged.update({p.id: p for p in _load_file(config.settings.mcp_presets_file)})
    return list(merged.values())


def get(preset_id: str) -> Preset | None:
    return next((p for p in presets() if p.id == preset_id), None)
