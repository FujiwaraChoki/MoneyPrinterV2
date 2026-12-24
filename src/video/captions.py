"""
Captions in short phrases that highlight the word that is spoken.

The words are grouped to phrases and every word gets a fixed place on the screen. This is
drawn by libass (get_ass_script) or, if FFmpeg was built without it, by overlay.py.
"""

import re
import math
import unicodedata

from dataclasses import dataclass, replace
from itertools import combinations, pairwise

from status import warning

from .fonts import Font, find_font

# The buttons of the Shorts player cover the right edge, title and channel the bottom.
MARGIN_LEFT = 130
MARGIN_RIGHT = 150
SAFE_TOP = 0.12
SAFE_BOTTOM = 0.79

# Seconds
PHRASE_PAUSE = 0.45  # A longer pause starts a new phrase
PHRASE_HOLD = 0.35  # How long a phrase stays after its last word
MIN_WORD_DURATION = 0.08
ENTER_DURATION = 0.08
HIGHLIGHT_DURATION = 0.07
SETTLE_DURATION = 0.12
LEAVE_DURATION = 0.10

# Size of a phrase when it appears
ENTER_SCALE = 0.9

# Longer words of languages without spaces are cut, they are whole sentences
MAX_UNSPACED_CHARACTERS = 6

# Chinese, Japanese, Thai, Lao, Burmese and Khmer have no spaces between words
UNSPACED = re.compile(
    "[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3005-\u3007\u3040-\u30ff\u3400-\u9fff"
    "\uf900-\ufaff\uff66-\uff9d\U00020000-\U0003ffff]"
)
SENTENCE_END = re.compile(r"[.!?…。！？؟।۔]['\"”’»)\]]*$")
CLAUSE_END = re.compile(r"[,;:،、，；：–—-]['\"”’»)\]]*$")
QUIET_PUNCTUATION = ".,;:،؛。、，；："

# Many display fonts only have the plain variants. Braces and backslashes are commands
# for libass.
PLAIN_CHARACTERS = str.maketrans(
    {
        "‘": "'", "’": "'", "‚": ",", "“": '"', "”": '"', "„": '"', "–": "-", "—": "-",
        "‑": "-", "…": "...", "{": "(", "}": ")", "\\": "/",
    }
)


@dataclass
class Word:
    """
    A spoken word.

    Attributes:
        start (float): When it starts, in seconds
        end (float): When it ends, in seconds
        text (str): The word. If words start with a space, like those of Whisper, a word
            without one belongs to the previous one.
    """

    start: float
    end: float
    text: str


@dataclass(frozen=True)
class CaptionStyle:
    """
    How the captions look. Sizes are pixels in a video of 1080x1920.

    Attributes:
        font (str | None): Path to a font file, None for "font" in config.json
        size (int): Font size
        uppercase (bool): Whether to show everything in capital letters
        color (str): Color of the text, like "#FFFFFF"
        highlight (str): Color of the word that is spoken
        box (str | None): Color of a box behind the word that is spoken
        outline (float): Width of the outline
        outline_color (str): Color of the outline
        shadow (float): Strength of the soft shadow, 0 to 1
        pop (float): How much the spoken word grows for a moment, 1 is not at all
        max_words (int): Most words that are shown at once
        max_lines (int): Most lines that are shown at once
        position (float): Vertical center, 0 is the top and 1 the bottom of the video
        punctuation (bool): Whether to show commas and periods at the end of words
    """

    font: str | None = None
    size: int = 104
    uppercase: bool = True
    color: str = "#FFFFFF"
    highlight: str = "#FFE500"
    box: str | None = None
    outline: float = 9
    outline_color: str = "#000000"
    shadow: float = 0.55
    pop: float = 1.12
    max_words: int = 4
    max_lines: int = 2
    position: float = 0.64
    punctuation: bool = False


CAPTION_PRESETS: dict[str, CaptionStyle] = {
    "bold": CaptionStyle(),
    "clean": CaptionStyle(
        size=72,
        uppercase=False,
        highlight="#7FE3FF",
        outline=3,
        shadow=0.75,
        pop=1.05,
        max_words=7,
        position=0.67,
        punctuation=True,
    ),
    "karaoke": CaptionStyle(
        size=92,
        box="#7C3AED",
        highlight="#FFFFFF",
        outline=7,
        shadow=0.45,
        pop=1.06,
        max_words=4,
    ),
}


@dataclass(frozen=True)
class Token:
    """
    A piece of text that is highlighted on its own.

    Attributes:
        start (float): When it starts, in seconds
        end (float): When it ends, in seconds
        text (str): The text, without spaces at the start and the end
        spaced (bool): Whether there is a space before it
    """

    start: float
    end: float
    text: str
    spaced: bool


@dataclass(frozen=True)
class PlacedWord:
    """
    A word with its place on the screen.

    Attributes:
        text (str): The text
        font (Font): The font
        size (float): Font size in pixels
        x (float): Horizontal center
        baseline (float): The line that the letters stand on
        width (float): Width of the text
        enter_x (float): Horizontal center at the start, the phrase grows into place
        enter_baseline (float): The line that the letters stand on at the start
        keys (tuple): Animation as (seconds, scale, highlight from 0 to 1), linear in between
        on (float): When the highlight starts, in seconds
        off (float): When the highlight ends, in seconds
    """

    text: str
    font: Font
    size: float
    x: float
    baseline: float
    width: float
    enter_x: float
    enter_baseline: float
    keys: tuple
    on: float
    off: float


@dataclass(frozen=True)
class Phrase:
    """
    The words that are shown at the same time.

    Attributes:
        start (float): When it appears, in seconds
        end (float): When it disappears, in seconds
        words (tuple[PlacedWord, ...]): The words
        top (float): Upper edge of the tallest letter, relative to the baseline
        bottom (float): Lower edge of the lowest letter, relative to the baseline
    """

    start: float
    end: float
    words: tuple
    top: float
    bottom: float


def _split_word(word: Word) -> list[tuple[float, float, str, bool]]:
    """
    Cuts entries that consist of several words, e.g. lines of a subtitle file. The time is
    divided by the number of letters.

    Args:
        word (Word): The entry

    Returns:
        pieces (list[tuple[float, float, str, bool]]): Start, end, text and whether a space
            is in front, which is unknown (False) for the first one
    """
    pieces = []
    for part in word.text.split():
        spaced = bool(pieces)
        if UNSPACED.search(part) and len(part) > MAX_UNSPACED_CHARACTERS:
            chunks = []
            # Commas and periods stay with the text before them
            for clause in re.findall(r"[^、。，．！？；：]+[、。，．！？；：]*|.+", part):
                count = 1
                if len(clause) > MAX_UNSPACED_CHARACTERS:
                    count = math.ceil(len(clause) / (MAX_UNSPACED_CHARACTERS - 2))
                size = math.ceil(len(clause) / count)
                chunks += [clause[i : i + size] for i in range(0, len(clause), size)]
        else:
            chunks = [part]
        for index, chunk in enumerate(chunks):
            pieces.append((chunk, spaced and index == 0))

    total = sum(len(text) for text, _ in pieces)
    length = max(word.end - word.start, 0)
    timed, done = [], 0
    for text, spaced in pieces:
        start = word.start + length * done / total
        done += len(text)
        timed.append((start, word.start + length * done / total, text, spaced))
    return timed


def _is_attached(text: str, previous: str) -> bool:
    """
    Checks if a text cannot stand apart from the one before.

    Args:
        text (str): The text
        previous (str): The text before

    Returns:
        is_attached (bool): Whether they belong together
    """
    opening = ("Ps", "Pi")
    if all(unicodedata.category(c) in opening or c in "¿¡" for c in previous):
        return True
    if unicodedata.category(text[0]).startswith("M") or text[0] in "ーゝゞ々":
        return True
    return all(
        unicodedata.category(c)[0] in "PS" and unicodedata.category(c) not in opening
        and c not in "¿¡$€£#@&"
        for c in text
    )


def get_tokens(words: list[Word], duration: float) -> list[Token]:
    """
    Cleans up the words: every token is one word with its punctuation, in order, inside the
    video and visible for long enough.

    Args:
        words (list[Word]): The words of the speech recognition or the voice
        duration (float): Duration of the video in seconds

    Returns:
        tokens (list[Token]): The tokens
    """
    words = [Word(w.start, w.end, w.text) for w in words if w.text and w.text.strip()]
    words.sort(key=lambda word: word.start)
    # Whisper marks words with a space, "don" and "'t" are one word then
    has_marks = any(word.text[0].isspace() for word in words[1:])

    tokens: list[Token] = []
    for word in words:
        text = unicodedata.normalize("NFC", word.text).translate(PLAIN_CHARACTERS)
        # No font has emojis in the style of the captions
        text = "".join(c for c in text if unicodedata.category(c) != "So" and c != "\ufe0f")
        marked = text[:1].isspace()

        for index, (start, end, piece, spaced) in enumerate(_split_word(replace(word, text=text))):
            previous = tokens[-1] if tokens else None
            if previous:
                unspaced = bool(UNSPACED.search(previous.text[-1]) or UNSPACED.search(piece[0]))
                if index == 0:
                    spaced = marked or not (has_marks or unspaced)
                attached = _is_attached(piece, previous.text)
                if attached or not (spaced or unspaced):
                    # Punctuation is only apart from the word if it was written like that
                    space = " " if spaced and (marked or index) else ""
                    tokens[-1] = replace(
                        previous, end=max(previous.end, end), text=previous.text + space + piece
                    )
                    continue
            tokens.append(Token(start, end, piece, spaced))

    timed: list[Token] = []
    for token in tokens:
        start = max(token.start, 0.0)
        if timed:
            # Some timestamps are the same, the word would never be highlighted
            start = max(start, timed[-1].start + MIN_WORD_DURATION)
        if start >= duration:
            break
        end = min(max(token.end, start + MIN_WORD_DURATION), duration)
        timed.append(replace(token, start=start, end=end))
    return timed


def is_rtl(text: str) -> bool | None:
    """
    Checks the writing direction of a text.

    Args:
        text (str): The text

    Returns:
        is_rtl (bool | None): Whether it is written from right to left, None for numbers
    """
    for character in text:
        direction = unicodedata.bidirectional(character)
        if direction in ("R", "AL"):
            return True
        if direction == "L":
            return False
    return None


def _get_visual_order(directions: list[bool | None], rtl: bool) -> list[int]:
    """
    Orders the words of a line from left to right. Several words in the other direction
    keep their own order, e.g. an English name in an Arabic sentence.

    Args:
        directions (list[bool | None]): is_rtl() of every word
        rtl (bool): Direction of the sentence

    Returns:
        order (list[int]): Indices of the words from left to right
    """
    runs: list[list[int]] = []
    last = rtl
    for index, direction in enumerate(directions):
        direction = rtl if direction is None else direction
        if direction != rtl and runs and last == direction:
            runs[-1].append(index)
        else:
            runs.append([index])
        last = direction

    if rtl:
        return [index for run in reversed(runs) for index in run]
    return [index for run in runs for index in reversed(run)]


class _Layout:
    """
    Breaks the words into phrases and lines, and places them.
    """

    def __init__(self, tokens: list[Token], style: CaptionStyle, size: tuple[int, int]) -> None:
        """
        Args:
            tokens (list[Token]): All tokens of the video
            style (CaptionStyle): The style
            size (tuple[int, int]): Width and height of the video
        """
        self.style = style
        # Everything is designed for 1080x1920
        self.unit = size[0] / 1080
        self.height = size[1]
        self.left = MARGIN_LEFT * self.unit
        self.max_width = size[0] - (MARGIN_LEFT + MARGIN_RIGHT) * self.unit
        self.size = style.size * self.unit

        self.tokens = tokens
        self.texts = [self._get_shown_text(token.text) for token in tokens]
        text = "".join(self.texts)
        self.is_turkish = any(character in "ğĞıİ" for character in text)
        if style.uppercase:
            self.texts = [self._to_upper(shown) for shown in self.texts]
            text = "".join(self.texts)

        # One font for everything looks best. Single words may need another one.
        self.font = find_font(text, style.font)
        missing = self.font.get_missing(text)
        self.fonts = [
            find_font(shown, self.font.path) if missing & set(shown) else self.font
            for shown in self.texts
        ]
        self._warn_about_missing()
        self.widths = [
            font.load(self.size).getlength(shown)
            for font, shown in zip(self.fonts, self.texts, strict=True)
        ]
        # Room for the outline and the box of the word next to it
        space = max(self.font.load(self.size).getlength(" "), 0.26 * self.size)
        self.space = space + (0.16 * self.size if style.box else 0.07 * self.size)
        self.directions = directions = [is_rtl(shown) for shown in self.texts]
        self.rtl = directions.count(True) > directions.count(False)

    def _warn_about_missing(self) -> None:
        """
        Tells the user which characters are missing in the video.
        """
        missing = set()
        for font, text in zip(self.fonts, self.texts, strict=True):
            missing |= font.get_missing(text)
        if missing:
            warning(
                f"No font has these characters of the subtitles: {''.join(sorted(missing))}. "
                "Put a font for your language into the fonts folder and set 'font' in "
                "config.json."
            )

    def _get_shown_text(self, text: str) -> str:
        """
        Removes quiet punctuation if the style does not show it.

        Args:
            text (str): The text of a token

        Returns:
            text (str): The text to show
        """
        if self.style.punctuation:
            return text
        if text.endswith("..."):
            return text
        return text.rstrip(QUIET_PUNCTUATION).rstrip() or text

    def _to_upper(self, text: str) -> str:
        """
        Converts a text to capital letters.

        Args:
            text (str): The text

        Returns:
            text (str): The text in capital letters
        """
        if self.is_turkish:
            text = text.replace("i", "İ").replace("ı", "I")
        return unicodedata.normalize("NFC", text.upper())

    def _get_width(self, first: int, last: int) -> float:
        """
        Measures words in one line.

        Args:
            first (int): Index of the first token
            last (int): Index after the last token

        Returns:
            width (float): Width in pixels
        """
        spaces = sum(self.tokens[index].spaced for index in range(first + 1, last))
        return sum(self.widths[first:last]) + spaces * self.space

    def _get_lines(self, first: int, last: int) -> list[tuple[int, int]] | None:
        """
        Breaks words into as few lines as possible, which are about equally long.

        Args:
            first (int): Index of the first token
            last (int): Index after the last token

        Returns:
            lines (list[tuple[int, int]]): Index of the first and after the last token of every
                line, None if there is not enough space
        """
        for count in range(1, max(self.style.max_lines, 1) + 1):
            best = None
            for breaks in combinations(range(first + 1, last), count - 1):
                edges = [first, *breaks, last]
                lines = list(pairwise(edges))
                longest = max(self._get_width(*line) for line in lines)
                if longest <= self.max_width and (best is None or longest < best[0]):
                    best = (longest, lines)
            if best:
                return best[1]
        return None

    def _split_segment(self, first: int, last: int) -> list[tuple[int, int]]:
        """
        Splits a sentence into phrases of similar length, preferably at commas.

        Args:
            first (int): Index of the first token
            last (int): Index after the last token

        Returns:
            phrases (list[tuple[int, int]]): Index of the first and after the last token
        """
        # Words of languages without spaces are single characters or syllables
        letters = [len(text) for text in self.texts]
        average = sum(letters[first:last]) / (last - first)
        max_words = max(self.style.max_words, 1)
        if average < 3 and any(UNSPACED.search(text) for text in self.texts[first:last]):
            max_words *= 2

        # The best way to split everything before a token, as (cost, start of the last phrase)
        best = {first: (0.0, first)}
        for end in range(first + 1, last + 1):
            options = []
            for start in range(max(first, end - max_words), end):
                if end - start > 1 and self._get_lines(start, end) is None:
                    continue
                cost = best[start][0] + ((max_words - (end - start)) / max_words) ** 2 + 0.1
                if end < last:
                    text = self.tokens[end - 1].text
                    if CLAUSE_END.search(text):
                        cost -= 0.35
                    elif len(text) <= 3 and self.tokens[end].spaced:
                        # "the" or "a" belong to the next word
                        cost += 0.12
                if any(CLAUSE_END.search(t.text) for t in self.tokens[start : end - 1]):
                    cost += 0.12
                options.append((cost, start))
            best[end] = min(options)

        phrases = []
        while last > first:
            start = best[last][1]
            phrases.append((start, last))
            last = start
        return phrases[::-1]

    def get_spans(self) -> list[tuple[int, int]]:
        """
        Splits all tokens into phrases. Sentences and pauses are never crossed.

        Returns:
            spans (list[tuple[int, int]]): Index of the first and after the last token
        """
        spans, first = [], 0
        for index in range(1, len(self.tokens) + 1):
            if index < len(self.tokens):
                previous, token = self.tokens[index - 1], self.tokens[index]
                if (
                    token.start - previous.end < PHRASE_PAUSE
                    and not SENTENCE_END.search(previous.text)
                ):
                    continue
            spans.extend(self._split_segment(first, index))
            first = index
        return spans

    def _get_pop(self, width: float) -> float:
        """
        Limits the pop of long words, they would cover their neighbours.

        Args:
            width (float): Width of the word

        Returns:
            pop (float): How much the word grows, 1 is not at all
        """
        return 1 + min(self.style.pop - 1, 1.1 * self.space / max(width, 1))

    def _get_keys(self, start: float, end: float, on: float, off: float, pop: float) -> tuple:
        """
        Plans the animation of a word: the phrase grows into place, the spoken word pops
        and settles, and goes back when the next word is spoken.

        Args:
            start (float): When the phrase appears
            end (float): When the phrase disappears
            on (float): When the word is spoken
            off (float): When the next word is spoken
            pop (float): How much the word grows

        Returns:
            keys (tuple): See PlacedWord
        """
        settled = 1 + (pop - 1) * 0.45
        # Short words get a faster animation
        speed = min(1.0, (off - on) / (HIGHLIGHT_DURATION + SETTLE_DURATION))
        keys = [(start, ENTER_SCALE, 0.0)]
        entered = min(start + ENTER_DURATION, on)
        if entered > start:
            keys.append((entered, 1.0, 0.0))
        if on > entered:
            keys.append((on, 1.0, 0.0))
        peak = on + HIGHLIGHT_DURATION * speed
        keys.append((peak, pop, 1.0))
        keys.append((peak + SETTLE_DURATION * speed, settled, 1.0))
        if off < end:
            keys.append((max(off, keys[-1][0]), settled, 1.0))
            keys.append((off + LEAVE_DURATION, 1.0, 0.0))
        return tuple(keys)

    def place(self, first: int, last: int, next_start: float | None, duration: float) -> Phrase:
        """
        Places the words of a phrase on the screen.

        Args:
            first (int): Index of the first token
            last (int): Index after the last token
            next_start (float | None): When the next phrase starts
            duration (float): Duration of the video in seconds

        Returns:
            phrase (Phrase): The phrase
        """
        style = self.style
        start = self.tokens[first].start
        end = min(self.tokens[last - 1].end + PHRASE_HOLD, duration)
        if next_start is not None and next_start - end < PHRASE_PAUSE:
            # Do not flicker between two phrases
            end = next_start

        # A single word that is too long is made smaller
        lines = self._get_lines(first, last) or [(first, last)]
        longest = max(self._get_width(*line) for line in lines)
        scale = min(1.0, self.max_width / max(longest, 1))
        size = self.size * scale

        tops, bottoms = [], []
        for font, text in zip(self.fonts[first:last], self.texts[first:last], strict=True):
            _, top, _, bottom = font.load(size).getbbox(text, anchor="ls")
            tops.append(top)
            bottoms.append(bottom)
        top, bottom = min(tops), max(bottoms)

        letter_height = bottom - top
        pitch = max(1.16 * size, letter_height + 0.22 * size + 2 * style.outline * self.unit)
        block = letter_height + (len(lines) - 1) * pitch
        # Tall blocks must not reach into the title of the video
        center = style.position * self.height
        center = min(center, SAFE_BOTTOM * self.height - block / 2 - 0.25 * size)
        center = max(center, SAFE_TOP * self.height + block / 2 + 0.25 * size)

        middle = self.left + self.max_width / 2
        placed = []
        for row, (line_first, line_last) in enumerate(lines):
            baseline = center - block / 2 - top + row * pitch
            width = self._get_width(line_first, line_last) * scale
            x = self.left + (self.max_width - width) / 2
            order = _get_visual_order(self.directions[line_first:line_last], self.rtl)
            previous = None
            for offset in order:
                index = line_first + offset
                if previous is not None:
                    # The space belongs to the word that is read later
                    x += self.tokens[max(index, previous)].spaced * self.space * scale
                word_width = self.widths[index] * scale
                on = self.tokens[index].start
                off = self.tokens[index + 1].start if index + 1 < last else end
                placed.append(
                    PlacedWord(
                        text=self.texts[index],
                        font=self.fonts[index],
                        size=size,
                        x=x + word_width / 2,
                        baseline=baseline,
                        width=word_width,
                        enter_x=middle + (x + word_width / 2 - middle) * ENTER_SCALE,
                        enter_baseline=center + (baseline - center) * ENTER_SCALE,
                        keys=self._get_keys(start, end, on, off, self._get_pop(word_width)),
                        on=on,
                        off=off,
                    )
                )
                x += word_width
                previous = index
        return Phrase(start, end, tuple(placed), top, bottom)


def get_phrases(
    words: list[Word], style: CaptionStyle, size: tuple[int, int], duration: float
) -> list[Phrase]:
    """
    Turns spoken words into phrases with a place on the screen.

    Args:
        words (list[Word]): The spoken words
        style (CaptionStyle): The style
        size (tuple[int, int]): Width and height of the video
        duration (float): Duration of the video in seconds

    Returns:
        phrases (list[Phrase]): The phrases in order, they never overlap
    """
    tokens = get_tokens(words, duration)
    if not tokens:
        return []

    layout = _Layout(tokens, style, size)
    spans = layout.get_spans()
    phrases = []
    for index, (first, last) in enumerate(spans):
        has_next = index + 1 < len(spans)
        next_start = tokens[spans[index + 1][0]].start if has_next else None
        phrases.append(layout.place(first, last, next_start, duration))
    return phrases


def get_box(phrase: Phrase, word: PlacedWord) -> tuple[float, float, float]:
    """
    Calculates the box behind a spoken word.

    Args:
        phrase (Phrase): The phrase, all of its boxes are equally high
        word (PlacedWord): The word

    Returns:
        box (tuple[float, float, float]): Width, height and vertical center
    """
    padding = 0.17 * word.size
    height = phrase.bottom - phrase.top + 2 * padding
    return word.width + 2 * padding, height, word.baseline + (phrase.top + phrase.bottom) / 2


def get_box_radius(height: float) -> float:
    """
    Calculates how round the corners of a box are.

    Args:
        height (float): Height of the box

    Returns:
        radius (float): The radius
    """
    return 0.22 * height


def _get_ass_color(color: str) -> str:
    """
    Converts a color to the notation of ASS.

    Args:
        color (str): The color, like "#FFE500"

    Returns:
        color (str): The color, like "&H00E5FF&"
    """
    red, green, blue = color[1:3], color[3:5], color[5:7]
    return f"&H{blue}{green}{red}&".upper()


def _get_ass_time(seconds: float) -> str:
    """
    Formats a time for ASS.

    Args:
        seconds (float): The time

    Returns:
        time (str): The time, like "0:00:01.25"
    """
    hundredths = round(seconds * 100)
    return (
        f"{hundredths // 360000}:{hundredths // 6000 % 60:02}:"
        f"{hundredths // 100 % 60:02}.{hundredths % 100:02}"
    )


def _get_ass_box(width: float, height: float) -> str:
    """
    Draws a rounded rectangle with the commands of ASS.

    Args:
        width (float): Width
        height (float): Height

    Returns:
        drawing (str): The commands
    """
    w, h, r = round(width), round(height), round(get_box_radius(height))
    c = round(r * 0.45)  # Bezier curves come close to a circle like this
    return (
        f"m {r} 0 l {w - r} 0 b {w - c} 0 {w} {c} {w} {r} l {w} {h - r} "
        f"b {w} {h - c} {w - c} {h} {w - r} {h} l {r} {h} b {c} {h} 0 {h - c} 0 {h - r} "
        f"l 0 {r} b 0 {c} {c} 0 {r} 0"
    )


def get_ass_script(phrases: list[Phrase], style: CaptionStyle, size: tuple[int, int]) -> str:
    """
    Writes the captions as a subtitle file for libass.

    Args:
        phrases (list[Phrase]): The phrases
        style (CaptionStyle): The style
        size (tuple[int, int]): Width and height of the video

    Returns:
        script (str): Content of the .ass file
    """
    unit = size[0] / 1080
    color, highlight = _get_ass_color(style.color), _get_ass_color(style.highlight)
    events = []

    def add(layer: int, start: float, end: float, text: str) -> None:
        events.append(
            f"Dialogue: {layer},{_get_ass_time(start)},{_get_ass_time(end)},"
            f"Word,,0,0,0,,{text}"
        )

    for phrase in phrases:
        for word in phrase.words:
            # libass scales a font so that ascent + descent is the font size
            ascent, descent = word.font.line_metrics
            line_height = word.size * (ascent + descent)
            shift = word.size * (descent - ascent) / 2
            begin = round(phrase.start * 100) / 100

            enter = round((min(phrase.start + ENTER_DURATION, phrase.end) - begin) * 1000)

            def get_move(offset: float, word=word, shift=shift, enter=enter) -> str:
                y = shift + offset
                return (
                    rf"\move({word.enter_x:.2f},{word.enter_baseline + y:.2f},"
                    rf"{word.x:.2f},{word.baseline + y:.2f},0,{enter})"
                )

            _, scale, mix = word.keys[0]
            base = (
                rf"\an5\fn{word.font.full_name}\fs{line_height:.3f}"
                rf"\fscx{scale * 100:.1f}\fscy{scale * 100:.1f}"
            )
            motion, colors = "", ""
            for (start, _, last_mix), (end, scale, mix) in pairwise(word.keys):
                times = f"{max(0, round((start - begin) * 1000))},{round((end - begin) * 1000)}"
                motion += rf"\t({times},\fscx{scale * 100:.1f}\fscy{scale * 100:.1f})"
                if mix != last_mix:
                    colors += rf"\t({times},\1c{highlight if mix else color})"

            if style.shadow > 0:
                alpha = f"&H{round(255 * (1 - style.shadow)):02X}&"
                add(
                    0, phrase.start, phrase.end,
                    rf"{{{base}{get_move(5 * unit)}\1c&H000000&\3c&H000000&"
                    rf"\1a{alpha}\3a{alpha}\bord{(style.outline + 3) * unit:.2f}"
                    rf"\blur{9 * unit:.1f}{motion}}}{word.text}",
                )
            if style.box:
                width, height, center = get_box(phrase, word)
                grow = round(HIGHLIGHT_DURATION * 1000)
                add(
                    1, word.on, word.off,
                    rf"{{\an5\pos({word.x:.2f},{center:.2f})\1c{_get_ass_color(style.box)}"
                    rf"\bord0\fscx88\fscy88\t(0,{grow},\fscx100\fscy100)\p1}}"
                    + _get_ass_box(width, height),
                )
            add(
                2, phrase.start, phrase.end,
                rf"{{{base}{get_move(0)}\1c{color}"
                rf"\3c{_get_ass_color(style.outline_color)}\bord{style.outline * unit:.2f}"
                rf"{motion}{colors}}}{word.text}",
            )

    # Encoding -1 lets libass find the writing direction. Bold is part of the font name.
    return "\n".join(
        [
            "[Script Info]",
            "ScriptType: v4.00+",
            f"PlayResX: {size[0]}",
            f"PlayResY: {size[1]}",
            "ScaledBorderAndShadow: yes",
            "Kerning: yes",
            # Without this, libass uses the colors of old TVs: yellow becomes orange
            "YCbCr Matrix: TV.709",
            "WrapStyle: 2",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, "
            "BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
            "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            "Style: Word,Arial,90,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,"
            "100,100,0,0,1,0,0,5,0,0,0,-1",
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
            *events,
            "",
        ]
    )
