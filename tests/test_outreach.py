import base64
import csv
import http.server
import io
import json
import os
import shutil
import socketserver
import ssl
import subprocess
import sys
import threading
import time
import zipfile
from email import message_from_bytes, policy

import pytest


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import cache
import config
from classes import Outreach as outreach_module
from classes.Outreach import Outreach, extract_emails, html_to_text, is_contactable_email

# Header of google-maps-scraper v0.9.7 (gmaps/entry.go)
HEADER = (
    "title,category,address,open_hours,website,phone,"
    "plus_code,review_count,review_rating,latitude,longitude"
)

pytestmark = pytest.mark.skipif(
    os.name == "nt", reason="the fake scraper is a POSIX script"
)


@pytest.fixture(scope="session")
def certificate(tmp_path_factory):
    if not shutil.which("openssl"):
        pytest.skip("openssl is needed to create the certificate of the SMTP server")
    directory = tmp_path_factory.mktemp("tls")
    cert, key = str(directory / "cert.pem"), str(directory / "key.pem")
    subprocess.run(
        [
            "openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt",
            "ec_paramgen_curve:prime256v1", "-nodes", "-days", "2",
            "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost",
            "-keyout", key, "-out", cert,
        ],
        check=True,
        capture_output=True,
    )
    return cert, key


class SmtpHandler(socketserver.StreamRequestHandler):
    """A minimal submission server: STARTTLS, AUTH and message capture."""

    def reply(self, line):
        self.wfile.write(line.encode() + b"\r\n")
        self.wfile.flush()

    def handle(self):
        server = self.server
        server.connections += 1
        secure = False
        recipient = ""
        self.reply("220 test ESMTP")
        while line := self.rfile.readline():
            command = line.decode().strip()
            verb = command.upper()
            if verb.startswith("EHLO"):
                extension = "AUTH PLAIN" if secure else "STARTTLS"
                self.reply("250-test")
                self.reply(f"250 {extension}")
            elif verb == "STARTTLS":
                self.reply("220 go ahead")
                context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                context.load_cert_chain(*server.certificate)
                self.connection = context.wrap_socket(self.connection, server_side=True)
                self.rfile = self.connection.makefile("rb")
                self.wfile = self.connection.makefile("wb")
                secure = True
            elif verb.startswith("AUTH PLAIN"):
                _, user, password = base64.b64decode(command.split()[2]).decode().split("\0")
                accepted = secure and (user, password) == ("sender@shop.ch", "secret")
                self.reply("235 ok" if accepted else "535 bad credentials")
            elif verb.startswith("RCPT"):
                recipient = command.split("<")[1].split(">")[0]
                self.reply("550 no such user" if recipient in server.refused else "250 ok")
            elif verb == "DATA":
                self.reply("354 send it")
                data = b""
                while (part := self.rfile.readline()) != b".\r\n":
                    data += part
                server.messages.append((recipient, message_from_bytes(data, policy=policy.default)))
                if recipient in server.drop_after:
                    return
                self.reply("250 queued")
            elif verb == "QUIT":
                server.quits += 1
                self.reply("221 bye")
                return
            else:
                self.reply("250 ok")


class SmtpServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass  # clients that reject the certificate hang up


@pytest.fixture
def smtp(certificate, monkeypatch):
    server = SmtpServer(("localhost", 0), SmtpHandler)
    server.certificate = certificate
    server.connections = server.quits = 0
    server.messages, server.refused, server.drop_after = [], set(), set()
    # Makes ssl.create_default_context() trust the certificate, so that the
    # verification itself stays on.
    monkeypatch.setenv("SSL_CERT_FILE", certificate[0])
    # smtplib looks up the host name of this machine, which can take seconds.
    monkeypatch.setattr("socket.getfqdn", lambda name="": "client.localdomain")
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def web():
    pages = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            status, body = pages.get(self.path, (404, b"not found"))
            if status == "hang":
                time.sleep(3)
                return
            body = body if isinstance(body, bytes) else body.encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.pages = pages
    server.url = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


class Project:
    """A temporary project root with a config, a body file and a fake scraper."""

    def __init__(self, root, smtp_port):
        self.root = root
        self.results = root / ".mp" / "scraper_results.csv"
        self.niche = root / "niche.txt"
        self.config = {
            "email": {
                "smtp_server": "localhost",
                "smtp_port": smtp_port,
                "username": "sender@shop.ch",
                "password": "secret",
            },
            "google_maps_scraper": "http://127.0.0.1:9/scraper.zip",
            "google_maps_scraper_niche": "hotels in zurich",
            "scraper_timeout": 10,
            "outreach_message_subject": "Hello {{COMPANY_NAME}}",
            "outreach_message_body_file": "message.html",
        }
        self.write_config()
        (root / "message.html").write_text(
            "<html><head><style>p {\n color: red }</style></head>\n"
            "<body>\n<p>Grüezi {{COMPANY_NAME}}</p>\n</body></html>",
            encoding="utf-8",
        )

    def write_config(self, **changes):
        self.config.update(changes)
        (self.root / "config.json").write_text(json.dumps(self.config), encoding="utf-8")

    def set_scraper(self, script):
        binary = self.root / "google-maps-scraper"
        binary.write_text("#!/bin/sh\n" + script)
        binary.chmod(0o755)

    def scrape_rows(self, *rows, after="exit 0"):
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(HEADER.split(","))
        for title, website in rows:
            writer.writerow(
                [title, "Hotel", "Street 1, 8000 Zurich", "", website, "", "", 3, "4.50", 1, 2]
            )
        (self.root / "rows.csv").write_text(buffer.getvalue(), encoding="utf-8")
        # Arguments are: -input <niche file> -results <output file>
        self.set_scraper(
            f'touch "{self.root}/ran"\ncp "$2" "{self.root}/niche-seen"\n'
            f'cat "{self.root}/rows.csv" > "$4"\n{after}\n'
        )

    @property
    def ran(self):
        return (self.root / "ran").exists()


@pytest.fixture
def project(tmp_path, smtp, monkeypatch):
    for module in (config, cache, outreach_module):
        monkeypatch.setattr(module, "ROOT_DIR", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    return Project(tmp_path, smtp.server_address[1])


@pytest.fixture
def answer(monkeypatch):
    prompts = []

    def set_answer(text):
        def reply(prompt=""):
            prompts.append(prompt)
            if text is None:
                raise EOFError
            return text

        monkeypatch.setattr("builtins.input", reply)
        return prompts

    set_answer("yes")
    return set_answer


def recipients(smtp):
    return [recipient for recipient, _ in smtp.messages]


# Recipients (#279, #228, #165)


def test_newly_found_address_receives_the_email(project, smtp, web, answer):
    """#279: the recipient was the last CSV column instead of the found address."""
    web.pages["/"] = (200, '<a href="mailto:info@hotel-adler.ch">Mail</a>')
    project.scrape_rows(("Adler, Müller & <Söhne>", web.url + "/"))

    Outreach().start()

    assert recipients(smtp) == ["info@hotel-adler.ch"]
    message = smtp.messages[0][1]
    # #228: a quoted title containing a comma must stay in one piece
    assert message["Subject"] == "Hello Adler, Müller & <Söhne>"
    assert message["To"] == "info@hotel-adler.ch"
    body = message.get_body(("html",)).get_content()
    assert "Grüezi Adler, Müller &amp; &lt;Söhne&gt;" in body
    assert "<br>" not in body
    text = message.get_body(("plain",)).get_content()
    assert text.strip() == "Grüezi Adler, Müller & <Söhne>"

    with open(project.results, newline="", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    assert rows[0]["title"] == "Adler, Müller & <Söhne>"
    assert rows[0]["email"] == "info@hotel-adler.ch"


def test_junk_and_duplicate_addresses_are_skipped(project, smtp, web, answer, capsys):
    web.pages["/junk"] = (200, "noreply@hotel.ch webmaster@hotel.ch logo@2x.png user@example.com")
    web.pages["/mixed"] = (200, 'src="logo@2x.png" no-reply@hotel.ch <b>Kontakt@Hotel.ch</b>')
    web.pages["/same"] = (200, "kontakt@hotel.ch")
    web.pages["/last"] = (200, "hallo@pension.ch")
    project.scrape_rows(
        ("Junk", web.url + "/junk"),
        ("Mixed", web.url + "/mixed"),
        ("Same", web.url + "/same"),
        ("Gone", web.url + "/missing"),
        ("No website", ""),
        ("Last", web.url + "/last"),
    )

    Outreach().start()

    assert recipients(smtp) == ["kontakt@hotel.ch", "hallo@pension.ch"]
    assert "Sent 2 of 2 emails" in capsys.readouterr().out


@pytest.mark.parametrize(
    "email",
    [
        "noreply@hotel.ch", "no-reply@hotel.ch", "no_reply+1@hotel.ch", "donotreply@hotel.ch",
        "webmaster@hotel.ch", "MAILER-DAEMON@hotel.ch", "user@example.com", "info@www.example.org",
        "abc123@o12.ingest.sentry.io", "logo@2x.png", "hero@3x.webp", "swiper@8.4.min.js",
        "your@email.com", "info@hotel.local", "info@localhost", "info@@hotel.ch", "a..b@hotel.ch",
        "info", "",
    ],
)
def test_junk_addresses_are_rejected(email):
    assert not is_contactable_email(email)


@pytest.mark.parametrize(
    "email",
    ["info@hotel.ch", "Anna.Meier@hotel-adler.co.uk", "book+web@hotel.photography", "admin@hotel.ch"],
)
def test_real_addresses_are_accepted(email):
    assert is_contactable_email(email)


def test_obfuscated_addresses_are_decoded():
    page = (
        '<a href="mailto:%20info@a.ch">x</a> &#105;nfo&#64;b.ch '
        '{"mail":"\\u003cinfo@c.ch\\u003e"} info%40d.ch. INFO@A.CH'
    )
    assert extract_emails(page) == ["info@a.ch", "info@b.ch", "info@c.ch", "info@d.ch"]


def test_searching_a_large_page_is_fast():
    started = time.monotonic()
    assert extract_emails("a1." * 500_000 + " info@hotel.ch " + "a@" * 200_000) == ["info@hotel.ch"]
    assert time.monotonic() - started < 5


def test_emails_column_of_newer_scrapers_is_used(project, web):
    project.write_config()
    item = {"title": "Adler", "website": web.url + "/", "emails": "noreply@a.ch, info@a.ch"}
    assert Outreach().find_email(item) == "info@a.ch"


def test_unresponsive_website_does_not_block_the_others(project, smtp, web, answer, monkeypatch):
    monkeypatch.setattr(outreach_module, "REQUEST_TIMEOUT", (0.3, 0.3))
    web.pages["/slow"] = ("hang", b"")
    web.pages["/ok"] = (200, "info@hotel.ch")
    project.scrape_rows(("Slow", web.url + "/slow"), ("Fine", web.url + "/ok"))

    started = time.monotonic()
    Outreach().start()

    assert recipients(smtp) == ["info@hotel.ch"]
    assert time.monotonic() - started < 2.5


def test_control_characters_in_the_name_cannot_break_the_subject(project, smtp, web, answer):
    web.pages["/"] = (200, "info@hotel.ch")
    project.scrape_rows(("Adler\nBcc: x@y.ch\x1b[2J", web.url + "/"))

    Outreach().start()

    assert smtp.messages[0][1]["Subject"] == "Hello Adler Bcc: x@y.ch [2J"
    assert smtp.messages[0][1]["Bcc"] is None


# Scraper runs (#256, #228)


@pytest.mark.parametrize("script", ["exit 1", "sleep 30"])
def test_stale_results_are_not_used_after_a_failed_run(
    project, smtp, web, answer, capsys, script
):
    web.pages["/"] = (200, "info@old.ch")
    project.scrape_rows(("Old", web.url + "/"))
    project.results.parent.mkdir()
    shutil.copy(project.root / "rows.csv", project.results)
    project.set_scraper(script)
    project.write_config(scraper_timeout=0.3)

    Outreach().start()

    assert smtp.connections == 0
    assert not project.results.exists()
    assert not project.niche.exists()
    assert "output not found" in capsys.readouterr().out


def test_results_written_before_the_timeout_are_used(project, smtp, web, answer):
    web.pages["/"] = (200, "info@hotel.ch")
    # Like v0.9.7, which never exits by itself and stops cleanly on SIGTERM.
    project.scrape_rows(
        ("Adler", web.url + "/"),
        after=f"trap 'touch \"{project.root}/stopped\"; exit 1' TERM\nwhile :; do sleep 0.05; done",
    )
    project.write_config(scraper_timeout=0.5)

    Outreach().start()

    assert recipients(smtp) == ["info@hotel.ch"]
    assert (project.root / "stopped").exists()


def test_scraper_that_ignores_the_stop_request_is_killed(project, monkeypatch):
    monkeypatch.setattr(outreach_module, "SCRAPER_STOP_TIMEOUT", 0.3)
    project.set_scraper("trap '' TERM\nwhile :; do sleep 0.05; done")
    started = time.monotonic()
    Outreach().run_scraper([], timeout=0.2)
    assert time.monotonic() - started < 5


def test_niche_is_passed_on_and_cleaned_up(project, smtp, web, answer):
    project.scrape_rows()
    Outreach().start()
    assert (project.root / "niche-seen").read_text() == "hotels in zurich\n"
    assert not project.niche.exists()


def test_niche_file_is_removed_when_the_scraper_cannot_start(project, answer, capsys):
    project.set_scraper("")
    (project.root / "google-maps-scraper").chmod(0o644)
    Outreach().start()
    assert not project.niche.exists()
    assert "Outreach stopped" in capsys.readouterr().out


@pytest.mark.parametrize("content", ["", HEADER + "\n"])
def test_run_without_results_sends_nothing(project, smtp, answer, capsys, content):
    (project.root / "rows.csv").write_text(content)
    project.set_scraper(f'cat "{project.root}/rows.csv" > "$4"')
    Outreach().start()
    assert "No businesses found" in capsys.readouterr().out
    assert smtp.connections == 0


def test_unknown_columns_are_reported(project, answer, capsys):
    project.set_scraper('echo "name,url\nAdler,http://x" > "$4"')
    Outreach().start()
    assert "no column named title or website" in capsys.readouterr().out


# Go and the scraper build (#228)


@pytest.mark.parametrize("exit_code, expected", [(0, True), (1, False)])
def test_go_check_uses_the_exit_code(project, monkeypatch, exit_code, expected):
    bin_dir = project.root / "bin"
    bin_dir.mkdir()
    (bin_dir / "go").write_text(f"#!/bin/sh\nexit {exit_code}\n")
    (bin_dir / "go").chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    assert Outreach().is_go_installed() is expected


def test_missing_go_stops_the_run(project, smtp, answer, monkeypatch, capsys):
    monkeypatch.setenv("PATH", str(project.root))
    Outreach().start()
    assert "Go is not installed" in capsys.readouterr().out


def test_scraper_is_downloaded_and_built(project, web, monkeypatch):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as file:
        file.writestr("google-maps-scraper-0.9.7/go.mod", "module x")
        file.writestr("../outside.txt", "x")
    web.pages["/scraper.zip"] = (200, archive.getvalue())
    bin_dir = project.root / "bin"
    bin_dir.mkdir()
    (bin_dir / "go").write_text('#!/bin/sh\n[ "$1" = build ] && echo built > google-maps-scraper\nexit 0\n')
    (bin_dir / "go").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")

    outreach = Outreach()
    outreach.unzip_file(web.url + "/scraper.zip")
    outreach.build_scraper()

    assert (project.root / "google-maps-scraper").read_text() == "built\n"
    assert not (project.root.parent / "outside.txt").exists()


def test_failed_download_is_reported(project, answer, web, capsys, monkeypatch):
    monkeypatch.setattr(Outreach, "is_go_installed", lambda self: True)
    project.write_config(google_maps_scraper=web.url + "/missing.zip")
    Outreach().start()
    assert "Outreach stopped: 404" in capsys.readouterr().out


# Checks before anything is scraped


@pytest.mark.parametrize(
    "changes, expected",
    [
        ({"google_maps_scraper_niche": " "}, "google_maps_scraper_niche"),
        ({"scraper_timeout": 0}, '"scraper_timeout"'),
        ({"scraper_timeout": "soon"}, '"scraper_timeout"'),
        ({"outreach_message_subject": ""}, "outreach_message_subject"),
        ({"outreach_message_body_file": "nope.html"}, "Email body not found"),
        ({"outreach_message_body_file": ""}, "outreach_message_body_file"),
        ({"email": {"username": ""}}, '"username"'),
        ({"email": {"password": ""}}, '"password"'),
        ({"email": {"smtp_server": ""}}, '"smtp_server"'),
        ({"email": {"smtp_port": "abc"}}, '"smtp_port"'),
        ({"email": {"username": "sender"}}, "full email address"),
    ],
)
def test_incomplete_configuration_stops_before_scraping(
    project, smtp, answer, capsys, changes, expected
):
    project.scrape_rows()
    if "email" in changes:
        changes = {"email": {**project.config["email"], **changes["email"]}}
    project.write_config(**changes)

    Outreach().start()

    assert expected in capsys.readouterr().out
    assert not project.ran
    assert smtp.connections == 0


# Confirmation (PR 280)


@pytest.mark.parametrize("reply", ["", "no", "maybe", None])
def test_nothing_is_sent_without_an_explicit_yes(project, smtp, web, answer, capsys, reply):
    web.pages["/"] = (200, "info@hotel.ch")
    project.scrape_rows(("Adler", web.url + "/"))
    prompts = answer(reply)

    Outreach().start()

    assert len(prompts) == 1
    assert "info@hotel.ch (Adler)" in capsys.readouterr().out
    assert smtp.connections == 0


# SMTP (#228)


def test_one_connection_is_used_and_closed(project, smtp, web, answer):
    """The first version opened a new connection per email and only closed the last one."""
    web.pages["/a"] = (200, "info@a-hotel.ch")
    web.pages["/b"] = (200, "info@b-hotel.ch")
    web.pages["/c"] = (200, "info@c-hotel.ch")
    smtp.refused.add("info@b-hotel.ch")
    project.scrape_rows(("A", web.url + "/a"), ("B", web.url + "/b"), ("C", web.url + "/c"))

    Outreach().start()

    assert recipients(smtp) == ["info@a-hotel.ch", "info@c-hotel.ch"]
    assert (smtp.connections, smtp.quits) == (1, 1)


def test_message_is_not_repeated_after_a_lost_connection(project, smtp, web, answer, capsys):
    web.pages["/a"] = (200, "info@a-hotel.ch")
    web.pages["/b"] = (200, "info@b-hotel.ch")
    smtp.drop_after.add("info@a-hotel.ch")
    project.scrape_rows(("A", web.url + "/a"), ("B", web.url + "/b"))

    Outreach().start()

    assert recipients(smtp) == ["info@a-hotel.ch", "info@b-hotel.ch"]
    assert smtp.connections == 2
    assert "Sent 1 of 2 emails" in capsys.readouterr().out


def test_rejected_login_is_explained(project, smtp, web, answer, capsys):
    web.pages["/"] = (200, "info@hotel.ch")
    project.scrape_rows(("Adler", web.url + "/"))
    project.write_config(email={**project.config["email"], "password": "wrong"})

    Outreach().start()

    assert "app password" in capsys.readouterr().out
    assert smtp.messages == []


def test_untrusted_certificate_is_refused(project, smtp, web, answer, monkeypatch, capsys):
    web.pages["/"] = (200, "info@hotel.ch")
    project.scrape_rows(("Adler", web.url + "/"))
    monkeypatch.setenv("SSL_CERT_FILE", "/dev/null")

    Outreach().start()

    assert "certificate" in capsys.readouterr().out.lower()
    assert smtp.messages == []


def test_html_to_text_drops_markup():
    assert html_to_text("<head><title>x</title></head><p>A &amp; B<br>C</p><p>D</p>") == "A & B\nC\nD"
