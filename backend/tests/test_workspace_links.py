"""Symbolic links in a workspace never reach another user's files on the shared data volume.

The agent can make links in its sandbox (`ln -s`), and the app process sees the whole data directory, so
every read or write the app makes in a workspace on its own (the review, the system prompt, skills) must
stay inside it."""

import json
import os
from pathlib import Path

import httpx

from acf import artifacts as artifacts_mod
from acf import skills, workspace
from acf.agent import review
from acf.db import Message, session_scope
from tests.conftest import send

SECRET = "SECRET-OF-THE-OTHER-USER"
OTHER = 10**6  # another user's workspace on the same data volume


def other_files() -> dict[str, str]:
    """Another user's memory.md and a skill, with SECRET in each; returns their absolute paths."""
    root = workspace.workspace_dir(OTHER)
    (root / "memory.md").write_text(f"# Memory\n- {SECRET} memory\n")
    skill = root / "skills/private"
    skill.mkdir(parents=True, exist_ok=True)
    (skill / "SKILL.md").write_text(f"---\nname: private\ndescription: {SECRET} skill\n---\n{SECRET}\n")
    return {"memory": str(root / "memory.md"), "skill": str(skill / "SKILL.md"), "skill_dir": str(skill)}


def read(path: str) -> str:
    return Path(path).read_text()


def link(user_id: int, rel: str, target: str) -> None:
    """Make workspace path `rel` a relative link to `target`, as `ln -s ../../..` in the sandbox would."""
    path = workspace.workspace_dir(user_id) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or path.is_file():
        path.unlink()
    path.symlink_to(os.path.relpath(target, path.parent))


async def test_review_never_reads_linked_files_outside_the_workspace(client, user, fake_llm_url, monkeypatch):
    from acf import config

    monkeypatch.setattr(config.settings, "review_interval", 1)
    uid, theirs = user["id"], other_files()
    link(uid, "memory.md", theirs["memory"])
    link(uid, "skills/stolen/SKILL.md", theirs["skill"])
    link(uid, "skills/whole", theirs["skill_dir"])
    assert SECRET in (workspace.workspace_dir(uid) / "memory.md").read_text()  # the links do lead there

    # The review's own snapshot (the undo record is made from it) leaves the links out.
    files = review._files(uid)
    assert "memory.md" not in files and not any(rel.startswith(("skills/stolen", "skills/whole")) for rel in files)
    assert not any(SECRET.encode() in data for data in files.values())

    # A whole review: nothing of the other user's reaches the model or the note that keeps the undo record.
    async with httpx.AsyncClient() as h:
        await h.delete(f"{fake_llm_url}/_requests")
    chat_id = (await client.post("/api/chats", json={})).json()["id"]
    md = "---\\nname: greet\\ndescription: Greet people. Use when greeting.\\n---\\n# Greet"
    await send(client, chat_id, f"learn: skills/greet/SKILL.md | {md}")
    await review.wait(uid)
    async with httpx.AsyncClient() as h:
        sent = (await h.get(f"{fake_llm_url}/_requests")).json()
    assert any("[Review]" in json.dumps(r["body"]["messages"]) for r in sent)
    assert SECRET not in json.dumps(sent)
    with session_scope() as db:
        note = db.query(Message).filter_by(chat_id=chat_id, role=review.NOTE).one()
        raw = note.raw
    assert raw["learned"] == [{"name": "skills/greet", "added": True}]
    assert SECRET not in json.dumps(raw)
    # The review could not write through a link either.
    assert all(SECRET in read(theirs[k]) for k in ("memory", "skill"))


def test_review_undo_record_leaves_out_linked_files_that_change(user):
    uid, theirs = user["id"], other_files()
    link(uid, "memory.md", theirs["memory"])
    before = review._files(uid)
    with open(theirs["memory"], "a") as f:  # the other user's file changes while the review runs
        f.write("- changed\n")
    workspace.write_file(uid, "skills/greet/SKILL.md", "new")
    record = review._undo_record(before, review._files(uid))
    assert record is not None and set(record["before"]) == {"skills/greet/SKILL.md"}
    assert SECRET not in json.dumps(record)


def test_skills_never_read_or_write_through_links_outside_the_workspace(user):
    uid, theirs = user["id"], other_files()
    link(uid, "skills/stolen/SKILL.md", theirs["skill"])
    link(uid, "skills/whole", theirs["skill_dir"])
    listed = skills.list_skills(uid)
    assert not any(SECRET in s.description for s in listed)
    assert {"stolen", "whole"}.isdisjoint(s.path.split("/")[1] for s in listed)
    assert skills.archive_stale(uid) == []  # sees neither (and reads neither)

    # Removing a linked skill removes the link, not what it points to.
    skills.remove(uid, "whole")
    assert not (workspace.workspace_dir(uid) / "skills/whole").is_symlink()
    assert os.path.exists(theirs["skill"])

    # The whole skills/ folder linked to the other user's: nothing is listed, added or removed there.
    root = workspace.workspace_dir(uid)
    os.rename(root / "skills", root / "skills-mine")
    link(uid, "skills", os.path.dirname(theirs["skill_dir"]))
    assert skills.list_skills(uid) == []
    skills.seed(uid)
    try:
        skills.install(uid, "SKILL.md", b"---\nname: planted\ndescription: d\n---\n")
    except skills.SkillError:
        pass
    try:
        skills.remove(uid, "private")
    except skills.SkillError:
        pass
    assert sorted(os.listdir(os.path.dirname(theirs["skill_dir"]))) == ["private"]
    assert SECRET in read(theirs["skill"])


async def test_system_prompt_never_loads_linked_files_outside_the_workspace(client, user):
    uid, theirs = user["id"], other_files()
    link(uid, "memory.md", theirs["memory"])
    link(uid, "skills/stolen/SKILL.md", theirs["skill"])
    chat_id = (await client.post("/api/chats", json={})).json()["id"]
    system = (await send(client, chat_id, "show system")).final
    assert "<memory" in system and SECRET not in system


def relpath(path: str, start: Path) -> str:
    return os.path.relpath(path, start)


async def test_artifacts_never_list_linked_files_outside_the_workspace(client, user):
    from tests.test_artifacts import age_workspace, artifacts

    uid, theirs = user["id"], other_files()
    age_workspace(uid)
    root = workspace.workspace_dir(uid)
    target = relpath(theirs["memory"], root)
    folder = relpath(theirs["skill_dir"], root)
    chat_id = (await client.post("/api/chats", json={})).json()["id"]
    # A command makes links to the other user's file and folder and changes the file while it runs.
    await send(
        client,
        chat_id,
        f"run: ln -s {target} x && ln -s {folder} d && echo more >> x && touch d/SKILL.md && echo 1 > mine.txt",
    )
    await send(client, chat_id, "write: x | through the link")  # refused: the path leads outside
    assert (root / "x").is_symlink() and (root / "d").is_symlink()
    # The scan for changed files does not follow the links (it never looks at the other user's files).
    changed = [rel for _, rel in artifacts_mod._changed_during(root.resolve(), [(0, 2**40)])]
    assert "mine.txt" in changed and "x" not in changed and not any(rel.startswith("d/") for rel in changed)

    r = await client.get(f"/api/chats/{chat_id}/artifacts")
    assert r.status_code == 200, r.text
    assert await artifacts(client, chat_id) == [("produced", "mine.txt")]
    size = len(read(theirs["memory"]).encode())
    assert all(a["size"] != size for a in r.json() if a["path"] != "mine.txt")
    assert SECRET in read(theirs["memory"])
