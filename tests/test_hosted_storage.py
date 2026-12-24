"""The bucket for finished videos: signatures, links, and that nothing is lost or left behind."""
import os
import re
import threading

from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
import requests

from test_hosted import (  # noqa: F401 (fixtures)
    PASSWORD, add_channel, finish, get_dashboard, inbox, join, make_app, make_short, wait_for_jobs,
)

from hosted import __main__ as program
from hosted.storage import Storage, StorageError, get_key

USER, DRAFT = "a" * 32, "20270101-120000-abcdef"


class Bucket(BaseHTTPRequestHandler):
    """Answers like R2, one file per page of the list. Checks each signature again."""

    def log_message(self, *_):
        pass

    def answer(self, status, body=b"", **headers):
        self.send_response(status)
        for name, value in {"Content-Length": str(len(body)), **headers}.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def handle_request(self):
        server = self.server
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        url = urlsplit(self.path)
        query = {name: values[0] for name, values in parse_qs(url.query, keep_blank_values=True).items()}
        if server.is_broken:
            return self.answer(500, b"<Error><Code>InternalError</Code></Error>")

        given = query.get("X-Amz-Signature") or self.headers.get("Authorization", "").rpartition("Signature=")[2]
        text = url.query.partition("&X-Amz-Signature=")[0]
        names = ["host"] if "X-Amz-Signature" in query else ["host", "x-amz-content-sha256", "x-amz-date"]
        time = datetime.strptime(query.get("X-Amz-Date") or self.headers["x-amz-date"], "%Y%m%dT%H%M%SZ")
        expected = server.storage._sign(self.command, url.path, text, {name: self.headers[name] for name in names},
                                        "UNSIGNED-PAYLOAD", time.replace(tzinfo=timezone.utc))
        if given != expected:
            return self.answer(403, b"<Error><Code>SignatureDoesNotMatch</Code></Error>")

        key = unquote(url.path).removeprefix("/shorts-bucket").removeprefix("/")
        server.requests.append((self.command, key))
        if self.command == "PUT":
            server.files[key] = (body, self.headers["Content-Type"])
            return self.answer(200)
        if self.command == "DELETE":
            server.files.pop(key, None)
            return self.answer(204)
        if not key:
            found = sorted(name for name in server.files if name.startswith(query["prefix"]))
            start = int(query.get("continuation-token", "0"))
            items = "".join(f"<Contents><Key>{name}</Key></Contents>" for name in found[start:start + 1])
            more = f"<NextContinuationToken>{start + 1}</NextContinuationToken>" if start + 1 < len(found) else ""
            xmlns = "http://s3.amazonaws.com/doc/2006-03-01/"
            return self.answer(200, f'<ListBucketResult xmlns="{xmlns}">{items}{more}</ListBucketResult>'.encode())
        if key not in server.files:
            return self.answer(404, b"<Error><Code>NoSuchKey</Code></Error>")
        extra = {"Content_Type": server.files[key][1]}
        if "response-content-disposition" in query:
            extra["Content_Disposition"] = query["response-content-disposition"]
        content = server.files[key][0]
        if part := re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers.get("Range", "")):
            return self.answer(206, content[int(part[1]):int(part[2]) + 1], **extra)
        return self.answer(200, content, **extra)

    do_GET = do_PUT = do_DELETE = handle_request


@pytest.fixture
def bucket():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Bucket)
    server.files, server.requests, server.is_broken = {}, [], False
    server.storage = Storage(f"http://127.0.0.1:{server.server_port}", "shorts-bucket", "key", "secret")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def app(make_app, bucket, monkeypatch):  # noqa: F811
    from hosted import server

    # make_app() knows nothing of a storage
    original = server.HostedApp.__init__
    monkeypatch.setattr(server.HostedApp, "__init__",
                        lambda self, limits, mailer: original(self, limits, mailer, bucket.storage))
    return make_app()


def get_video(app, draft):
    return os.path.join(get_dashboard(app).folder, "output", draft, "video.mp4")


def finish_short(app, visitor, topic="Cats"):
    channel = add_channel(visitor)
    make_short(visitor, channel, topic)
    return wait_for_jobs(app)[0]["result"]["draft_id"]


def test_the_signature_is_the_one_from_the_documentation():
    # https://docs.aws.amazon.com/AmazonS3/latest/API/sigv4-query-string-auth.html
    storage = Storage("https://examplebucket.s3.amazonaws.com", "", "AKIAIOSFODNN7EXAMPLE",
                      "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "us-east-1")
    query = ("X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=AKIAIOSFODNN7EXAMPLE%2F20130524%2Fus-east-1%2Fs3%2F"
             "aws4_request&X-Amz-Date=20130524T000000Z&X-Amz-Expires=86400&X-Amz-SignedHeaders=host")
    signature = storage._sign("GET", "/test.txt", query, {"host": "examplebucket.s3.amazonaws.com"},
                              "UNSIGNED-PAYLOAD", datetime(2013, 5, 24, tzinfo=timezone.utc))
    assert signature == "aeeed9bbccd4d02ee5c0109b86d86835f995330da4c265957d157751f604d404"
    assert "bPxRfiCY" not in repr(storage)


def test_files_come_and_go(bucket, tmp_path):
    storage, path = bucket.storage, tmp_path / "video.mp4"
    path.write_bytes(b"0123456789")
    keys = [get_key(USER, f"20270101-12000{number}-abcdef") for number in range(3)]
    for key in keys:
        storage.upload(str(path), key)
    # The list has several pages
    assert list(storage.list_keys()) == keys
    link = storage.create_link(keys[0], "Käse & mehr.mp4")
    response = requests.get(link, headers={"Range": "bytes=2-4"}, timeout=5)
    assert (response.status_code, response.content) == (206, b"234")
    assert response.headers["Content-Disposition"] == "attachment; filename*=UTF-8''K%C3%A4se%20%26%20mehr.mp4"
    assert requests.get(link.replace("abcdef", "abcdee"), timeout=5).status_code == 403
    storage.delete(keys[0])
    storage.delete(keys[0])
    assert list(storage.list_keys()) == keys[1:]


def test_errors_do_not_contain_the_link(bucket, tmp_path):
    bucket.is_broken = True
    with pytest.raises(StorageError, match="^DELETE did not work: 500 InternalError$"):
        bucket.storage.delete(get_key(USER, DRAFT))
    with pytest.raises(StorageError, match="cannot be read"):
        bucket.storage.upload(str(tmp_path / "missing.mp4"), get_key(USER, DRAFT))
    with pytest.raises(ValueError, match="not a video"):
        get_key(USER, "../../users.db")


def test_a_finished_video_moves_to_the_bucket(app, bucket, join, finish):  # noqa: F811
    ann = join(app)
    draft = finish_short(app, ann, "Why do cats purr?")
    user_id = app.store.find_user("ann@example.com")["id"]
    assert list(bucket.files) == [f"shorts/{user_id}/{draft}.mp4"]
    assert not os.path.exists(get_video(app, draft))

    response = ann.client.get(f"/media/{draft}/video", headers=ann.headers, follow_redirects=False)
    assert response.status_code == 302 and response.headers["cache-control"] == "no-store"
    assert requests.get(response.headers["location"], timeout=5).content.startswith(b"video of ")
    response = ann.client.get(f"/media/{draft}/video?download=1", headers=ann.headers, follow_redirects=False)
    answer = requests.get(response.headers["location"], timeout=5)
    assert answer.headers["Content-Disposition"] == "attachment; filename*=UTF-8''Why%20do%20cats%20purr.mp4"
    # The picture stays, and the page may play from the bucket and nowhere else
    assert ann.get(f"/media/{draft}/thumbnail").status_code == 200
    assert f"media-src 'self' {bucket.storage.endpoint};" in ann.get("/app").headers["content-security-policy"]
    assert ann.get("/api/session").json()["hosted"]["video_host"]

    bob = join(app, "bob@example.com", "192.0.2.2")
    assert bob.client.get(f"/media/{draft}/video", headers=bob.headers, follow_redirects=False).status_code == 404

    assert ann.send("DELETE", f"/api/drafts/{draft}").status_code == 200
    assert bucket.files == {}
    assert ann.get(f"/media/{draft}/video").status_code == 404


def test_a_broken_bucket_loses_nothing(app, bucket, join, finish, capsys):  # noqa: F811
    ann = join(app)
    bucket.is_broken = True
    draft = finish_short(app, ann)
    assert "InternalError" in capsys.readouterr().err
    assert ann.get(f"/media/{draft}/video").content.startswith(b"video of ")
    app.workspaces.tidy()
    assert os.path.exists(get_video(app, draft))

    bucket.is_broken = False
    app.workspaces.tidy()
    assert len(bucket.files) == 1 and not os.path.exists(get_video(app, draft))

    bucket.is_broken = True
    assert ann.send("DELETE", f"/api/drafts/{draft}").status_code == 200
    bucket.is_broken = False
    assert len(bucket.files) == 1
    app.workspaces.tidy()
    assert bucket.files == {}


def test_tidying_up_only_deletes_lost_videos(app, bucket, join, finish):  # noqa: F811
    lost = {get_key(USER, DRAFT): (b"", ""), "shorts/notes.txt": (b"", ""), "other/file.mp4": (b"", "")}
    bucket.files.update(lost)
    # A new server without users may just have lost its disk
    app.workspaces.tidy()
    assert set(bucket.files) == set(lost)
    draft = finish_short(app, join(app))
    app.workspaces.tidy()
    assert get_key(USER, DRAFT) not in bucket.files
    assert len(bucket.files) == 3 and any(draft in key for key in bucket.files)


def test_a_deleted_account_takes_its_videos_along(app, bucket, join, finish):  # noqa: F811
    ann = join(app)
    finish_short(app, ann)
    bucket.files[get_key(USER, DRAFT)] = (b"of somebody else", "")
    assert ann.post("/api/user/delete", {"password": PASSWORD}).status_code == 200
    assert list(bucket.files) == [get_key(USER, DRAFT)]


def test_the_storage_comes_from_the_environment(bucket, monkeypatch, capsys):
    names = ("ENDPOINT", "BUCKET", "ACCESS_KEY", "SECRET_KEY", "REGION")
    for name in names:
        monkeypatch.delenv(f"MPV2_STORAGE_{name}", raising=False)
    assert Storage.from_environment() is None
    monkeypatch.setenv("MPV2_STORAGE_ENDPOINT", "https://abc.r2.cloudflarestorage.com/")
    with pytest.raises(StorageError, match="MPV2_STORAGE_BUCKET, MPV2_STORAGE_ACCESS_KEY, MPV2_STORAGE_SECRET_KEY"):
        Storage.from_environment()
    for name in names[1:4]:
        monkeypatch.setenv(f"MPV2_STORAGE_{name}", name.lower())
    storage = Storage.from_environment()
    assert (storage.endpoint, storage.bucket, storage.region) == ("https://abc.r2.cloudflarestorage.com", "bucket", "auto")
    monkeypatch.setenv("MPV2_STORAGE_ENDPOINT", "https://abc.r2.cloudflarestorage.com/bucket")
    with pytest.raises(StorageError, match="without the name"):
        Storage.from_environment()

    monkeypatch.setattr(Storage, "from_environment", lambda: bucket.storage)
    program._test_storage()
    assert "works" in capsys.readouterr().out and bucket.files == {}
    assert [method for method, _ in bucket.requests] == ["PUT", "GET", "GET", "DELETE", "GET"]
