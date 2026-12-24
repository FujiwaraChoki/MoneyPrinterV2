import json
import subprocess
import sys

import pytest

from automation_project import SRC_DIR  # noqa: F401 (adds src/ to sys.path)
from test_web_support import Browser, use_project

import config

from web import settings

SECRETS = {
    "openai_api_key": "sk-openai-secret", "openrouter_api_key": "sk-openrouter-secret", "groq_api_key": "gsk-secret",
    "custom_llm_api_key": "custom-secret", "nanobanana2_api_key": "AIza-secret", "openai_image_api_key": "sk-image-secret",
    "pexels_api_key": "pexels-secret", "openai_tts_api_key": "sk-tts-secret", "assembly_ai_api_key": "assembly-secret",
    "email": {"password": "mail-secret", "username": "me@example.com"},
    "post_bridge": {"api_key": "pb-secret", "enabled": True}, "dashboard_password": "dashboard-secret",
}


@pytest.fixture
def project(tmp_path, monkeypatch):
    for name in settings.ENVIRONMENT_VARIABLES.values():
        monkeypatch.delenv(name, raising=False)
    return use_project(monkeypatch, tmp_path)


def stored(project):
    return json.loads((project / "config.json").read_text(encoding="utf-8"))


def fields():
    return {entry["key"]: entry for group in settings.describe()["groups"] for entry in group["fields"]}


def flatten(values, prefix=""):
    for key, value in values.items():
        if isinstance(value, dict):
            yield from flatten(value, f"{prefix}{key}.")
        else:
            yield f"{prefix}{key}"


def test_every_setting_can_be_changed_in_the_dashboard(project):
    known = set(flatten(config.DEFAULTS)) | set(flatten(settings.EXTRA_DEFAULTS))

    assert known - set(fields()) == set(settings.HIDDEN_KEYS)
    # And there is none that does nothing
    all_keys = {setting.key for group in settings._get_groups() for setting in group.settings}
    assert all_keys == set(fields())


def test_every_secret_is_treated_as_one(project):
    assert {key for key, entry in fields().items() if entry["kind"] == "secret"} == set(config.SECRET_KEYS)
    assert set(settings.ENVIRONMENT_VARIABLES) <= set(config.SECRET_KEYS)


def test_defaults_are_accepted_as_values(project):
    kinds = ("secret", "profile")
    unchanged = {key: entry["value"] for key, entry in fields().items() if entry["kind"] not in kinds}

    settings.save(unchanged)

    assert {key: fields()[key]["value"] for key in unchanged} == unchanged


def test_providers_only_depend_on_settings_that_exist(project):
    known = fields()
    for entry in known.values():
        if entry["when"]:
            controller = known[entry["when"]["key"]]
            options = [option["value"] for option in controller.get("options", [])] or [True, False]
            assert set(entry["when"]["values"]) <= set(options), entry["key"]
    for key, names in {
        "llm_provider": config.LLM_PROVIDERS, "image_provider": config.IMAGE_PROVIDERS,
        "tts_provider": config.TTS_PROVIDERS, "youtube_visibility": config.YOUTUBE_VISIBILITIES,
    }.items():
        assert {option["value"] for option in known[key]["options"]} == set(names)


def test_caption_styles_match_the_renderer(project):
    from video import CAPTION_PRESETS

    assert {option["value"] for option in fields()["caption_style"]["options"]} == {*CAPTION_PRESETS, "none"}


def test_secrets_never_leave_the_server(tmp_path, monkeypatch):
    use_project(monkeypatch, tmp_path, **SECRETS)
    monkeypatch.setenv("GEMINI_API_KEY", "environment-secret")
    browser = Browser()
    log_in = browser.client.post("/api/login", json={"password": "dashboard-secret"}, headers=browser.headers)
    assert log_in.status_code == 200

    answers = [
        browser.get("/api/settings"),
        browser.send("PATCH", "/api/settings", {"values": {"openai_api_key": "sk-new-secret", "threads": 4}}),
        browser.send("PATCH", "/api/settings", {"values": {"openai_api_key": 5}}),
    ]

    assert [answer.status_code for answer in answers] == [200, 200, 400]
    for answer in answers:
        assert "secret" not in answer.text.replace('"kind":"secret"', "")
    assert stored(tmp_path)["openai_api_key"] == "sk-new-secret"
    assert fields()["openai_api_key"]["is_set"] is True


def test_saving_changes_only_what_was_sent(project):
    before = stored(project)

    changed = settings.save({
        "llm_provider": "groq", "groq_api_key": " gsk-1 ", "email.smtp_port": 465, "post_bridge.enabled": True,
        "post_bridge.platforms": ["instagram"], "post_bridge.account_ids": [12, 7], "headless": True,
    })

    assert "groq_api_key" in changed
    assert stored(project) == {
        **before, "llm_provider": "groq", "groq_api_key": "gsk-1", "headless": True, "email": {"smtp_port": 465},
        "post_bridge": {"enabled": True, "platforms": ["instagram"], "account_ids": [12, 7]},
    }
    settings.save({"groq_api_key": ""})
    assert fields()["groq_api_key"]["is_set"] is False


@pytest.mark.parametrize("values, problem", [
    ({"threads": 0}, "Processor threads for rendering: enter a number from 1 to 128."),
    ({"threads": "4"}, "enter a whole number"),
    ({"threads": True}, "enter a whole number"),
    ({"threads": 1.5}, "enter a whole number"),
    ({"headless": "yes"}, "only be on or off"),
    ({"llm_provider": "skynet"}, "pick from the list"),
    ({"font": "../../secret.ttf"}, "pick from the list"),
    ({"firefox_profile": "/etc"}, "no longer exists"),
    ({"ollama_base_url": "file:///etc/passwd"}, "starts with http"),
    ({"ollama_base_url": "javascript:alert(1)"}, "starts with http"),
    ({"openai_model": "a\nb"}, "line break"),
    ({"openai_model": "a" * 2001}, "too long"),
    ({"openai_model": None}, "enter a text"),
    ({"post_bridge.platforms": ["myspace"]}, "pick from the list"),
    ({"post_bridge.account_ids": ["1"]}, "numbers separated by commas"),
    ({"dashboard_password": "short"}, "at least 12 characters"),
    ({"google_maps_scraper": "https://evil.test/x.zip"}, "no setting called"),
    ({"outreach_message_body_file": "/etc/passwd"}, "no setting called"),
    ({"__class__": "x"}, "no setting called"),
])
def test_unusable_values_are_refused_and_nothing_is_saved(project, values, problem):
    before = stored(project)

    with pytest.raises(ValueError, match=problem):
        settings.save({"twitter_language": "German", **values})

    assert stored(project) == before


def test_a_value_that_was_set_by_hand_is_kept(tmp_path, monkeypatch):
    use_project(monkeypatch, tmp_path, whisper_model="distil-large-v3")

    entry = fields()["whisper_model"]
    settings.save({"whisper_model": "distil-large-v3"})

    assert entry["value"] == "distil-large-v3"
    assert entry["options"][-1] == {"value": "distil-large-v3", "label": "distil-large-v3"}


def test_the_page_tells_where_a_key_comes_from(project, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "x")

    entry = fields()["nanobanana2_api_key"]

    assert (entry["is_set"], entry["environment"]) == (False, "GEMINI_API_KEY")
    assert "value" not in entry


def test_a_missing_config_is_explained(project):
    (project / "config.json").unlink()
    browser = Browser()

    shown = browser.get("/api/settings").json()
    saved = browser.send("PATCH", "/api/settings", {"values": {"threads": 3}})

    assert "Copy config.example.json to config.json" in shown["problem"]
    assert saved.status_code == 500 and "Copy config.example.json" in saved.json()["error"]
    assert browser.get("/api/drafts").json() == []


def test_the_setup_check_reports_every_result(project, monkeypatch, tmp_path):
    settings.save({"openai_api_key": "sk-secret"})
    script = tmp_path / "preflight.py"
    script.write_text(
        "print('[OK] Python 3.12')\nprint('[WARN] firefox_profile is empty.')\n"
        "print('       Found this one: /home/me')\nprint('[FAIL] The key sk-secret was refused: \\u00fc')\n"
        "print('')\nprint('Preflight completed with 1 blocking issue(s).')\nraise SystemExit(1)\n"
    )
    monkeypatch.setattr(settings, "PREFLIGHT_SCRIPT", str(script))

    results = Browser().send("POST", "/api/settings/check").json()

    assert results == [
        {"level": "ok", "text": "Python 3.12", "setting": ""},
        {
            "level": "warn", "setting": "firefox_profile",
            "text": "Default Firefox profile (Publishing) is empty. Found this one: /home/me",
        },
        {"level": "fail", "text": "The key [hidden] was refused: ü", "setting": ""},
    ]


@pytest.mark.parametrize("text, expected", [
    ("nanobanana2_api_key is not configured. Set it in config.json, or set the environment variable GEMINI_API_KEY.",
     "Gemini API key (Images) is not configured. Set it below, or set the environment variable GEMINI_API_KEY."),
    ("tts_provider=kitten", "Voice: KittenTTS"),
    ("llm_provider=openai, model gpt-5", "Writing: OpenAI, model gpt-5"),
    ("stt_provider=local_whisper", "Caption timing: Whisper"),
    ("tts_provider=homemade", "Voice: homemade"),
    ("openai_image_api_key is not configured. Set it or openai_api_key in config.json",
     "API key (Images) is not configured. Set it or OpenAI API key (Writing) below"),
    ("firefox_profile does not exist: /home/firefox_profile/x", "Default Firefox profile (Publishing) does not exist: /home/firefox_profile/x"),
    ("No usable font found in 3 threads", "No usable font found in 3 threads"),
])
def test_messages_use_the_names_of_the_page(project, text, expected):
    assert settings.explain(text, "below") == expected


def test_the_real_checks_name_no_key_of_the_file(project):
    """Every message about a missing key, as the providers write it."""
    import image_provider
    import llm_provider

    from classes import Tts

    for provider in ("openai", "openrouter", "groq", "custom"):
        config.save_config({"llm_provider": provider})
        shown = settings.explain(llm_provider.check_llm_provider())
        assert "_" not in shown.split("environment variable")[0] and "config.json" not in shown, shown
    for provider in ("gemini", "openai", "pexels"):
        config.save_config({"image_provider": provider})
        shown = settings.explain(image_provider.check_image_provider())
        assert "_" not in shown.split("environment variable")[0] and "config.json" not in shown, shown
    config.save_config({"tts_provider": "openai"})
    assert "config.json" not in settings.explain(Tts.check_tts_provider("English"))


def test_a_setup_check_that_hangs_or_crashes_is_reported(project, monkeypatch, tmp_path):
    script = tmp_path / "preflight.py"
    script.write_text("import time; time.sleep(20)")
    monkeypatch.setattr(settings, "PREFLIGHT_SCRIPT", str(script))
    monkeypatch.setattr(settings, "PREFLIGHT_TIMEOUT", 0.3)
    assert "took too long" in settings.run_preflight()[0]["text"]

    script.write_text("raise RuntimeError('broken')")
    monkeypatch.setattr(settings, "PREFLIGHT_TIMEOUT", 20)
    assert settings.run_preflight() == [
        {"level": "fail", "text": "The checks could not run. See the terminal.", "setting": ""}
    ]


def test_models_that_cannot_be_listed_are_no_error(project, monkeypatch):
    import llm_provider

    monkeypatch.setattr(llm_provider, "list_models", lambda: ["a", "b"])
    assert Browser().get("/api/models").json() == {"models": ["a", "b"], "error": ""}

    def fail():
        raise llm_provider.LLMError("Ollama is not running")

    monkeypatch.setattr(llm_provider, "list_models", fail)
    assert Browser().get("/api/models").json() == {"models": [], "error": "Ollama is not running"}


def test_starting_the_dashboard_does_not_load_the_video_libraries():
    code = (
        f"import sys; sys.path.insert(0, {SRC_DIR!r}); import web; "
        "print([name for name in ('torch', 'kittentts', 'faster_whisper', 'selenium') if name in sys.modules])"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)

    assert result.stdout.strip() == "[]"
