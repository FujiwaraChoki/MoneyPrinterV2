"""Grouping, layout and fonts of the captions, with the real Pillow and libass."""

import os
import re
import sys

import pytest

from PIL import ImageFont

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from video import CAPTION_PRESETS, CaptionStyle, Word
from video import captions, fonts
from video.overlay import CaptionOverlay

FONT = os.path.join(ROOT_DIR, "fonts", "bold_font.ttf")
SIZE = (1080, 1920)
STYLE = CaptionStyle(font=FONT)

ENGLISH = (
    " Did you know that octopuses have three hearts? Two of them pump blood to the gills, "
    "while the third keeps it moving through the body. When an octopus swims, "
    "its main heart stops beating!"
)


@pytest.fixture(autouse=True)
def configured_font(monkeypatch):
    """The tests do not depend on the config.json of the user."""
    monkeypatch.setattr(fonts, "get_font", lambda: "bold_font.ttf")


def _speak(text: str | list[str], word_duration: float = 0.3) -> list[Word]:
    """Words like those of Whisper, one after another."""
    parts = re.findall(r"\s\S+", text) if isinstance(text, str) else text
    return [
        Word(index * word_duration, (index + 1) * word_duration, part)
        for index, part in enumerate(parts)
    ]


def _phrases(words, style=STYLE, duration=60.0):
    return captions.get_phrases(words, style, SIZE, duration)


def _texts(phrases):
    return [[word.text for word in phrase.words] for phrase in phrases]


def _has_font(name: str) -> bool:
    try:
        ImageFont.truetype(name, 20)
    except OSError:
        return False
    return True


# --- Cleaning up the words ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        # Whisper: a word without a space belongs to the one before
        ([" don", "'t", " stop"], ["don't", "stop"]),
        ([" 5", "%", " off"], ["5%", "off"]),
        # Text-to-speech: no spaces at all
        (["Hello", "big", "world"], ["Hello", "big", "world"]),
        (["Hello", ",", "world", "!"], ["Hello,", "world!"]),
        (["¿", "Qué", "tal", "?"], ["¿Qué", "tal?"]),
        # Entries of a subtitle file
        (["two words", "and three more"], ["two", "words", "and", "three", "more"]),
        # A dash stays with a space, a price keeps its sign
        ([" yes", " -", " $5"], ["yes -", "$5"]),
        ([" a", "", "  ", " b"], ["a", "b"]),
        ([" it’s", " “big”"], ["it's", '"big"']),
        (["Wow", "\U0001f525", "nice❤️"], ["Wow", "nice"]),
        # libass would read these as commands
        ([r"{\pos(1,1)}", "C:\\N"], ["(/pos(1,1))", "C:/N"]),
        ([" 東", "京", "は", "。", "1400", "万"], ["東", "京", "は。", "1400", "万"]),
        (["cafe\u0301"], ["caf\u00e9"]),
    ],
)
def test_get_tokens(words, expected):
    assert [token.text for token in captions.get_tokens(_speak(words), 60)] == expected


def test_get_tokens_splits_long_text_without_spaces():
    text = "你知道吗，章鱼有三颗心脏而且血液是蓝色的。"
    tokens = captions.get_tokens([Word(1.0, 5.0, text)], 60)

    assert "".join(token.text for token in tokens) == text
    assert all(len(token.text) <= 7 for token in tokens)
    assert not any(token.text[0] in "，。" for token in tokens)
    assert tokens[0].start == 1.0 and tokens[-1].end == pytest.approx(5.0)
    assert [token.start for token in tokens] == sorted(token.start for token in tokens)


def test_get_tokens_repairs_timestamps():
    words = [Word(1.0, 1.0, " c"), Word(-0.5, 0.2, " a"), Word(1.0, 0.9, " d"), Word(9, 12, " e"),
             Word(10, 11, " f")]
    tokens = captions.get_tokens(words, 10.0)

    assert [token.text for token in tokens] == ["a", "c", "d", "e"]
    assert tokens[0].start == 0
    assert tokens[-1].end == 10.0
    for before, after in zip(tokens, tokens[1:], strict=False):
        assert after.start - before.start >= captions.MIN_WORD_DURATION - 1e-9
        assert before.end > before.start


# --- Phrases and lines -------------------------------------------------------------------


@pytest.mark.parametrize("preset", CAPTION_PRESETS)
def test_phrases_are_short_and_complete(preset):
    style = CAPTION_PRESETS[preset]
    words = _speak(ENGLISH)
    phrases = _phrases(words, style)

    shown = " ".join(word.text for phrase in phrases for word in phrase.words)
    simplify = re.compile(r"[.,]")
    expected = ENGLISH.upper() if style.uppercase else ENGLISH
    assert simplify.sub("", shown) == simplify.sub("", expected.strip())
    assert all(len(phrase.words) <= style.max_words for phrase in phrases)
    # Never two at once, and no phrase contains the end of a sentence in the middle
    for before, after in zip(phrases, phrases[1:], strict=False):
        assert before.start < before.end <= after.start
    for phrase in phrases:
        assert not any(word.text.endswith(("?", "!")) for word in phrase.words[:-1])


def test_a_pause_starts_a_new_phrase_and_hides_the_old_one():
    phrases = _phrases([Word(0, 0.3, " one"), Word(0.3, 0.6, " two"), Word(3, 3.3, " three")])

    assert _texts(phrases) == [["ONE", "TWO"], ["THREE"]]
    assert phrases[0].end == pytest.approx(0.6 + captions.PHRASE_HOLD)
    # Without a pause, the next one follows immediately
    phrases = _phrases([Word(0, 0.3, " one."), Word(0.5, 0.9, " two")])
    assert phrases[0].end == phrases[1].start == 0.5


@pytest.mark.parametrize("preset", CAPTION_PRESETS)
@pytest.mark.parametrize(
    "text",
    [
        ENGLISH,
        " Extraordinarily incomprehensible counterrevolutionaries misunderstand everything",
        " Die Donaudampfschifffahrtsgesellschaftskapitänsmützenfabrik fährt",
        " W" + "W" * 80 + " a",
    ],
)
def test_captions_stay_inside_the_safe_area(preset, text):
    style = CAPTION_PRESETS[preset]
    for phrase in _phrases(_speak(text), style):
        assert len({word.baseline for word in phrase.words}) <= style.max_lines
        for word in phrase.words:
            peak = max(scale for _, scale, _ in word.keys)
            half = word.width * peak / 2 + style.outline
            # The buttons of the player are at the right edge, the title is at the bottom
            assert word.x - half >= 60
            assert word.x + half <= 1080 - 100
            assert word.baseline + phrase.top * peak - style.outline >= 0.1 * 1920
            assert word.baseline + phrase.bottom * peak + style.outline <= 0.8 * 1920


@pytest.mark.parametrize("position", [0.0, 1.0])
def test_extreme_positions_are_limited(position):
    style = CaptionStyle(font=FONT, position=position)
    for phrase in _phrases(_speak(ENGLISH), style):
        for word in phrase.words:
            assert word.baseline + phrase.top > 0.1 * 1920
            assert word.baseline + phrase.bottom < 0.8 * 1920


@pytest.mark.parametrize("preset", CAPTION_PRESETS)
def test_popped_words_do_not_cover_their_neighbours(preset):
    for phrase in _phrases(_speak(ENGLISH), CAPTION_PRESETS[preset]):
        words = sorted(phrase.words, key=lambda word: (word.baseline, word.x))
        for left, right in zip(words, words[1:], strict=False):
            if left.baseline != right.baseline:
                continue
            gap = (right.x - right.width / 2) - (left.x + left.width / 2)
            for word in (left, right):
                growth = word.width * (max(scale for _, scale, _ in word.keys) - 1) / 2
                assert growth < gap


def test_every_word_is_highlighted_while_it_is_spoken():
    words = _speak(" one two three four")
    (phrase,) = _phrases(words)

    for spoken, shown in zip(words, phrase.words, strict=True):
        assert shown.on == pytest.approx(spoken.start)
        times = [time for time, _, _ in shown.keys]
        assert times == sorted(times)
        highlighted = [time for time, _, mix in shown.keys if mix == 1]
        assert spoken.start <= highlighted[0] <= spoken.start + 0.1
        assert highlighted[-1] == pytest.approx(shown.off, abs=0.02) or shown.off == phrase.end


def test_no_words_no_phrases():
    assert _phrases([]) == []
    assert _phrases([Word(0, 1, " ")]) == []
    assert _phrases([Word(5, 6, " late")], duration=3) == []


def test_uppercase_knows_turkish():
    assert _texts(_phrases(_speak(" bir iyi ışık")))[0] == ["BİR", "İYİ", "IŞIK"]
    assert _texts(_phrases(_speak(" it is big")))[0] == ["IT", "IS", "BIG"]


# --- Writing direction -------------------------------------------------------------------


def _from_left(phrase):
    return [word.text for word in sorted(phrase.words, key=lambda word: word.x)]


def test_right_to_left_words_start_at_the_right():
    (phrase,) = _phrases(_speak(["שלום", "עולם", "יפה"]))
    assert _from_left(phrase) == ["יפה", "עולם", "שלום"]
    # The highlight follows the speech, not the screen
    assert sorted(phrase.words, key=lambda word: word.on)[0].text == "שלום"


@pytest.mark.parametrize(
    ("directions", "rtl", "order"),
    [
        ([False, False, False], False, [0, 1, 2]),
        ([True, True, True], True, [2, 1, 0]),
        # An English name in an Arabic sentence, and the other way around
        ([True, False, False, True], True, [3, 1, 2, 0]),
        ([False, True, True, False], False, [0, 2, 1, 3]),
        # A number belongs to the sentence
        ([True, None, True], True, [2, 1, 0]),
        ([None, False], False, [0, 1]),
    ],
)
def test_get_visual_order(directions, rtl, order):
    assert captions._get_visual_order(directions, rtl) == order


def test_languages_without_spaces_have_no_gaps():
    (phrase,) = _phrases(_speak([" 東", "京", "は", "日本"]))
    words = phrase.words
    assert [word.text for word in words] == ["東", "京", "は", "日本"]
    for left, right in zip(words, words[1:], strict=False):
        assert right.x - right.width / 2 == pytest.approx(left.x + left.width / 2)


# --- Fonts -------------------------------------------------------------------------------


def test_the_configured_font_is_used_if_it_has_all_letters(capsys):
    assert fonts.find_font("HELLO 123", FONT) == fonts.Font(FONT)
    assert fonts.Font(FONT).get_missing("HELLO") == set()
    assert "Ж" in fonts.Font(FONT).get_missing("HЖ")
    assert capsys.readouterr().out == ""


def test_another_font_is_used_for_missing_letters():
    if not any(_has_font(name) for name, _ in fonts.FALLBACK_FONTS[:5]):
        pytest.skip("no font with Cyrillic letters is installed")
    font = fonts.find_font("Привет", FONT)
    assert font.path != FONT
    assert not font.get_missing("Привет")


def test_a_broken_font_is_replaced(tmp_path, capsys):
    path = tmp_path / "broken.ttf"
    path.write_bytes(b"not a font")
    assert fonts.find_font("HELLO", str(path)).path == fonts.BUNDLED_FONT
    assert "Could not load the font" in capsys.readouterr().out


def test_missing_letters_are_reported(monkeypatch, capsys):
    monkeypatch.setattr(fonts, "FALLBACK_FONTS", [])
    phrases = _phrases(_speak(" hello мир"))
    assert _texts(phrases) == [["HELLO", "МИР"]]
    # Every letter once
    assert "subtitles: ИМР." in capsys.readouterr().out


def test_names_and_metrics_of_the_bundled_font():
    font = fonts.Font(FONT)
    assert font.full_name == "TheBoldFont-Bold"
    ascent, descent = font.line_metrics
    assert 0.5 < ascent < 1.5 and 0 < descent < 0.6


# --- ASS ---------------------------------------------------------------------------------


@pytest.mark.parametrize("preset", CAPTION_PRESETS)
def test_ass_script(preset):
    style = CAPTION_PRESETS[preset]
    phrases = _phrases(_speak(ENGLISH), style)
    script = captions.get_ass_script(phrases, style, SIZE)

    lines = [line for line in script.splitlines() if line.startswith("Dialogue:")]
    count = sum(len(phrase.words) for phrase in phrases)
    assert len(lines) == count * (3 if style.box else 2)
    for line in lines:
        start, end = re.match(r"Dialogue: \d,(\S+?),(\S+?),Word", line).groups()
        assert start < end
        assert line.count("{") == line.count("}") == 1


def test_ass_time_and_color():
    assert captions._get_ass_time(3725.129) == "1:02:05.13"
    assert captions._get_ass_time(59.999) == "0:01:00.00"
    assert captions._get_ass_color("#FFE500") == "&H00E5FF&"


# --- Pillow ------------------------------------------------------------------------------


@pytest.mark.parametrize("preset", CAPTION_PRESETS)
def test_overlay_shows_captions_only_while_there_are_some(preset):
    style = CAPTION_PRESETS[preset]
    words = [Word(0.5, 0.8, " Hello"), Word(0.8, 1.0, " you"), Word(3.0, 3.4, " bye")]
    phrases = _phrases(words, style, 4.0)
    overlay = CaptionOverlay(phrases, style, SIZE, 30)

    frames = [overlay.get_captions(frame) for frame in range(120)]
    visible = [index for index, captions_ in enumerate(frames) if captions_]
    assert visible[0] == 15
    assert 41 not in visible
    assert frames[95]

    planes, opacity, half_opacity, top = frames[20]
    assert top % 2 == 0 and top + opacity.height <= 0.85 * 1920
    assert planes[0].size == opacity.size
    assert planes[1].size == planes[2].size == half_opacity.size
    assert opacity.width == 2 * half_opacity.width
    # Something is drawn, but it does not touch the edges
    left, upper, right, lower = opacity.getbbox()
    assert left > 40 and right < 1080 - 40
    assert upper > 0 and lower < opacity.height
