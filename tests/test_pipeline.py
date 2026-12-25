import http.server
import io
import json
import os
import threading
import zipfile

import pytest

from automation_project import (
    add_twitter_account,
    add_youtube_account,
    use_fake_twitter,
    use_fake_youtube,
    use_folder,
)

import cache
import config
import drafts
import pipeline
import scheduler
import schedules
import utils


@pytest.fixture
def project(tmp_path, monkeypatch):
    use_folder(monkeypatch, tmp_path)
    add_youtube_account(tmp_path, persona="dry humour", channel_id="UC1")
    add_twitter_account(tmp_path, persona="friendly")
    return tmp_path


@pytest.fixture
def youtube(project, monkeypatch):
    return use_fake_youtube(monkeypatch)


@pytest.fixture
def twitter(project, monkeypatch):
    return use_fake_twitter(monkeypatch)


@pytest.fixture
def crossposts(monkeypatch):
    calls = []

    def crosspost(**arguments):
        calls.append(arguments)
        return crosspost.result

    crosspost.result = None
    crosspost.calls = calls
    monkeypatch.setattr(pipeline, "maybe_crosspost_youtube_short", crosspost)
    return crosspost


# --- Creating ---


def test_a_short_becomes_a_draft(project, youtube):
    progress = []
    (project / ".mp" / f"{utils.get_temp_file_prefix()}voice.wav").write_bytes(b"x")

    draft = pipeline.create_short("yt-1", topic="Bonds", on_progress=lambda *step: progress.append(step))

    (instance,) = youtube.instances
    assert instance.settings == (str(project / "profile"), "finance", "English", "UC1", "dry humour")
    assert instance.tts == "tts-English"
    assert progress == [("topic", 0.0, "Finding a topic")]
    assert (draft["topic"], draft["title"], draft["status"]) == ("Bonds", youtube.title, "draft")
    assert drafts.list_drafts() == [draft]
    assert os.path.isfile(drafts.draft_file(draft["id"], "video"))
    assert not [name for name in os.listdir(project / ".mp") if name.startswith("pid")]
    assert not scheduler.is_work_running()


@pytest.mark.parametrize("account_id, message", [
    ("nope", "no youtube account with the UUID 'nope'"),
    ("tw-1", "no youtube account"),
    ("old", "'Old' has no niche"),
])
def test_an_unusable_account_is_reported(project, youtube, account_id, message):
    cache.add_account("youtube", {"id": "old", "nickname": "Old", "firefox_profile": "/p"})
    with pytest.raises(pipeline.PipelineError, match=message):
        pipeline.create_short(account_id)
    assert youtube.instances == []


def test_a_failed_generation_leaves_nothing_behind(project, youtube):
    youtube.generate_error = RuntimeError("Ollama is not running")
    with pytest.raises(pipeline.PipelineError, match="^Ollama is not running$"):
        pipeline.create_short("yt-1")
    assert drafts.list_drafts() == []
    assert not scheduler.is_work_running()


def test_waiting_is_reported_so_that_it_can_be_cancelled(project, youtube, monkeypatch):
    class Cancelled(BaseException):
        pass

    def cancel(stage, fraction, message):
        assert (stage, fraction, message) == ("topic", 0.0, pipeline.WAITING_MESSAGE)
        raise Cancelled

    monkeypatch.setattr(scheduler, "_try_work_lock", lambda timeout=0: False)
    with pytest.raises(Cancelled):
        pipeline.create_short("yt-1", on_progress=cancel)
    assert youtube.instances == []


def test_the_real_classes_accept_the_accounts(project):
    youtube = pipeline._create_youtube(cache.get_account("youtube", "yt-1"), print)
    twitter = pipeline._create_twitter(cache.get_account("twitter", "tw-1"))

    assert (youtube.niche, youtube.persona, youtube.channel_id) == ("finance", "dry humour", "UC1")
    assert (youtube._account_uuid, youtube._account_nickname) == ("yt-1", "Channel yt-1")
    assert (twitter.topic, twitter.persona) == ("finance", "friendly")


# --- Publishing ---


def test_a_draft_is_published_with_its_edited_texts(project, youtube, crossposts):
    draft = pipeline.create_short("yt-1")
    drafts.update_draft(draft["id"], title="Better title", tags=["x"])

    published = pipeline.publish_draft(draft["id"], visibility="private")

    instance = youtube.instances[-1]
    video_path = drafts.draft_file(draft["id"], "video")
    metadata = {"title": "Better title", "description": "About ETFs", "tags": ["x"]}
    assert instance.uploaded == (metadata, video_path, True)
    assert (instance.visibility, instance.draft_status, instance.quits) == ("private", "publishing", 1)
    assert (published["status"], published["error"]) == ("published", "")
    assert published["url"] == "https://www.youtube.com/watch?v=abc"
    assert drafts.get_draft(draft["id"]) == published
    assert crossposts.calls == [
        {"video_path": video_path, "title": "Better title", "interactive": False}
    ]

    # Nothing is uploaded twice
    with pytest.raises(pipeline.PipelineError, match="already online"):
        pipeline.publish_draft(draft["id"])
    assert len(youtube.instances) == 2


def test_the_configured_visibility_is_the_default(youtube, crossposts):
    pipeline.publish_draft(pipeline.create_short("yt-1")["id"])
    assert youtube.instances[-1].visibility is None


@pytest.mark.parametrize("result, message", [
    (False, "The upload to YouTube failed"),
    (RuntimeError("profile in use"), "profile in use"),
])
def test_a_failed_upload_can_be_repeated(youtube, crossposts, result, message):
    draft = pipeline.create_short("yt-1")
    youtube.upload_result = result

    with pytest.raises(pipeline.PipelineError, match=message):
        pipeline.publish_draft(draft["id"])

    failed = drafts.get_draft(draft["id"])
    assert failed["status"] == "failed"
    assert message in failed["error"]
    assert youtube.instances[-1].quits == 1
    assert crossposts.calls == []

    youtube.upload_result = True
    published = pipeline.publish_draft(draft["id"])
    assert (published["status"], published["error"]) == ("published", "")


def test_ctrl_c_during_an_upload_warns_about_a_second_one(youtube, crossposts):
    draft = pipeline.create_short("yt-1")
    youtube.upload_result = KeyboardInterrupt()

    with pytest.raises(KeyboardInterrupt):
        pipeline.publish_draft(draft["id"])

    failed = drafts.get_draft(draft["id"])
    assert (failed["status"], failed["error"]) == ("failed", drafts.INTERRUPTED_MESSAGE)
    assert not scheduler.is_work_running()


def test_a_draft_whose_process_crashed_is_corrected(project, youtube, monkeypatch):
    draft = pipeline.create_short("yt-1")
    drafts.update_draft(draft["id"], status="publishing")

    with monkeypatch.context() as patch:
        patch.setattr(scheduler, "_try_work_lock", lambda timeout=0: False)
        scheduler.recover_drafts()
        assert drafts.get_draft(draft["id"])["status"] == "publishing"

    scheduler.recover_drafts()
    assert drafts.get_draft(draft["id"])["status"] == "failed"
    assert not scheduler.is_work_running()


def test_a_crashed_upload_is_only_repeated_after_a_warning(youtube, crossposts):
    draft = pipeline.create_short("yt-1")
    drafts.update_draft(draft["id"], status="publishing")

    with pytest.raises(pipeline.PipelineError, match="may be online already"):
        pipeline.publish_draft(draft["id"])

    assert len(youtube.instances) == 1
    assert drafts.get_draft(draft["id"])["error"] == drafts.INTERRUPTED_MESSAGE
    # The user has seen it now
    assert pipeline.publish_draft(draft["id"])["status"] == "published"


def test_an_upload_that_waited_for_a_failing_one_does_not_repeat_it(youtube, crossposts, monkeypatch):
    draft = pipeline.create_short("yt-1")
    real_work = pipeline.exclusive_work

    def fail_meanwhile(on_wait=None):
        drafts.update_draft(draft["id"], status="failed", error="No answer. The video may be online already.")
        return real_work(on_wait)

    monkeypatch.setattr(pipeline, "exclusive_work", fail_meanwhile)
    with pytest.raises(pipeline.PipelineError, match="may be online already"):
        pipeline.publish_draft(draft["id"])
    assert len(youtube.instances) == 1


def test_music_is_downloaded_before_the_first_video(project, youtube):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as file:
        file.writestr("calm.mp3", b"music")
    requests = []

    class Server(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(archive.getvalue())

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    try:
        config.save_config({"zip_url": f"http://127.0.0.1:{server.server_port}/songs.zip"})
        for _ in range(2):
            pipeline.create_short("yt-1")
    finally:
        server.shutdown()
        server.server_close()

    assert (project / "Songs" / "calm.mp3").read_bytes() == b"music"
    assert requests == ["/songs.zip"]


def test_an_account_without_a_firefox_profile_only_makes_drafts(youtube, crossposts):
    cache.update_account("youtube", "yt-1", lambda account: account.pop("firefox_profile"))
    draft = pipeline.create_short("yt-1")

    for action in (lambda: pipeline.publish_draft(draft["id"]), lambda: pipeline.run_account("youtube", "yt-1")):
        with pytest.raises(pipeline.PipelineError, match="Firefox profile of 'Channel yt-1' is missing"):
            action()

    # Neither was another video made for nothing, nor was this one marked as failed
    assert drafts.list_drafts() == [draft]
    assert "Created the draft" in pipeline.run_account("youtube", "yt-1", "draft")


@pytest.mark.parametrize("outcome", [False, RuntimeError("no network")])
def test_a_failed_cross_post_does_not_look_like_a_failed_upload(youtube, monkeypatch, outcome):
    def crosspost(**_):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(pipeline, "maybe_crosspost_youtube_short", crosspost)

    draft = pipeline.publish_draft(pipeline.create_short("yt-1")["id"])

    assert draft["status"] == "published"
    assert "cross-post via Post Bridge failed" in draft["error"]
    assert drafts.get_draft(draft["id"]) == draft


def test_an_uploaded_video_counts_even_if_the_draft_cannot_be_saved(youtube, crossposts, monkeypatch, capsys):
    draft = pipeline.create_short("yt-1")
    update_draft = drafts.update_draft

    def fail_later(draft_id, **fields):
        if fields.get("status") == "published":
            raise OSError("disk full")
        return update_draft(draft_id, **fields)

    monkeypatch.setattr(drafts, "update_draft", fail_later)

    assert pipeline.publish_draft(draft["id"])["status"] == "published"
    assert "The video is online, but" in capsys.readouterr().out


@pytest.mark.parametrize("draft_id", ["../../etc", "20260101-000000-abcdef"])
def test_an_unknown_draft_is_reported(youtube, draft_id):
    with pytest.raises(pipeline.PipelineError, match="There is no draft"):
        pipeline.publish_draft(draft_id)


def test_a_draft_of_a_deleted_account_is_kept(youtube):
    draft = pipeline.create_short("yt-1")
    cache.remove_account("youtube", "yt-1")
    with pytest.raises(pipeline.PipelineError, match="no youtube account"):
        pipeline.publish_draft(draft["id"])
    assert drafts.get_draft(draft["id"])["status"] == "draft"


# --- Tweets ---


def test_a_tweet_is_written_without_being_published(project, twitter):
    assert pipeline.generate_tweet("tw-1") == twitter.text
    assert twitter.instances[0].settings == (
        "tw-1", "Bot tw-1", str(project / "profile"), "finance", "friendly"
    )
    assert twitter.posted == []


@pytest.mark.parametrize("error", [None, RuntimeError("not logged in")])
def test_publishing_a_tweet_closes_the_browser(twitter, error):
    twitter.error = error
    if error:
        with pytest.raises(pipeline.PipelineError, match="not logged in"):
            pipeline.publish_tweet("tw-1", "Hello")
    else:
        pipeline.publish_tweet("tw-1", "Hello")
        assert twitter.posted == ["Hello"]
    assert twitter.instances[0].quits == 1


@pytest.mark.parametrize("text, message", [(" \n", "no text"), ("word " * 70, "349 of 280 characters")])
def test_a_text_is_never_cut_or_empty(twitter, text, message):
    with pytest.raises(pipeline.PipelineError, match=message):
        pipeline.publish_tweet("tw-1", text)
    assert twitter.instances == []


# --- Schedules ---


@pytest.mark.parametrize("mode, status, uploads", [("publish", "published", 1), ("draft", "draft", 0)])
def test_a_schedule_publishes_or_only_creates_a_draft(youtube, crossposts, mode, status, uploads):
    schedule = schedules.add_schedule("youtube", "yt-1", ["10:00"], mode)

    summary = pipeline.run_schedule(schedule["id"])

    (draft,) = drafts.list_drafts()
    assert draft["status"] == status
    assert len(crossposts.calls) == uploads
    assert (draft["url"] or draft["id"]) in summary
    stored = schedules.get_schedule(schedule["id"])
    assert stored["last_status"] == "success"
    assert stored["last_run"]


def test_a_failed_schedule_says_why_and_keeps_the_video(youtube, crossposts):
    schedule = schedules.add_schedule("youtube", "yt-1", ["10:00"])
    youtube.upload_result = False

    with pytest.raises(pipeline.PipelineError):
        pipeline.run_schedule(schedule["id"])

    assert schedules.get_schedule(schedule["id"])["last_status"] == "failed: The upload to YouTube failed."
    assert [draft["status"] for draft in drafts.list_drafts()] == ["failed"]


def test_a_scheduled_tweet_is_posted(twitter):
    schedule = schedules.add_schedule("twitter", "tw-1", ["10:00"])
    pipeline.run_schedule(schedule["id"])
    assert twitter.posted == [twitter.text]


def test_a_removed_schedule_does_not_run(twitter):
    with pytest.raises(pipeline.PipelineError, match="There is no schedule"):
        pipeline.run_schedule("gone")
    assert twitter.instances == []


def test_a_real_video_gets_a_thumbnail(project, youtube):
    """The real extract_thumbnail() with a real, tiny video."""
    import subprocess

    from imageio_ffmpeg import get_ffmpeg_exe
    from PIL import Image

    generate_video = youtube.generate_video

    def generate_real_video(self, tts, topic=None, preview=None):
        path = generate_video(self, tts, topic)
        subprocess.run([
            get_ffmpeg_exe(), "-y", "-loglevel", "error", "-f", "lavfi",
            "-i", "color=red:size=108x192:rate=10:duration=1", "-pix_fmt", "yuv420p", path,
        ], check=True)
        return path

    youtube.generate_video = generate_real_video

    draft = pipeline.create_short("yt-1")

    with Image.open(drafts.draft_file(draft["id"], "thumbnail")) as image:
        assert image.format == "JPEG"
        assert image.width < image.height
    assert json.loads((project / "output" / draft["id"] / "draft.json").read_text())["id"] == draft["id"]
