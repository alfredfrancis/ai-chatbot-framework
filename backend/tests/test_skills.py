import io
import zipfile

import pytest

from acf import workspace
from tests.conftest import send

SKILL = b"""---
name: charts
description: Make bar charts from CSV files. Use when asked for a chart.
---
# Charts
Run `python skills/charts/chart.py <csv>`.
"""


def make_zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


BUILTIN = {
    "action-items",
    "cited-research",
    "council-of-llms",
    "openui",
    "pdf",
    "personal-apps",
    "personal-assistant",
    "plain-writing",
    "price-watch",
    "skill-creator",
    "weekly-review",
}


async def test_builtin_skills_seeded(client, user):
    names = {s["name"] for s in (await client.get("/api/skills")).json()}
    assert names == BUILTIN


async def test_skills_say_whether_they_are_built_in(client, user):
    r = await client.post("/api/skills", files={"file": ("SKILL.md", SKILL)})
    assert r.json()["builtin"] is False
    flags = {s["name"]: s["builtin"] for s in (await client.get("/api/skills")).json()}
    assert flags == {**dict.fromkeys(BUILTIN, True), "charts": False}


async def test_upload_zip_skill_and_agent_sees_it(client, user):
    data = make_zip({"charts/SKILL.md": SKILL, "charts/chart.py": b"print('chart')", "__MACOSX/x": b"junk"})
    r = await client.post("/api/skills", files={"file": ("charts.zip", data)})
    assert r.status_code == 200, r.text
    assert r.json() == {
        "name": "charts",
        "description": "Make bar charts from CSV files. Use when asked for a chart.",
        "summary": "Make bar charts from CSV files.",
        "path": "skills/charts/SKILL.md",
        "files": 2,
        "builtin": False,
    }
    ws = workspace.workspace_dir(user["id"])
    assert (ws / "skills/charts/chart.py").read_text() == "print('chart')"
    assert not (ws / "skills/charts/__MACOSX").exists()

    chat_id = (await client.post("/api/chats", json={})).json()["id"]
    system = (await send(client, chat_id, "show system")).final
    assert "- charts: Make bar charts from CSV files. Use when asked for a chart. (skills/charts/SKILL.md)" in system

    assert (await client.delete("/api/skills/charts")).status_code == 200
    assert {s["name"] for s in (await client.get("/api/skills")).json()} == BUILTIN


@pytest.mark.parametrize(
    ("description", "summary"),
    [
        ("Make charts. Use when asked for a chart.", "Make charts."),
        ("Read PDFs - merge, split. Use whenever a PDF is involved.", "Read PDFs - merge, split."),
        ("Research on the web! Use for news and comparisons.", "Research on the web!"),
        ("Plan the week. It helps. Use when planning. Use for reviews.", "Plan the week. It helps."),
        ("Charts for the use when you need them.", "Charts for the use when you need them."),
        ("Make charts; Use when asked.", "Make charts; Use when asked."),
        ("Use when asked for a chart.", "Use when asked for a chart."),
        ("", ""),
    ],
)
def test_summary_is_the_description_before_use_when(description, summary):
    from acf import skills

    assert skills.summary_of({}, description) == summary


async def test_summary_from_frontmatter_wins_and_the_agent_keeps_the_description(client, user):
    md = SKILL.replace(b"---\n# Charts", b"summary: Draws charts from your spreadsheets.\n---\n# Charts")
    r = await client.post("/api/skills", files={"file": ("SKILL.md", md)})
    assert r.status_code == 200, r.text
    assert r.json()["summary"] == "Draws charts from your spreadsheets."
    assert r.json()["description"] == "Make bar charts from CSV files. Use when asked for a chart."
    chat_id = (await client.post("/api/chats", json={})).json()["id"]
    system = (await send(client, chat_id, "show system")).final
    assert "- charts: Make bar charts from CSV files. Use when asked for a chart." in system
    assert "Draws charts" not in system


async def test_builtin_skills_have_a_summary_for_people(client, user):
    builtins = [s for s in (await client.get("/api/skills")).json() if s["builtin"]]
    assert {s["name"] for s in builtins} == BUILTIN
    for s in builtins:
        assert s["summary"] and s["summary"] != s["description"], s["name"]
        assert "Use when" not in s["summary"] and len(s["summary"]) <= 120, s["name"]


async def test_upload_single_skill_md(client, user):
    r = await client.post("/api/skills", files={"file": ("SKILL.md", SKILL)})
    assert r.status_code == 200 and r.json()["name"] == "charts"


async def test_invalid_skills_rejected(client, user):
    cases = [
        ("notes.txt", b"hi", "Upload a .zip"),
        ("x.zip", b"not a zip", "not a valid zip"),
        ("x.zip", make_zip({"readme.md": b"x"}), "No SKILL.md"),
        ("SKILL.md", b"# no frontmatter", "frontmatter"),
        ("SKILL.md", b"---\nname: Bad Name\ndescription: x\n---\n", "lowercase"),
    ]
    for name, data, msg in cases:
        r = await client.post("/api/skills", files={"file": (name, data)})
        assert r.status_code == 400 and msg in r.json()["detail"], (name, r.text)


async def test_zip_path_traversal_is_ignored(client, user):
    data = make_zip({"evil/SKILL.md": b"---\nname: evil\ndescription: x\n---\n", "evil/../../../escape.txt": b"x"})
    r = await client.post("/api/skills", files={"file": ("evil.zip", data)})
    assert r.status_code == 200
    assert not (workspace.workspace_dir(user["id"]).parent / "escape.txt").exists()
    assert not (workspace.workspace_dir(user["id"]) / "escape.txt").exists()


async def test_agent_can_create_a_skill(client, user):
    chat_id = (await client.post("/api/chats", json={})).json()["id"]
    md = "---\\nname: greet\\ndescription: Say hello. Use when greeting.\\n---\\n# Greet"
    await send(client, chat_id, f'tool: write {{"path": "skills/greet/SKILL.md", "content": "{md}"}}')
    assert "greet" in [s["name"] for s in (await client.get("/api/skills")).json()]


# ------------------------------------------------------------------ /skill-name in a message


async def test_slash_reference_makes_the_agent_use_the_skill(client, user):
    from tests.acp_client import acp_connect
    from tests.conftest import send

    chat_id = (await client.post("/api/chats", json={})).json()["id"]
    turn = await send(client, chat_id, "/weekly-review plan my week")
    assert [c["title"] for c in turn.of("tool_call")] == ["Used skill weekly-review"]  # it read the SKILL.md first
    assert "# Weekly review" in turn.results[0]["text"]
    # The chat is named after what the user typed, and a reload shows exactly that.
    assert (await client.get(f"/api/chats/{chat_id}")).json()["title"] == "/weekly-review plan my week"
    async with acp_connect(client) as acp:
        await acp.request("session/load", {"sessionId": str(chat_id), "cwd": "/", "mcpServers": []})
        users = [u["content"]["text"] for u in acp.updates(str(chat_id)) if u["sessionUpdate"] == "user_message_chunk"]
    assert users == ["/weekly-review plan my week"]


async def test_only_existing_skills_are_references(client, user):
    from acf import skills

    uid = user["id"]
    line = "[Use skill: pdf](skills/pdf/SKILL.md)"
    assert skills.reference(uid, "make a report, /pdf.") == f"make a report, /pdf.\n\n{line}"
    both = skills.reference(uid, "/pdf then /plain-writing, and /pdf again")
    assert both.splitlines()[-2:] == [line, "[Use skill: plain-writing](skills/plain-writing/SKILL.md)"]
    assert skills.reference(uid, both) == both  # adding them twice changes nothing
    for text in ("/nope do it", "cat /etc/passwd", "see /pdf/SKILL.md", "https://x.test/pdf", "a/pdf", "/pdf.txt"):
        assert skills.reference(uid, text) == text
    assert skills.strip_references(both) == "/pdf then /plain-writing, and /pdf again"


async def test_council_of_llms_is_a_builtin_skill(client, user):
    from acf import skills, workspace
    from tests.conftest import send

    listed = {s["name"]: s for s in (await client.get("/api/skills")).json()}
    assert listed["council-of-llms"]["builtin"] is True and "sub-agent" in listed["council-of-llms"]["description"]
    text = workspace.read_file(user["id"], "skills/council-of-llms/SKILL.md")
    assert skills.parse_frontmatter(text)["name"] == "council-of-llms"
    assert "`agent` call per member" in text and "different `model`" in text
    # the agent is told which model it runs on, so it can pick different ones for the council
    chat_id = (await client.post("/api/chats", json={})).json()["id"]
    system = (await send(client, chat_id, "show system")).final
    assert "You run on the model " in system and "[Use skill: " in system
