"""
The upload, with a real headless Firefox and a local page that behaves like YouTube Studio:
Trusted Types, suggestions for hashtags, late file name as title, slow upload.
"""

import json
import os
import signal
import sys
import threading

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import pytest

from selenium.common.exceptions import WebDriverException
from selenium.webdriver.common.by import By

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import cache
import config
import youtube_studio as module
from browser import BrowserError, create_firefox
from classes.YouTube import YouTube

DEFAULT_CHANNEL = "UCdefaultdefaultdefault1"
OTHER_CHANNEL = "UCotherotherotherother12"
VIDEO_ID = "abc-DEF_123"

STUDIO_PAGE = """<!doctype html><meta charset="utf-8">
<style>
  [hidden] { display: none !important }
  #textbox { min-height: 30px; width: 500px; border: 1px solid; white-space: pre-wrap }
  #suggestions { position: fixed; inset: 0; opacity: 0.5; background: #ccc }
  .spacer { height: 900px }
</style>
<ytcp-uploads-dialog>
<ytcp-uploads-file-picker><input type="file" style="display: none"></ytcp-uploads-file-picker>
<div id="dialog" hidden>
  <div class="step">
    <ytcp-social-suggestions-textbox id="title-textarea"><div id="textbox" contenteditable></div></ytcp-social-suggestions-textbox>
    <ytcp-social-suggestions-textbox id="description-textarea"><div id="textbox" contenteditable></div></ytcp-social-suggestions-textbox>
    <div id="suggestions" hidden><ytcp-hashtag-suggestion id="social-suggestion-0">#suggested</ytcp-hashtag-suggestion></div>
    <div class="spacer"></div>
    <tp-yt-paper-radio-button name="VIDEO_MADE_FOR_KIDS_MFK" aria-checked="false">Yes</tp-yt-paper-radio-button>
    <tp-yt-paper-radio-button name="VIDEO_MADE_FOR_KIDS_NOT_MFK" aria-checked="false">No</tp-yt-paper-radio-button>
    <ytcp-button id="toggle-button">Show more</ytcp-button>
    <ytcp-form-input-container id="tags-container" hidden><input id="text-input"></ytcp-form-input-container>
  </div>
  <div class="step" hidden>Video elements</div>
  <div class="step" hidden>Checks</div>
  <div class="step" hidden>
    <tp-yt-paper-radio-button name="PRIVATE" aria-checked="true"><div id="radioLabel">Private</div></tp-yt-paper-radio-button>
    <tp-yt-paper-radio-button name="UNLISTED" aria-checked="false"><div id="radioLabel">Unlisted</div></tp-yt-paper-radio-button>
    <tp-yt-paper-radio-button name="PUBLIC" aria-checked="false"><div id="radioLabel">Public</div></tp-yt-paper-radio-button>
  </div>
  <ytcp-video-info></ytcp-video-info>
  <ytcp-video-upload-progress uploading>Uploading 10% ...</ytcp-video-upload-progress>
  <ytcp-button id="next-button">Next</ytcp-button>
  <ytcp-button id="done-button" hidden>Save</ytcp-button>
</div>
<div class="error-short" hidden>Daily upload limit reached</div>
</ytcp-uploads-dialog>
<ytcp-prechecks-warning-dialog hidden><button id="secondary-action-button">Publish anyway</button></ytcp-prechecks-warning-dialog>
<script>
const mode = MODE, $ = selector => document.querySelector(selector)
const progress = $('ytcp-video-upload-progress'), dialog = $('#dialog'), list = $('#suggestions')
const steps = [...document.querySelectorAll('.step')]
const [title, description] = document.querySelectorAll('#textbox')
let step = 0

$('input').onchange = event => {
  const name = event.target.files[0].name
  if (mode.limit) { $('.error-short').hidden = false; return }
  setTimeout(() => { dialog.hidden = false }, 300)
  // Studio fills in the file name a bit later
  if (mode.lateTitle) description.onfocus = () => { title.textContent = name; description.onfocus = null }
  else setTimeout(() => { title.textContent = name }, 500)
  setTimeout(() => {
    progress.removeAttribute('uploading')
    progress.textContent = 'Upload complete ... Processing will begin shortly'
  }, mode.uploadTime)
  if (!mode.noLink) setTimeout(() => {
    const link = document.createElement('a')
    link.className = 'ytcp-video-info'
    link.href = 'https://youtube.com/shorts/VIDEO_ID'
    link.textContent = link.href
    $('ytcp-video-info').append(link)
  }, 400)
}

const tags = []
$('#toggle-button').onclick = () => { $('#tags-container').hidden = mode.noTags || !$('#tags-container').hidden }
$('#text-input').addEventListener('input', event => {
  const parts = event.target.value.split(',')
  event.target.value = parts.pop()
  tags.push(...parts)
})

const hashtag = () => /(^|\\s)[#@]\\S+$/.test(getSelection().anchorNode?.textContent.slice(0, getSelection().anchorOffset) || '')
for (const box of [title, description]) {
  box.addEventListener('input', () => { list.hidden = !hashtag() })
  box.addEventListener('keydown', event => {
    // Selenium types a line break as '\\n'
    if (['Enter', '\\n'].includes(event.key) && !list.hidden) {
      event.preventDefault()
      document.execCommand('insertText', false, 'PICKED')
    }
  })
}

for (const radio of document.querySelectorAll('tp-yt-paper-radio-button')) radio.onclick = () => {
  for (const other of radio.parentElement.querySelectorAll('tp-yt-paper-radio-button'))
    other.setAttribute('aria-checked', other === radio)
}

const checked = index => steps[index].querySelector('[aria-checked=true]')?.getAttribute('name') || null
$('#next-button').onclick = event => {
  if (event.target.getAttribute('aria-disabled') === 'true' || !checked(0)) return
  event.target.setAttribute('aria-disabled', 'true')
  setTimeout(() => {
    steps[step].hidden = true
    steps[++step].hidden = false
    event.target.removeAttribute('aria-disabled')
    $('#next-button').hidden = step === 3
    $('#done-button').hidden = step !== 3
  }, 300)
}

const publish = () => fetch('/published', {
  method: 'POST',
  body: JSON.stringify({
    title: title.innerText, description: description.innerText,
    kids: checked(0), visibility: checked(3), tags,
    uploading: progress.hasAttribute('uploading'), channel: location.pathname.split('/')[2],
  }),
}).then(() => { dialog.hidden = true })
$('#done-button').onclick = () => {
  if (mode.stuck) return
  if (mode.warning) { $('ytcp-prechecks-warning-dialog').hidden = false; return }
  publish()
}
$('#secondary-action-button').onclick = () => {
  $('ytcp-prechecks-warning-dialog').hidden = true
  publish()
}
</script>"""

LIST_PAGE = """<!doctype html><meta charset="utf-8">
<ytcp-video-row><a href="/video/old_old_old/edit">An older video</a></ytcp-video-row>
<ytcp-video-row><a href="/video/VIDEO_ID/edit">TITLE</a></ytcp-video-row>"""


class Studio(BaseHTTPRequestHandler):
    def do_GET(self):
        server = self.server
        path = urlparse(self.path).path
        server.visited.append(path)

        if path == "/" and server.signed_in:
            self.send_response(302)
            self.send_header("Location", f"/channel/{DEFAULT_CHANNEL}")
            self.end_headers()
            return

        if path.endswith("/videos/upload"):
            channel = path.split("/")[2]
            if server.forced_channel and channel != server.forced_channel:
                self.send_response(302)
                self.send_header("Location", f"/channel/{server.forced_channel}/videos/upload")
                self.end_headers()
                return
            page = STUDIO_PAGE.replace("MODE", json.dumps(server.mode), 1)
        elif path.endswith("/videos/short"):
            title = server.published[-1]["title"].strip() if server.published else ""
            page = LIST_PAGE.replace("TITLE", title)
        else:
            page = "<!doctype html>Sign in"

        content = page.replace("VIDEO_ID", VIDEO_ID).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Content-Security-Policy", "require-trusted-types-for 'script'")
        self.end_headers()
        self.wfile.write(content)

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.published.append(json.loads(body))
        if self.server.on_published:
            self.server.on_published()
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def studio(monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), Studio)
    server.mode = {"uploadTime": 600}
    server.visited, server.published = [], []
    server.signed_in, server.forced_channel = True, None
    server.on_published = None
    server.url = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    monkeypatch.setattr(module, "YOUTUBE_STUDIO_URL", server.url)
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def firefoxes(monkeypatch):
    """The browsers that were started. Every test must leave them closed."""
    started = []

    def start(path):
        started.append(create_firefox(path))
        return started[-1]

    monkeypatch.setattr(module, "create_firefox", start)
    yield started
    running = [browser for browser in started if browser.service.process.poll() is None]
    for browser in running:
        browser.quit()
    assert not running, "Firefox was not closed"


def _configure(root, **values):
    values = {"verbose": True, "headless": True, **values}
    (root / "config.json").write_text(json.dumps(values))


@pytest.fixture
def youtube(tmp_path, monkeypatch, studio, firefoxes):
    for target in (config, cache):
        monkeypatch.setattr(target, "ROOT_DIR", str(tmp_path))
    (tmp_path / "profile").mkdir()
    _configure(tmp_path, is_for_kids=False)
    (tmp_path / "video.mp4").write_bytes(b"0" * 1000)
    cache.add_account("youtube", {"id": "yt-1", "videos": []})

    youtube = YouTube("yt-1", "nick", str(tmp_path / "profile"), "space", "English")
    youtube.video_path = str(tmp_path / "video.mp4")
    youtube.metadata = {
        "title": "Why cats \U0001F63A sleep, isn't it cute? #cats #shorts",
        "description": "First line\n\nTags: #cats #日本\nLast \U0001F600 line\twith #tag",
        "tags": ["cats", "big cats", "日本"],
    }
    return youtube


def _words(text):
    return text.replace("\u00a0", " ").split()


def test_upload(youtube, studio, firefoxes, capsys):
    # Issue 274: clear() is blocked, and the hashtag list covers the description
    studio.mode["uploadTime"] = 9000
    expected = dict(youtube.metadata)

    assert youtube.upload_video() is True, capsys.readouterr().out

    (video,) = studio.published
    assert _words(video["title"]) == _words(expected["title"])
    assert _words(video["description"]) == _words(expected["description"])
    assert video["description"].startswith("First line\n\nTags:")
    # The third radio button is "Public" here, only the name is reliable
    assert video["visibility"] == "UNLISTED"
    assert video["kids"] == "VIDEO_MADE_FOR_KIDS_NOT_MFK"
    assert video["uploading"] is False
    assert video["channel"] == DEFAULT_CHANNEL
    assert video["tags"] == ["cats", "big cats", "日本"]

    url = f"https://www.youtube.com/watch?v={VIDEO_ID}"
    assert youtube.uploaded_video_url == url
    (saved,) = youtube.get_videos()
    assert saved["url"] == url
    assert saved["title"] == expected["title"]
    assert len(firefoxes) == 1


def test_clear_is_blocked_by_the_test_page(youtube, studio):
    """Makes sure that the page above reproduces issue 274."""
    youtube.browser.get(f"{studio.url}/channel/{DEFAULT_CHANNEL}/videos/upload")
    youtube.browser.execute_script("document.querySelector('#dialog').hidden = false")
    textbox = youtube.browser.find_element(By.ID, "textbox")
    textbox.send_keys("text")
    with pytest.raises(WebDriverException, match="blocked by CSP"):
        textbox.clear()
    youtube.quit()


def test_configured_channel_for_kids_with_warning_and_without_link(youtube, studio, tmp_path):
    # Issue 83
    _configure(tmp_path, verbose=False, is_for_kids=True, youtube_visibility="private")
    studio.mode.update(warning=True, noLink=True)
    other = YouTube("yt-1", "nick", youtube._studio._fp_profile_path, "space", "English", channel_id=OTHER_CHANNEL)
    other.video_path, other.metadata = youtube.video_path, youtube.metadata

    assert other.upload_video() is True

    (video,) = studio.published
    assert video["channel"] == OTHER_CHANNEL
    assert video["kids"] == "VIDEO_MADE_FOR_KIDS_MFK"
    assert video["visibility"] == "PRIVATE"
    assert "/" not in studio.visited
    # Taken from the list of videos, where the first one is an older video
    assert other.uploaded_video_url.endswith(VIDEO_ID)


def test_wrong_channel_is_refused(youtube, studio, capsys):
    studio.forced_channel = DEFAULT_CHANNEL
    other = YouTube("yt-1", "nick", youtube._studio._fp_profile_path, "space", "English", channel_id=OTHER_CHANNEL)
    other.video_path, other.metadata = youtube.video_path, youtube.metadata

    assert other.upload_video() is False
    assert f"instead of {OTHER_CHANNEL}" in capsys.readouterr().out
    assert studio.published == []


@pytest.mark.parametrize(
    "mode, message",
    [
        ({"limit": True}, 'YouTube says: "Daily upload limit reached"'),
        ({"stuck": True}, "did not confirm that the video was saved"),
        ({"uploadTime": 60000}, "The upload did not finish in time"),
    ],
)
def test_failures_have_a_reason(youtube, studio, monkeypatch, capsys, mode, message):
    # Issues 182 and 225: the error was swallowed
    monkeypatch.setattr(module, "STUDIO_TIMEOUT", 4)
    monkeypatch.setattr(module, "UPLOAD_TIMEOUT", 1)
    studio.mode.update(mode)

    assert youtube.upload_video() is False

    output = capsys.readouterr().out
    assert "Failed to upload the video" in output
    assert message in output
    assert studio.published == []
    assert youtube.get_videos() == []
    # Only after the last click, nobody knows whether the video is online
    assert ("may be online already" in youtube.upload_error) == ("stuck" in mode)
    assert "UploadError" not in youtube.upload_error


@pytest.mark.skipif(os.name == "nt", reason="uses POSIX signals")
def test_a_browser_that_crashes_after_the_upload_is_no_simple_failure(youtube, studio, firefoxes):
    studio.on_published = lambda: os.kill(
        firefoxes[0].capabilities["moz:processID"], signal.SIGKILL
    )

    assert youtube.upload_video() is False

    assert len(studio.published) == 1
    assert "Firefox stopped answering" in youtube.upload_error
    assert "may be online already, so check YouTube Studio" in youtube.upload_error


def test_signed_out_profile(youtube, studio, monkeypatch, capsys):
    monkeypatch.setattr(module, "STUDIO_TIMEOUT", 1)
    studio.signed_in = False
    assert youtube.upload_video() is False
    assert "logged in to YouTube" in capsys.readouterr().out


def test_ctrl_c_is_not_swallowed_and_closes_firefox(youtube, monkeypatch):
    def interrupt(name, label):
        raise KeyboardInterrupt

    monkeypatch.setattr(youtube._studio, "_select_radio", interrupt)
    with pytest.raises(KeyboardInterrupt):
        youtube.upload_video()


def test_published_video_counts_as_uploaded(youtube, studio, monkeypatch, capsys):
    # Otherwise the user uploads it again
    cache.remove_account("youtube", "yt-1")
    monkeypatch.setattr(module, "TAGS_TIMEOUT", 1)
    studio.mode.update(lateTitle=True, noTags=True)
    stages = []
    youtube._on_progress = lambda *progress: stages.append(progress)

    assert youtube.upload_video("public") is True

    (video,) = studio.published
    assert video["visibility"] == "PUBLIC"
    assert {stage for stage, _, _ in stages} == {"upload"}
    fractions = [fraction for _, fraction, _ in stages]
    assert fractions == sorted(fractions) and fractions[0] == 0
    assert _words(video["title"]) == _words(youtube.metadata["title"])
    output = capsys.readouterr().out
    assert "Could not save the video in the list" in output
    assert "did not accept the tags" in output


def test_missing_video_or_browser(youtube, firefoxes, monkeypatch, capsys):
    path, youtube.video_path = youtube.video_path, "/gone.mp4"
    assert youtube.upload_video() is False
    assert "There is no video to upload: /gone.mp4" in capsys.readouterr().out
    assert "There is no video to upload" in youtube.upload_error
    assert firefoxes == []

    def fail(path):
        raise BrowserError("The profile is in use")

    youtube.video_path = path
    monkeypatch.setattr(module, "create_firefox", fail)
    assert youtube.upload_video("secret") is False
    assert "Unknown visibility 'secret'" in youtube.upload_error
    assert youtube.upload_video() is False
    assert "The profile is in use" in capsys.readouterr().out
