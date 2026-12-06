"""Rules from AGENTS.md that a linter can't express, checked on the source. Ruff (TID251, pyproject.toml) covers
provider SDKs and processes; these cover the rest. Each rule has a case proving it catches a violation."""

from __future__ import annotations

import ast
import subprocess
import sys
import textwrap
from pathlib import Path

ACF = Path(__file__).resolve().parents[1] / "acf"
SANDBOX_CLASSES = {"DockerSandbox", "LocalSandbox", "KubernetesSandbox"}


def settings_imports(tree: ast.AST) -> list[int]:
    """`from acf.config import settings` (or `from .config import settings`) binds the object at import time, so
    a test's `config.reload_settings()` never reaches it. Always read `config.settings`."""
    return [
        n.lineno
        for n in ast.walk(tree)
        if isinstance(n, ast.ImportFrom)
        and (n.module or "").split(".")[-1] == "config"
        and any(a.name == "settings" for a in n.names)
    ]


def kind_branches(tree: ast.AST) -> list[int]:
    """Branching on the sandbox adapter (isinstance(x, DockerSandbox), settings.sandbox == "docker") outside
    sandbox.py: every adapter must behave the same behind the Sandbox port (AGENTS.md rule 5)."""
    lines = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and getattr(n.func, "id", None) == "isinstance" and len(n.args) == 2:
            kinds = n.args[1].elts if isinstance(n.args[1], ast.Tuple) else [n.args[1]]
            if any(getattr(k, "id", getattr(k, "attr", None)) in SANDBOX_CLASSES for k in kinds):
                lines.append(n.lineno)
        if isinstance(n, ast.Compare):
            for side in [n.left, *n.comparators]:
                if (
                    isinstance(side, ast.Attribute)
                    and side.attr == "sandbox"
                    and getattr(side.value, "attr", "") == "settings"
                ):
                    lines.append(n.lineno)
    return lines


# Modules whose requests go to URLs users choose; their HTTP clients go through acf.netguard.
USER_URL_MODULES = {"oauth.py", "mcp_client.py"}


def unguarded_clients(tree: ast.AST) -> list[int]:
    """An httpx/httpx2 client built without a transport (netguard's) in a module that requests URLs users chose:
    it would reach private addresses from the app's process (AGENTS.md, Gotchas)."""
    return [
        n.lineno
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr in ("AsyncClient", "Client")
        and getattr(n.func.value, "id", None) in ("httpx", "httpx2")
        and not any(k.arg == "transport" for k in n.keywords)
    ]


def violations(rule, skip: set[str]) -> list[str]:
    found = []
    for path in sorted(ACF.rglob("*.py")):
        if path.name in skip or "migrations" in path.parts:
            continue
        for line in rule(ast.parse(path.read_text(), str(path))):
            found.append(f"{path.relative_to(ACF.parent)}:{line}")
    return found


def test_settings_are_read_through_config_module():
    assert violations(settings_imports, {"config.py"}) == []


def test_no_branching_on_the_sandbox_adapter():
    assert violations(kind_branches, {"sandbox.py", "config.py"}) == []


def test_user_chosen_urls_go_through_netguard():
    found = []
    for name in sorted(USER_URL_MODULES):
        found += [f"acf/{name}:{line}" for line in unguarded_clients(ast.parse((ACF / name).read_text()))]
    assert found == []


def test_rules_catch_violations():
    bad = ast.parse(
        textwrap.dedent(
            """
            from acf.config import settings
            from .config import reload_settings, settings as s
            if isinstance(box, DockerSandbox): pass
            if isinstance(box, (sandbox.LocalSandbox, int)): pass
            if config.settings.sandbox == "docker": pass
            c = httpx.AsyncClient(timeout=5)
            c = httpx2.AsyncClient(headers={})
            c = httpx.AsyncClient(transport=netguard.transport())
            """
        )
    )
    assert settings_imports(bad) == [2, 3]
    assert kind_branches(bad) == [4, 5, 6]
    assert unguarded_clients(bad) == [7, 8]
    good = ast.parse("from acf import config\nx = config.settings.sandbox\nisinstance(x, str)\n")
    assert settings_imports(good) == [] and kind_branches(good) == [] and unguarded_clients(good) == []


def test_ruff_bans_provider_sdks_and_processes():
    """The TID251 ban in pyproject.toml refuses provider SDKs and subprocesses in app modules (checked on stdin,
    named as an app module so pyproject's per-file rules apply)."""
    probe = "import subprocess\n\nimport anthropic\nfrom langchain_openai import ChatOpenAI\n"
    out = subprocess.run(
        [
            sys.executable,
            "-m",
            "ruff",
            "check",
            "--select",
            "TID251",
            "--output-format",
            "concise",
            "--stdin-filename",
            "acf/_ban_probe.py",
            "-",
        ],
        cwd=ACF.parent,
        input=probe,
        capture_output=True,
        text=True,
    )
    assert out.returncode == 1, out.stdout + out.stderr
    assert out.stdout.count("TID251") == 3, out.stdout
    assert "AGENTS.md rule 4" in out.stdout and "AGENTS.md rule 5" in out.stdout
    allowed = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "--select", "TID251", "--stdin-filename", "acf/sandbox.py", "-"],
        cwd=ACF.parent,
        input="import subprocess\n",
        capture_output=True,
        text=True,
    )
    assert allowed.returncode == 0, allowed.stdout
