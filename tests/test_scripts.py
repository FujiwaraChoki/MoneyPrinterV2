import http.server
import json
import os
import shutil
import subprocess
import sys
import threading

import pytest


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT_DIR, "scripts"))

import preflight_local

pytestmark = pytest.mark.skipif(os.name == "nt", reason="the scripts need bash")

COPIED_FILES = [
    "requirements.txt",
    "scripts/setup_local.sh",
    "scripts/preflight_local.py",
    "src/api_client.py",
    "src/config.py",
    "src/image_provider.py",
    "src/chatgpt.py",
    "src/llm_provider.py",
    "src/locks.py",
    "src/status.py",
    "src/classes/Tts.py",
]

# Runs the interpreter of the tests, but never installs packages.
FAKE_PYTHON = """#!/bin/sh
case "$1 $2" in
  "-m venv") mkdir -p "$3/bin" && cp "$0" "$3/bin/python"; exit ;;
  "-m pip"|"-m ensurepip") echo "$@" >> "{log}"; exit ;;
esac
exec "{python}" "$@"
"""
# Answers the version checks like an unsupported Python.
OTHER_PYTHON = """#!/bin/sh
case "$1" in
  -c) exit 1 ;;
  --version) echo "Python 3.13.1" ;;
  *) touch "{log}" ;;
esac
"""


def make_executable(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    path.chmod(0o755)


@pytest.fixture
def ollama():
    """A local server that answers like Ollama, and to all other paths as well."""
    models = ["llama3.2:3b", "qwen3:14b"]
    responses = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            server.requests.append(self.path)
            default = (200, {"models": [{"name": name} for name in models]})
            status, content = responses.get(self.path.split("?")[0], default)
            body = json.dumps(content).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.models, server.responses, server.requests = models, responses, []
    server.url = f"http://127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


class Checkout:
    """A copy of the files that the scripts use, with its own HOME and PATH."""

    def __init__(self, directory, ollama_url):
        self.root = directory / "repo"
        self.home = directory / "home"
        self.bin = directory / "bin"
        self.pip_log = directory / "pip.log"
        self.home.mkdir()
        for name in COPIED_FILES:
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(os.path.join(ROOT_DIR, name), self.root / name)
        with open(os.path.join(ROOT_DIR, "config.example.json"), encoding="utf-8") as file:
            self.example = json.load(file)
        self.example["ollama_base_url"] = ollama_url
        self.example["nanobanana2_api_base_url"] = ollama_url
        (self.root / "config.example.json").write_text(json.dumps(self.example))

    def add_python(self, name, content=FAKE_PYTHON):
        make_executable(
            self.bin / name, content.format(log=self.pip_log, python=sys.executable)
        )

    def write_config(self, **changes):
        (self.root / "config.json").write_text(json.dumps({**self.example, **changes}))

    def read_config(self):
        return json.loads((self.root / "config.json").read_text())

    def add_profile(self, firefox_dir, name="abc.default-release"):
        profile = self.home / firefox_dir / name
        profile.mkdir(parents=True)
        return str(profile)

    def run(self, *command, **env):
        return subprocess.run(
            command,
            cwd=self.home,
            env={"HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin:/bin", **env},
            capture_output=True,
            text=True,
            timeout=60,
        )

    def setup(self):
        return self.run("bash", str(self.root / "scripts/setup_local.sh"))

    def preflight(self, **env):
        return self.run(sys.executable, str(self.root / "scripts/preflight_local.py"), **env)


@pytest.fixture
def checkout(tmp_path, ollama):
    return Checkout(tmp_path, ollama.url)


# setup_local.sh


def test_setup_refuses_an_unsupported_python(checkout):
    """#145, #171: pip failed with an unrelated error after a long download."""
    for name in ("python3.12", "python3", "python"):
        checkout.add_python(name, OTHER_PYTHON)

    result = checkout.setup()

    assert result.returncode == 1
    assert "Python 3.12 was not found (python3 is Python 3.13.1)" in result.stderr
    assert not (checkout.root / "venv").exists()
    assert not checkout.pip_log.exists()


def test_setup_refuses_a_venv_with_another_python(checkout):
    checkout.add_python("python3.12")
    make_executable(
        checkout.root / "venv/bin/python", OTHER_PYTHON.format(log=checkout.pip_log)
    )

    result = checkout.setup()

    assert result.returncode == 1
    assert "venv/ does not use Python 3.12 (Python 3.13.1)" in result.stderr
    assert not checkout.pip_log.exists()


def test_setup_prefers_python_312_and_fills_in_empty_values(checkout):
    checkout.add_python("python3", OTHER_PYTHON)
    checkout.add_python("python3.12")
    profile = checkout.add_profile(".mozilla/firefox")

    result = checkout.setup()

    assert result.returncode == 0, result.stderr
    assert "install -r requirements.txt" in checkout.pip_log.read_text()
    expected = {**checkout.example, "firefox_profile": profile, "ollama_model": "qwen3:14b"}
    # Nothing else is added: automatic1111, cloudflare etc. were read by nobody
    assert checkout.read_config() == expected
    assert "Done." in result.stdout


def test_setup_keeps_the_configured_values(checkout):
    checkout.add_python("python3.12")
    checkout.add_profile(".mozilla/firefox")
    checkout.write_config(ollama_model="llama3.2:3b", firefox_profile="/my/profile")
    before = (checkout.root / "config.json").read_bytes()

    result = checkout.setup()

    assert result.returncode == 0, result.stderr
    assert (checkout.root / "config.json").read_bytes() == before


def test_setup_does_not_choose_a_model_for_another_provider(checkout):
    checkout.add_python("python3.12")
    checkout.write_config(llm_provider="groq")
    result = checkout.setup()
    assert result.returncode == 0, result.stderr
    assert checkout.read_config()["ollama_model"] == ""


def test_setup_reports_a_broken_config(checkout):
    checkout.add_python("python3.12")
    (checkout.root / "config.json").write_text("{")
    result = checkout.setup()
    assert result.returncode == 1
    assert "is not valid JSON" in result.stderr


# Firefox profile detection


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("APPDATA", raising=False)
    return tmp_path


@pytest.mark.parametrize(
    "firefox_dir, profile",
    [
        (".mozilla/firefox", "abc.default-release"),
        (".config/mozilla/firefox", "abc.default-release"),
        ("snap/firefox/common/.mozilla/firefox", "abc.default"),
        (".var/app/org.mozilla.firefox/.mozilla/firefox", "abc.default-release"),
        (".var/app/org.mozilla.firefox/config/mozilla/firefox", "abc.default-release"),
        ("Library/Application Support/Firefox", "Profiles/abc.default-release"),
    ],
)
def test_firefox_profile_is_found_on_every_system(home, firefox_dir, profile):
    path = home / firefox_dir / profile
    path.mkdir(parents=True)
    assert preflight_local.find_firefox_profile() == str(path)


def test_firefox_profile_from_profiles_ini_is_preferred(home):
    firefox_dir = home / ".mozilla/firefox"
    for name in ("aaa.default-release", "bbb.work", "ccc.old"):
        (firefox_dir / name).mkdir(parents=True)
    ini = "[Profile0]\nPath=ccc.old\nDefault=1\n"
    (firefox_dir / "profiles.ini").write_text(ini)
    assert preflight_local.find_firefox_profile() == str(firefox_dir / "ccc.old")

    (firefox_dir / "profiles.ini").write_text(ini + "[Install4F96D1932A9F858E]\nDefault=bbb.work\n")
    assert preflight_local.find_firefox_profile() == str(firefox_dir / "bbb.work")

    (firefox_dir / "profiles.ini").write_text("not an ini file")
    assert preflight_local.find_firefox_profile() == str(firefox_dir / "aaa.default-release")


def test_no_firefox_profile(home):
    assert preflight_local.find_firefox_profile() == ""


# preflight_local.py


def test_preflight_passes(checkout):
    profile = checkout.add_profile(".mozilla/firefox")
    checkout.write_config(ollama_model="qwen3:14b", firefox_profile=profile, nanobanana2_api_key="k")
    result = checkout.preflight()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "[WARN]" not in result.stdout
    assert "Preflight passed" in result.stdout


@pytest.mark.parametrize(
    "changes, expected",
    [
        ({"ollama_model": ""}, "ollama_model is not configured, and only the menu asks for a model"),
        ({"ollama_model": "missing:1b"}, "ollama_model 'missing:1b' is not installed"),
        ({"ollama_base_url": "http://127.0.0.1:9"}, "Ollama is not running at http://127.0.0.1:9"),
        ({"nanobanana2_api_key": ""}, "nanobanana2_api_key is not configured"),
        ({"stt_provider": "third_party_assemblyai"}, "assembly_ai_api_key is empty"),
        ({"stt_provider": "whisper"}, "Unknown stt_provider 'whisper'"),
    ],
)
def test_preflight_reports_blocking_issues(checkout, changes, expected):
    checkout.write_config(**{"nanobanana2_api_key": "k", **changes})
    result = checkout.preflight()
    assert result.returncode == 1
    assert "[FAIL]" in result.stdout and expected in result.stdout


def test_preflight_accepts_the_only_model(checkout, ollama):
    checkout.write_config(ollama_model="", nanobanana2_api_key="k")
    ollama.responses["/api/tags"] = (200, {"models": [{"name": "only:1b"}]})
    result = checkout.preflight()
    assert result.returncode == 0, result.stdout
    assert "the only model is used: only:1b" in result.stdout


def test_preflight_suggests_the_detected_profile(checkout):
    profile = checkout.add_profile(".config/mozilla/firefox")
    checkout.write_config(nanobanana2_api_key="k")
    result = checkout.preflight()
    assert f"Found this one: {profile}" in result.stdout


def test_preflight_uses_the_api_key_from_the_environment(checkout):
    checkout.write_config(ollama_model="qwen3:14b")
    assert checkout.preflight(GEMINI_API_KEY="k").returncode == 0


@pytest.fixture
def cloud(checkout, ollama):
    """Settings that do not need Ollama, Gemini or KittenTTS."""
    ollama.responses["/v1/models"] = (200, {"data": [{"id": "llama"}]})
    ollama.responses["/v1/models/sd-turbo"] = (200, {"id": "sd-turbo"})
    return {
        "firefox_profile": str(checkout.home),
        "ollama_base_url": "http://127.0.0.1:9",
        "llm_provider": "custom",
        "custom_llm_base_url": f"{ollama.url}/v1",
        "custom_llm_model": "llama",
        "image_provider": "openai",
        "openai_image_base_url": f"{ollama.url}/v1",
        "openai_image_model": "sd-turbo",
        "tts_provider": "edge",
    }


def test_preflight_only_checks_the_configured_providers(checkout, ollama, cloud):
    checkout.write_config(**cloud)
    result = checkout.preflight()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "[WARN]" not in result.stdout
    for line in ("llm_provider=custom, model llama", "image_provider=openai", "tts_provider=edge"):
        assert f"[OK] {line}" in result.stdout
    assert ollama.requests == ["/v1/models", "/v1/models/sd-turbo"]


@pytest.mark.parametrize(
    "changes, expected",
    [
        ({"llm_provider": "groq"}, "groq_api_key is not configured"),
        ({"llm_provider": "claude"}, "Unknown llm_provider 'claude'"),
        ({"custom_llm_base_url": "http://127.0.0.1:9/v1"}, "nothing is running at"),
        ({"image_provider": "pexels"}, "pexels_api_key is not configured"),
        ({"image_provider": "gemini"}, "nanobanana2_api_key is not configured"),
        ({"tts_provider": "openai"}, "openai_tts_model is not configured"),
        ({"tts_provider": "espeak"}, "Unknown tts_provider 'espeak'"),
    ],
)
def test_preflight_reports_problems_of_other_providers(checkout, cloud, changes, expected):
    checkout.write_config(**{**cloud, **changes})
    result = checkout.preflight()
    assert result.returncode == 1, result.stdout + result.stderr
    assert "1 blocking issue" in result.stdout
    assert expected in result.stdout


def test_preflight_tries_the_gemini_key(checkout, ollama, cloud):
    error = {"message": "API key not valid", "details": [{"reason": "API_KEY_INVALID"}]}
    path = f"/models/{checkout.example['nanobanana2_model']}"
    ollama.responses[path] = (400, {"error": error})
    checkout.write_config(**{**cloud, "image_provider": "gemini", "nanobanana2_api_key": "my-key"})
    result = checkout.preflight()
    assert result.returncode == 1
    assert "HTTP 400 API key not valid" in result.stdout
    assert "my-key" not in result.stdout + result.stderr

    # An outage does not mean that the settings are wrong
    ollama.responses[path] = (503, {})
    result = checkout.preflight()
    assert result.returncode == 0
    assert "[WARN] image_provider=gemini could not be checked" in result.stdout


def test_preflight_checks_the_languages_of_the_accounts(checkout, cloud):
    accounts = [{"language": "English"}, {"language": "German"}, {"language": "Klingon"}]
    (checkout.root / ".mp").mkdir()
    cache = checkout.root / ".mp" / "youtube.json"
    cache.write_text(json.dumps({"accounts": accounts}))
    checkout.write_config(**cloud)
    result = checkout.preflight()
    assert result.returncode == 1
    assert "No Edge voice is known for the language 'Klingon'" in result.stdout

    cache.write_text(json.dumps({"accounts": accounts[:2]}))
    checkout.write_config(**{**cloud, "tts_provider": "kitten"})
    result = checkout.preflight()
    assert result.returncode == 0
    assert "[WARN] KittenTTS only speaks English, but there is an account in German" in result.stdout


@pytest.mark.parametrize("content", [None, "{"])
def test_preflight_reports_an_unusable_config(checkout, content):
    if content:
        (checkout.root / "config.json").write_text(content)
    result = checkout.preflight()
    assert result.returncode == 1
    assert "config.example.json" in result.stdout
    assert "Traceback" not in result.stderr


def test_preflight_checks_the_python_version_first(monkeypatch, capsys):
    """#145, #171: works without any package, so also on a fresh system Python."""
    monkeypatch.setattr(sys, "version_info", (3, 13, 1, "final", 0))
    assert preflight_local.main() == 1
    output = capsys.readouterr().out
    assert "This is Python 3.13.1, but MPV2 needs Python 3.12" in output
    assert "[OK]" not in output


def test_preflight_detects_outdated_packages(monkeypatch, capsys):
    """#117, #137: an old environment only failed later, with an ImportError."""
    get_version = preflight_local.metadata.version
    monkeypatch.setattr(
        preflight_local.metadata,
        "version",
        lambda name: "3.141.0" if name == "selenium" else get_version(name),
    )
    assert preflight_local.main() == 1
    output = capsys.readouterr().out
    assert "wrong version: selenium 3.141.0 (needs <5,>=4.25)." in output


def test_preflight_lists_missing_packages(monkeypatch, capsys):
    monkeypatch.setattr(preflight_local, "REQUIRED_MODULES", ["json", "not_installed_pkg"])
    assert preflight_local.main() == 1
    output = capsys.readouterr().out
    assert "Missing Python packages: not_installed_pkg" in output
    assert "requirements.txt" in output


def test_every_requirement_is_checked():
    with open(os.path.join(ROOT_DIR, "requirements.txt"), encoding="utf-8") as file:
        names = [
            line.split(">")[0].split("=")[0].split("@")[0].strip().lower().replace("-", "_")
            for line in file
            if line.strip() and not line.startswith("#")
        ]
    # av is a dependency of faster-whisper that is only pinned
    modules = {"pillow": "pil", "pyjwt[crypto]": "jwt"}
    expected = {modules.get(name, name) for name in names} - {"av"}
    assert "requests" in expected
    assert {name.lower() for name in preflight_local.REQUIRED_MODULES} == expected
