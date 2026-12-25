"""Everything that is written for a video, and the timing of the script. No LLM is needed."""

import json
import os
import sys

import pytest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import config
import storyboard as module
from llm_provider import EmptyReplyError, LLMError
from storyboard import StoryScene, StoryWriter, VideoGenerationError

BROKEN = LLMError("not JSON")


@pytest.fixture(autouse=True)
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT_DIR", str(tmp_path))
    (tmp_path / "config.json").write_text(json.dumps({"verbose": True}))
    return tmp_path


@pytest.fixture
def writer():
    return StoryWriter("space", "English")


@pytest.fixture
def llm(monkeypatch):
    """Answers with the given replies, the last one forever. Collects the requests."""

    class Llm:
        json_replies = [BROKEN]
        text_replies = [LLMError("unexpected simple prompt")]
        json_prompts, text_prompts, systems = [], [], []

    def reply(replies, prompts, prompt):
        answer = replies[min(len(prompts), len(replies) - 1)]
        prompts.append(prompt)
        assert len(prompts) < 50, "endless loop"
        if isinstance(answer, Exception):
            raise answer
        return answer

    fake = Llm()
    fake.json_prompts, fake.text_prompts, fake.systems = [], [], []

    def generate_json(prompt, json_schema, system=None, attempts=3):
        fake.systems.append(system)
        return reply(fake.json_replies, fake.json_prompts, prompt)

    monkeypatch.setattr(module, "generate_json", generate_json)
    monkeypatch.setattr(
        module, "generate_text", lambda prompt: reply(fake.text_replies, fake.text_prompts, prompt)
    )
    return fake


def _story(*narrations, style="Oil painting"):
    return {
        "facts": ["fact"],
        "payoff": "payoff",
        "visual_style": style,
        "scenes": [
            {
                "narration": narration,
                "image_prompt": f"Picture {number}.",
                "second_image_prompt": f"Detail {number}.",
            }
            for number, narration in enumerate(narrations, start=1)
        ],
    }


def _ideas(*topics):
    return {"ideas": [{"evidence": "a book", "topic": topic} for topic in topics]}


# Text


@pytest.mark.parametrize(
    "raw, cleaned",
    [
        # Without the apostrophes "she'll" is spoken as "shell"
        ("Don't stop, she'll win: it's 50% off!", "Don't stop, she'll win: it's 50% off!"),
        ("**Bold** #claim\n\n`code` _here_", "Bold claim code here"),
        ("Wow \U0001F600\U0001F44D\U0001F3FD so ❤️ good \U0001F468‍\U0001F469‍\U0001F467!", "Wow so good !"),
        ('"The whole script. In quotes."', "The whole script. In quotes."),
        ('"One," he said. "Two."', '"One," he said. "Two."'),
        ("日本の桜は、春の象徴です。毎年！", "日本の桜は、春の象徴です。毎年！"),
        ("नमस्ते दुनिया। क्षेत्र", "नमस्ते दुनिया। क्षेत्र"),
        ("Größe à 25°C – l’été €5", "Größe à 25°C – l’été €5"),
    ],
)
def test_clean_script(raw, cleaned):
    assert module.clean_script(raw) == cleaned


@pytest.mark.parametrize(
    "raw, cleaned",
    [
        ("Scene 1: Cats sleep", "Cats sleep."),
        ("**Narrator:** Cats sleep!", "Cats sleep!"),
        ("[Dramatic pause] Cats sleep (music fades out).", "Cats sleep ."),
        ("Hooks: a fisherman needs them (always).", "Hooks: a fisherman needs them (always)."),
        ("猫は寝る", "猫は寝る。"),
        ("...", ""),
    ],
)
def test_clean_narration(raw, cleaned):
    assert module.clean_narration(raw) == cleaned


@pytest.mark.parametrize(
    "raw, title",
    [
        ('"Quoted title #a"', "Quoted title #a"),
        ("Here is your title:\n\n**Real <b>title** #a\n\nEnjoy!", "Real btitle #a"),
        ("Title: Why \U0001F680 fly", "Why \U0001F680 fly"),
        ("# Heading", "Heading"),
        ("#shorts first", "#shorts first"),
    ],
)
def test_clean_title(raw, title):
    assert module.clean_title(raw) == title


@pytest.mark.parametrize(
    "text, limit, expected",
    [
        ("short", 100, "short"),
        ("one two three", 13, "one two three"),
        ("one two three", 12, "one two"),
        ("one two, three", 10, "one two"),
        ("日本の桜は春の象徴です", 5, "日本の桜は"),
        # Emojis count twice
        ("\U0001F600" * 10, 5, "\U0001F600" * 2),
    ],
)
def test_truncate(text, limit, expected):
    assert module.truncate(text, limit) == expected


def test_clean_tags():
    assert module.clean_tags(["#Cats", "cats", "", "big, cats", 7]) == ["Cats", "big cats", "7"]
    assert len(module.clean_tags([f"tag {i}" for i in range(50)])) == module.MAX_TAGS

    long_tags = module.clean_tags([f"{'x' * 90} {i}" for i in range(12)])
    # YouTube counts quotes around tags with spaces, and commas
    assert sum(len(tag) + 3 for tag in long_tags) <= module.MAX_TAGS_LENGTH


def test_hashtags_come_from_the_tags():
    tags = ["deep sea", "Deepsea", "octopus", "how many hearts it has", "Größe", "extra"]
    assert module.add_hashtags("Text.", tags) == "Text.\n\n#DeepSea #Octopus #Größe"
    assert module.add_hashtags("Text #own", tags) == "Text #own"
    assert module.add_hashtags("Text.", []) == "Text."

    long = module.add_hashtags("word " * 2000, tags)
    assert long.endswith("#DeepSea #Octopus #Größe")
    assert 4900 < len(module.close_hashtags(long)) <= 5000


@pytest.mark.parametrize(
    "reply",
    [
        '["A red cat.", "A blue [big] dog."]',
        '```json\n["A red cat.",\n "A blue [big] dog."]\n```',
        # The old cleanup returned this whole array as a single prompt
        'Sure! Here you go [1]:\n["A red cat.", "A blue [big] dog."]\nHave fun!',
        '{"image_prompts": ["A red cat.", "A blue [big] dog."]}',
        '{"prompts": [{"id": 1, "prompt": "A red cat."}, {"id": 2, "prompt": "A blue [big] dog."}]}',
        '[["A red cat.", "A blue [big] dog."]]',
        '["A red cat.", "A blue [big] dog.",]',
        '["A red cat.", "A blue [big] dog."',
        '[{"prompt": "A red cat."}, {"prompt": "A blue [big] dog."},]',
        "1. A red cat.\n2. **A blue [big] dog.**",
        # Only the longest one was used, so the whole video showed a single image
        '{"image_prompt_1": "A red cat.", "image_prompt_2": "A blue [big] dog."}',
        '{"image_prompts": {"1": "A red cat.", "2": "A blue [big] dog."}}',
        '{"opening": "A red cat.", "ending": "A blue [big] dog."}',
    ],
)
def test_parse_image_prompts(reply):
    assert module.parse_image_prompts(reply) == ["A red cat.", "A blue [big] dog."]


def test_other_fields_are_not_image_prompts():
    reply = '{"id": 1, "prompt": "A red cat sleeps in the sun.", "style": "photo"}'
    assert module.parse_image_prompts(reply) == ["A red cat sleeps in the sun."]


def test_split_scenes():
    assert module.split_scenes("One. Two? “Three.” Four 3.5!") == ["One.", "Two?", "“Three.", "Four 3.5!"]
    assert module.split_scenes("猫は寝る。犬は走る！") == ["猫は寝る。", "犬は走る！"]

    # Seven seconds with the same image are boring
    long = "The cat sleeps on the old red sofa in the living room all day, and nobody ever wakes it up."
    assert module.split_scenes(long) == [
        "The cat sleeps on the old red sofa in the living room all day,",
        "and nobody ever wakes it up.",
    ]
    assert len(module.split_scenes("x" * 240)) == 1

    sentences = [f"Sentence number {i}." for i in range(35)]
    parts = module.split_scenes(" ".join(sentences))
    assert len(parts) == module.MAX_SCENES
    assert " ".join(parts) == " ".join(sentences)
    assert max(map(len, parts)) < 3 * min(map(len, parts))


@pytest.mark.parametrize(
    "text, language, expected",
    [
        ("Venus dreht sich rückwärts, sagt die NASA.", "German", True),
        ("Venus is the hottest of the planets", "German", False),
        ("Venus is the hottest of the planets", "English (UK)", True),
        ("金星は逆に回る", "Japanese", True),
        ("金星は逆に回る", "日本語", True),
        ("金星は逆に回る", "Swiss German", False),
        ("Венера вращается", "Russian", True),
        ("Venus gira al revés", "ru", False),
        ("Венера ротира", "Serbian", True),
        ("NASA 2024", "", True),
        ("2024", "German", True),
        ("Die Show heißt The Voice of Germany.", "German", True),
    ],
)
def test_is_in_language(text, language, expected):
    assert module.is_in_language(text, language) is expected


# Topic


@pytest.mark.parametrize(
    "topic, title, similar",
    [
        ("An octopus has three hearts and blue blood.", "Why octopuses have three hearts", True),
        ("The barreleye fish has a transparent head.", "Why octopuses have three hearts", False),
        ("寿司の歴史は米の保存から始まった", "寿司の歴史", True),
        ("味噌汁の具で一番古いもの", "寿司の歴史", False),
        ("Anything", "", False),
    ],
)
def test_is_similar(topic, title, similar):
    assert module.is_similar(topic, [title]) is similar


def test_topic_avoids_existing_videos(writer, llm):
    llm.json_replies = [
        _ideas("Octopuses have three hearts.", "金星は逆に回る", '"Venus spins **backwards**."')
    ]

    topic = writer.write_topic(["Old one", "Why the octopus has three hearts"])

    assert topic == "Venus spins backwards."
    assert "- Why the octopus has three hearts" in llm.json_prompts[0]
    assert "space" in llm.systems[0]


def test_only_recent_titles_are_sent(writer, llm):
    llm.json_replies = [_ideas("Venus spins backwards.")]
    writer.write_topic([f"Title {i}\nbreak" for i in range(100)] + ["Title 99 break"])
    assert "Title 99 break" in llm.json_prompts[0]
    assert llm.json_prompts[0].count("- Title") == module.MAX_RECENT_TITLES
    assert "Title 5 break" not in llm.json_prompts[0]


def test_topic_when_everything_was_done_already(writer, llm):
    llm.json_replies = [_ideas("Venus spins backwards.")]
    llm.text_replies = [EmptyReplyError("empty")]
    # A similar video is better than none
    assert writer.write_topic(["Venus spins backwards"]) == "Venus spins backwards."
    assert len(llm.json_prompts) == 2


def test_simple_topic(llm):
    llm.text_replies = [EmptyReplyError("empty"), "***", '"A *fine*\nidea"']
    writer = StoryWriter("cats", "German", "grumpy")
    assert writer.write_topic([]) == "A fine idea"
    assert "cats" in llm.text_prompts[0]
    assert "German" in llm.text_prompts[0]
    assert "grumpy" in llm.text_prompts[0]


def test_no_topic(writer, llm):
    llm.text_replies = ["***"]
    with pytest.raises(VideoGenerationError, match="no usable topic"):
        writer.write_topic([])


# Storyboard


def test_storyboard(llm):
    llm.json_replies = [_story("Venus spins **backwards**", "A day lasts 243 days.")]
    writer = StoryWriter("space", "English", "a sarcastic\nastronaut")

    scenes = writer.write_storyboard("Venus", 2)

    assert [scene.narration for scene in scenes] == ["Venus spins backwards.", "A day lasts 243 days."]
    # The same style for all images, so that they look like a series
    first, second = (scene.image_prompt for scene in scenes)
    assert first.startswith("Picture 1. Oil painting. Vertical composition")
    assert first.replace("1", "2") == second
    assert "exactly 2" in llm.json_prompts[0]
    assert "a sarcastic astronaut" in llm.systems[0] + llm.json_prompts[0]
    assert len(llm.json_prompts) == 1
    assert "image generator" in llm.json_prompts[0]


def test_stock_photos_are_searched_and_not_described(llm, monkeypatch):
    monkeypatch.setattr(module, "get_image_provider", lambda: "pexels")
    story = _story("Honey never spoils.", "Sugar binds the water.")
    story["scenes"][0]["image_prompt"] = " honey  jar "
    llm.json_replies = [story]
    scenes = StoryWriter("food", "English").write_storyboard("Honey", 2)
    # Anything more would become a part of the search
    assert [scene.image_prompt for scene in scenes] == ["honey jar", "Picture 2."]
    assert "stock photo website" in llm.json_prompts[0] and "image generator" not in llm.json_prompts[0]

    llm.text_replies = ['["honey jar", "sugar cubes"]']
    scenes = StoryWriter("food", "English").illustrate("Honey", "Honey never spoils. Sugar binds the water in every single jar.")
    assert scenes[0].image_prompt == "honey jar"
    assert "stock photo website" in llm.text_prompts[0]


@pytest.mark.parametrize(
    "language, narrations, problem",
    [
        ("English", ["Did you know Venus spins?", "It does."], '"Did you know"'),
        ("German", ["Wusstest du, dass Venus rotiert?", "Ja."], '"Wusstest du"'),
        ("English", ["Venus spins."], "1 usable scenes instead of 2"),
        ("English", ["Venus spins.", "Scene 2:"], "1 usable scenes instead of 2"),
        ("English", ["Venus spins.", "Venus spins!", "Venus spins."], "3 usable scenes"),
        ("English", ["Venus spins.", "Venus spins."], "same narration"),
        ("English", ["Venus spins.", "and so on " * 10 + "."], "too long"),
        ("German", ["Venus is the hottest of the planets.", "It is the size of Earth."], "must be in German"),
        # Small models switch the language now and then
        ("German", ["1815年，瑞士获得了永久中立。", "维也纳会议结束了。"], "must be in German"),
    ],
)
def test_problems_are_sent_back(llm, language, narrations, problem):
    good = _story("Venus eins.", "Venus zwei.")
    llm.json_replies = [_story(*narrations), good]

    scenes = StoryWriter("space", language).write_storyboard("Venus", 2)

    assert [scene.narration for scene in scenes] == ["Venus eins.", "Venus zwei."]
    assert problem in llm.json_prompts[1]


def test_best_storyboard_is_used_if_none_is_perfect(writer, llm):
    llm.json_replies = [
        _story("Did you know this?", "Same.", "Same."),
        _story("One.", "Two.", "Three."),
        BROKEN,
    ]
    scenes = writer.write_storyboard("Venus", 2)
    assert [scene.narration for scene in scenes] == ["One.", "Two.", "Three."]
    assert llm.text_prompts == []


def test_long_sentences_get_two_images(writer, llm):
    sentences = [
        "The surface of Venus is hot enough to melt lead, day and night.",
        "It rains acid.",
        "Its thick clouds trap nearly all of the heat that arrives from the Sun.",
        "Even a robot dies there within about two hours.",
    ]
    llm.json_replies = [_story(*sentences)]

    scenes = writer.write_storyboard("Venus", 4)

    # 197 characters, 3.5 seconds for each of four images
    assert [scene.image_prompt.split(".")[0] for scene in scenes] == [
        "Picture 1", "Picture 2", "Picture 3", "Picture 4",
    ]

    sentences[0] = sentences[0].replace("day and night", "by day and by night, in summer and winter")
    llm.json_replies = [_story(*sentences)]
    scenes = writer.write_storyboard("Venus", 4)
    assert [scene.image_prompt.split(".")[0] for scene in scenes] == [
        "Picture 1", "Detail 1", "Picture 2", "Picture 3", "Picture 4",
    ]
    assert scenes[0].narration == "The surface of Venus is hot enough to melt lead,"
    assert module.join_narrations([scene.narration for scene in scenes]) == " ".join(sentences)


def test_halves_of_a_japanese_sentence_belong_together():
    sentence = "本物のわさびは山間の冷たい湧き水で育つ根茎です。"
    assert module.count_images(sentence * 4) == 5
    halves = module.halve(sentence)
    assert module.join_narrations(list(halves)) == sentence
    assert module.halve("短い。") is not None
    assert module.halve("Cats.") is None
    assert module.halve("Heard 4,800 km away.") == ("Heard 4,800", "km away.")


def test_one_scene_less_is_accepted(writer, llm):
    llm.json_replies = [_story("One.", "Two.", "Three.")]
    assert len(writer.write_storyboard("Venus", 4)) == 3
    assert len(llm.json_prompts) == 1


def test_unusable_parts_of_a_storyboard_are_repaired(writer, llm):
    story = _story("One.", "Two.", style=" ")
    story["scenes"][1].update(image_prompt=" ", second_image_prompt="")
    llm.json_replies = [story]
    scenes = writer.write_storyboard("Venus", 2)
    assert scenes[1].image_prompt.startswith(f"Two. {module.DEFAULT_STYLE}.")


def test_long_scripts_have_several_sentences_per_scene(writer, llm):
    llm.json_replies = [_story(*(f"Fact {i}. Detail {i}." for i in range(10)))]
    assert len(writer.write_storyboard("Venus", 21)) == module.MAX_SCENES
    assert "exactly 10" in llm.json_prompts[0]
    assert "about 2 short sentences" in llm.json_prompts[0]


@pytest.mark.parametrize("reply", [BROKEN, _story("Far too short.")])
def test_small_models_get_simple_prompts(writer, llm, reply):
    llm.json_replies = [reply]
    llm.text_replies = [
        "**Venus spins backwards.** A day lasts 243 days. It rains acid. Nothing survives there.",
        'Sure:\n["Venus from far away", "A slow sunrise", "Yellow clouds", "A melted probe"]',
    ]

    scenes = writer.write_storyboard("Venus", 4)

    assert [scene.narration for scene in scenes] == [
        "Venus spins backwards.", "A day lasts 243 days.", "It rains acid.", "Nothing survives there.",
    ]
    assert scenes[2].image_prompt.startswith("Yellow clouds. Cinematic")
    assert "3. It rains acid." in llm.text_prompts[1]


def test_too_few_simple_image_prompts(writer, llm):
    llm.text_replies = ['["first", "second"]']
    scenes = writer.illustrate("Venus", "One. Two. Three. Four.")
    assert [scene.image_prompt.split(".")[0] for scene in scenes] == ["first", "first", "second", "second"]


def test_unparseable_image_prompts_fall_back_to_the_script(writer, llm):
    llm.text_replies = ["I cannot help with that."]
    scenes = writer.illustrate("Cats", "Cats sleep a lot. They're also fast.")
    assert len(llm.text_prompts) == module.MAX_LLM_ATTEMPTS
    assert scenes[1].image_prompt.startswith("Cats: They're also fast. Cinematic")


def test_too_long_script_is_shortened_after_a_few_attempts(writer, llm):
    llm.text_replies = ["This is a sentence. " * 400]
    script = writer.write_simple_script("Venus", 4)
    assert len(llm.text_prompts) == module.MAX_LLM_ATTEMPTS
    assert 4900 < len(script) <= module.MAX_SCRIPT_LENGTH
    assert script.endswith("This is a sentence.")


def test_unusable_script_is_requested_again(writer, llm):
    # Thinking models run out of tokens now and then
    llm.text_replies = ["***", EmptyReplyError("empty"), "Fine now."]
    assert writer.write_simple_script("Venus", 4) == "Fine now."

    llm.text_replies = ["***"]
    with pytest.raises(VideoGenerationError, match="no usable script"):
        writer.write_simple_script("Venus", 4)


def test_connection_errors_are_not_retried(writer, llm):
    llm.json_replies = llm.text_replies = [LLMError("Could not connect")]
    with pytest.raises(LLMError, match="Could not connect"):
        writer.write_storyboard("Venus", 4)
    assert (len(llm.json_prompts), len(llm.text_prompts)) == (1, 1)


# Title, description and tags


def test_metadata(llm):
    llm.json_replies = [
        {"title": '"Warum <Venus> **anders** ist"', "description": "<Text>.", "tags": ["#Venus", "venus", "Der Planet"]}
    ]
    metadata = StoryWriter("space", "German", "grumpy").write_metadata("Venus", "Das Skript.")
    assert metadata == {
        "title": "Warum Venus anders ist",
        "description": "Text.\n\n#Venus #DerPlanet",
        "tags": ["Venus", "Der Planet"],
    }
    assert "Das Skript." in llm.json_prompts[0]
    assert "German" in llm.json_prompts[0]
    assert "grumpy" in llm.systems[0]


def test_too_long_titles(writer, llm):
    # Issue 265: an endless loop
    long_title = "The amazing story of the smallest planet " * 4 + "#space"
    llm.json_replies = [{"title": long_title, "description": "Text", "tags": []}]

    title = writer.write_metadata("Venus", "Script.")["title"]

    assert len(llm.json_prompts) == 2
    assert str(len(long_title)) in llm.json_prompts[1]
    assert 50 < len(title) <= 100
    assert long_title.startswith(title)
    assert long_title[len(title)] == " "


def test_simple_metadata(writer, llm):
    long_title = "The amazing story of the smallest planet " * 4
    llm.text_replies = [long_title, "Short one #space", EmptyReplyError("empty"), "Some <b>text"]
    assert writer.write_metadata("Venus", "Script.") == {
        "title": "Short one #space",
        "description": "Some btext\n\n#Space",
        "tags": ["space"],
    }


def test_endless_empty_replies(writer, llm):
    llm.text_replies = [EmptyReplyError("empty")]
    metadata = writer.write_metadata("Why cats sleep", "Cats sleep. A lot.")
    assert metadata["title"] == "Why cats sleep"
    assert metadata["description"].startswith("Cats sleep. A lot.")


def test_title_leaves_room_for_the_space_after_a_hashtag(writer, llm):
    # The upload types a space after it, and 101 characters are too many
    exact = "x" * 94 + " #cats"
    assert len(exact) == 100
    llm.text_replies = [exact, "Short #cats", "Text"]
    assert writer.write_metadata("a", "b")["title"] == "Short #cats"

    llm.text_replies = [exact]
    assert writer.write_metadata("a", "b")["title"] == "x" * 94

    fits = "x" * 93 + " #cats"
    llm.text_replies = [fits]
    assert writer.write_metadata("a", "b")["title"] == fits


def test_description_limits(writer, llm):
    llm.json_replies = [{"title": "T", "description": "Line one\n\nline two #tag\n" * 900, "tags": []}]
    description = writer.write_metadata("a", "b")["description"]
    assert description.startswith("Line one\n\nline two #tag\n")
    assert 4900 < len(module.close_hashtags(description)) <= 5000


# Timing


def test_split_words():
    assert module.split_words("“Hello,” she said – twice …") == ["“Hello,”", "she", "said –", "twice …"]
    assert module.split_words("- one (two)") == ["-one", "(two)"]
    assert module.split_words("「桜」は2024年、咲く。") == ["「桜」", "は", "2024", "年、", "咲", "く。"]
    assert module.split_words("… !") == []


def test_misheard_words_keep_the_spelling_of_the_script():
    words = module.split_words("The Barreleye has 16 teeth, they glow.")
    heard = [
        (0.0, 0.2, " The"), (0.2, 0.5, " barrel"), (0.5, 0.8, " I"), (0.9, 1.2, " has"),
        (1.4, 1.9, " sixteen"), (1.9, 2.2, " teeth."), (2.4, 2.8, " They"), (2.8, 3.1, " grow."),
    ]
    timed = module.align_words(words, heard, 3.2)

    assert [(round(start, 2), round(end, 2), text) for start, end, text in timed] == [
        (0.0, 0.2, "The"), (0.2, 0.8, "Barreleye"), (0.9, 1.2, "has"), (1.4, 1.9, "16"),
        (1.9, 2.2, "teeth,"), (2.4, 2.8, "they"), (2.8, 3.1, "glow."),
    ]


def test_words_that_were_not_heard_fill_the_gap():
    timed = module.align_words(["one", "two", "three", "four"], [(0, 1, "one"), (3, 4, "four")], 4)
    (_, _, _), two, three, four = timed
    assert two == (1.0, 1.75, "two")
    assert three == (1.75, 3.0, "three")
    assert four == (3.0, 4.0, "four")


def test_words_after_a_pause_do_not_start_early():
    # Heard differently, but the pause is known
    heard = [(0.0, 1.0, "katz"), (2.0, 3.0, "slip"), (3.0, 4.0, "now")]
    timed = module.align_words(["cats", "sleep", "all", "day"], heard, 4)
    starts = [start for start, _, _ in timed]
    assert starts[0] == 0
    assert all(not 1.0 < start < 2.0 for start in starts)


def test_japanese_is_aligned_by_character():
    heard = [(0.0, 1.0, "桜は"), (1.5, 2.5, "春の"), (2.5, 3.0, "商品です")]
    timed = module.align_words(module.split_words("桜は春の象徴です。"), heard, 3)
    times = {text: start for start, _, text in timed}
    assert times["は"] == pytest.approx(0.5)
    assert times["春"] == pytest.approx(1.5)
    assert 2.5 <= times["象"] < times["徴"] < times["で"]


def test_strange_timestamps_become_usable():
    words = [f"w{i}" for i in range(30)]
    heard = [(5.0, 4.0, "w0"), (-1, 0, "w1"), (9, 99, "w20"), (2, 2, "w3"), (2, 2, "w4")]
    timed = module.align_words(words, heard, 6.0)

    assert [text for _, _, text in timed] == words
    for (start, end, _), (following, _, _) in zip(timed, timed[1:], strict=False):
        assert 0 <= start < end <= following + 1e-9
    assert timed[-1][1] <= 6.0

    assert module.align_words([], heard, 6.0) == []


def test_estimated_times_without_speech_recognition():
    timed = module.align_words(["a", "extraordinary", "cat"], [], 3.4)
    durations = [end - start for start, end, _ in timed]
    assert sum(durations) == pytest.approx(3.4)
    assert durations[1] > 4 * durations[2] > 4 * durations[0]


def test_scenes_follow_the_narration():
    scenes = [StoryScene("Cats sleep.", ""), StoryScene("Dogs run away.", ""), StoryScene("Why?", "")]
    heard = [
        (0.2, 0.5, "cats"), (0.5, 1.0, "sleep"),
        (2.0, 2.4, "dogs"), (2.4, 2.8, "run"), (2.8, 3.0, "away"),
        (3.05, 3.5, "why"),
    ]
    words = module.time_scenes(scenes, heard, 4.0)

    assert len(words) == 6
    assert [(round(scene.start, 2), round(scene.end, 2)) for scene in scenes] == [
        (0.0, 1.9),
        # Never cuts off the last word
        (1.9, 3.0),
        (3.0, 4.0),
    ]
