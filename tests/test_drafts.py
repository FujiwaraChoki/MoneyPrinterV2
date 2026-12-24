import json
import os
import re
import subprocess
import sys
import types

import pytest

from automation_project import SRC_DIR, use_folder

import drafts


@pytest.fixture
def project(tmp_path, monkeypatch):
    return use_folder(monkeypatch, tmp_path)


@pytest.fixture
def make(project):
    """Creates a draft from a finished video."""

    def create(content=b"video", **metadata):
        video = project / ".mp" / "finished.mp4"
        video.write_bytes(content)
        return drafts.create_draft(types.SimpleNamespace(
            _account_uuid="yt-1", _account_nickname="Kanal ü", subject="ETFs", script="Buy it.",
            metadata={"title": "Title", "description": "Text", "tags": ["a", " a ", "", "b"], **metadata},
            video_path=str(video),
        ))

    return create


def test_a_draft_contains_the_moved_video_and_all_texts(project):
    video = project / ".mp" / "finished.mp4"
    video.write_bytes(b"video")
    youtube = types.SimpleNamespace(
        _account_uuid="yt-1", _account_nickname="Kanal ü", subject="ETFs", script="Buy it.",
        metadata={"title": "Title", "description": "Text"}, video_path=str(video),
    )

    draft = drafts.create_draft(youtube)

    folder = project / "output" / draft["id"]
    assert not video.exists()
    assert (folder / "video.mp4").read_bytes() == b"video"
    assert youtube.video_path == str(folder / "video.mp4") == drafts.draft_file(draft["id"], "video")
    assert json.loads((folder / "draft.json").read_text(encoding="utf-8")) == draft
    assert set(draft) == {
        "id", "account_id", "account_nickname", "created", "status", "topic", "title",
        "description", "tags", "script", "url", "error",
    }
    assert (draft["status"], draft["tags"], draft["account_nickname"]) == ("draft", [], "Kanal ü")
    assert os.listdir(project / "output") == [draft["id"]]


def test_a_video_without_a_thumbnail_is_still_saved(make, monkeypatch, capsys):
    def fail(*_):
        raise RuntimeError("broken video")

    monkeypatch.setitem(sys.modules, "video", types.SimpleNamespace(extract_thumbnail=fail))

    draft = make()

    assert "broken video" in capsys.readouterr().out
    assert drafts.get_draft(draft["id"])
    with pytest.raises(drafts.DraftNotFoundError, match="has no thumbnail"):
        drafts.draft_file(draft["id"], "thumbnail")


def test_the_thumbnail_is_part_of_the_draft(make, monkeypatch):
    def extract_thumbnail(video_path, output_path, at=0.5):
        assert os.path.isfile(video_path)
        with open(output_path, "wb") as file:
            file.write(b"jpeg")
        return output_path

    monkeypatch.setitem(sys.modules, "video", types.SimpleNamespace(extract_thumbnail=extract_thumbnail))

    path = drafts.draft_file(make()["id"], "thumbnail")

    with open(path, "rb") as file:
        assert file.read() == b"jpeg"


def test_a_missing_video_is_reported(project):
    with pytest.raises(drafts.DraftError, match="no finished video"):
        drafts.create_draft(types.SimpleNamespace(video_path=str(project / "nope.mp4"), metadata={}))
    assert drafts.list_drafts() == []


def test_the_video_stays_where_it_is_if_the_draft_cannot_be_written(project, make, monkeypatch):
    def fail(*_):
        raise OSError("disk full")

    monkeypatch.setattr(drafts, "write_json", fail)

    with pytest.raises(drafts.DraftError, match="disk full"):
        make()

    assert (project / ".mp" / "finished.mp4").read_bytes() == b"video"
    assert os.listdir(project / "output") == []


def test_drafts_are_listed_newest_first_without_anything_else(project, make, monkeypatch):
    first, second = make(), make()
    # The same second is possible, so the order has to come from the ID
    expected = sorted([first["id"], second["id"]], reverse=True)
    (project / "output" / "2026-01-01_old-video.mp4").write_bytes(b"of an earlier version")
    (project / "output" / "holiday").mkdir()
    (project / "output" / "20260101-000000-abcdef").mkdir()
    broken = project / "output" / "20260101-000001-abcdef"
    broken.mkdir()
    (broken / "draft.json").write_text("{")

    assert [draft["id"] for draft in drafts.list_drafts()] == expected


def test_missing_fields_of_an_edited_file_get_defaults(project):
    folder = project / "output" / "20260101-000000-abcdef"
    folder.mkdir(parents=True)
    (folder / "draft.json").write_text('{"title": "Mine", "id": "../../etc"}')

    (draft,) = drafts.list_drafts()

    assert (draft["id"], draft["title"], draft["tags"]) == (folder.name, "Mine", [])


@pytest.mark.parametrize("draft_id", [
    "", ".", "..", "../profile", "../../etc/passwd", "/etc", "20260101-000000-abcdef/..",
    "20260101-000000-abcdef\n", "20260101-000000-ABCDEF", "20260101-000000-abcdef.", "C:\\x",
    "２０260101-000000-abcdef", None, 7,
])
def test_other_ids_never_reach_the_disk(project, draft_id):
    (project / "profile" / "draft.json").write_text("{}")
    (project / "profile" / "video.mp4").write_bytes(b"x")

    assert drafts.get_draft(draft_id) is None
    for action in (
        lambda: drafts.update_draft(draft_id, title="x"),
        lambda: drafts.delete_draft(draft_id),
        lambda: drafts.draft_file(draft_id, "video"),
    ):
        with pytest.raises(drafts.DraftNotFoundError):
            action()
    assert (project / "profile" / "video.mp4").exists()


def test_only_known_files_are_given_out(make):
    draft = make()
    with pytest.raises(ValueError, match="draft.json"):
        drafts.draft_file(draft["id"], "draft.json")


def test_fields_can_be_changed(make):
    draft = make()

    changed = drafts.update_draft(draft["id"], title="  New \n title ", tags=[" x", "x", "y"], description="ü")

    assert (changed["title"], changed["tags"], changed["description"]) == ("New title", ["x", "y"], "ü")
    assert drafts.get_draft(draft["id"]) == changed
    assert changed["script"] == "Buy it."


@pytest.mark.parametrize("fields, message", [
    ({"title": " "}, "cannot be empty"),
    ({"title": "x" * 101}, "longer than 100"),
    ({"title": "\U0001f600" * 51}, "longer than 100"),
    ({"title": None}, "must be a text"),
    ({"description": "x" * 5001}, "longer than 5000"),
    ({"tags": "a,b"}, "list of texts"),
    ({"status": "online"}, "status must be"),
    ({"id": "20260101-000000-abcdef"}, "no editable field 'id'"),
    ({"account_id": "x"}, "no editable field"),
])
def test_unusable_values_change_nothing(make, fields, message):
    draft = make()
    with pytest.raises(ValueError, match=message):
        drafts.update_draft(draft["id"], **{"script": "changed", **fields})
    assert drafts.get_draft(draft["id"]) == draft


@pytest.mark.parametrize("status, message", [
    ("draft", ""), ("failed", ""), ("publishing", "being published"), ("published", "already on YouTube"),
])
def test_the_user_can_only_edit_what_is_not_uploaded_yet(make, status, message):
    draft = drafts.update_draft(make()["id"], status=status)

    if message:
        with pytest.raises(drafts.DraftError, match=message):
            drafts.edit_draft(draft["id"], title="New")
        assert drafts.get_draft(draft["id"]) == draft
    else:
        assert drafts.edit_draft(draft["id"], title="New")["title"] == "New"


def test_an_unknown_draft_cannot_be_edited(project):
    with pytest.raises(drafts.DraftNotFoundError):
        drafts.edit_draft("20260101-000000-abcdef", title="New")


def test_a_draft_can_be_deleted_but_not_while_it_is_published(project, make):
    draft = make()
    drafts.update_draft(draft["id"], status="publishing")
    with pytest.raises(drafts.DraftError, match="being published"):
        drafts.delete_draft(draft["id"])

    assert drafts.fail_interrupted_drafts() == 1
    assert re.search("check YouTube Studio", drafts.get_draft(draft["id"])["error"])

    drafts.delete_draft(draft["id"])
    assert os.listdir(project / "output") == []
    with pytest.raises(drafts.DraftNotFoundError):
        drafts.delete_draft(draft["id"])


def test_processes_do_not_lose_each_others_changes(project, make):
    draft = make()
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); import cache, drafts\n"
        "cache.ROOT_DIR = drafts.ROOT_DIR = sys.argv[2]\n"
        "for _ in range(50): drafts.update_draft(sys.argv[3], **{sys.argv[4]: sys.argv[5]})"
    )
    fields = {"title": "T", "script": "S", "topic": "O"}
    processes = [
        subprocess.Popen([sys.executable, "-c", code, SRC_DIR, str(project), draft["id"], name, value])
        for name, value in fields.items()
    ]

    assert [process.wait(timeout=30) for process in processes] == [0, 0, 0]
    changed = drafts.get_draft(draft["id"])
    assert {name: changed[name] for name in fields} == fields
