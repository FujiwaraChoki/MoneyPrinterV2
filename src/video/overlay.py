"""Draws the captions with Pillow, for FFmpeg builds without libass."""

import math

from functools import lru_cache
from itertools import pairwise
from PIL import Image, ImageColor, ImageDraw, ImageFilter, features

from .camera import to_yuv
from .captions import (
    ENTER_DURATION,
    HIGHLIGHT_DURATION,
    CaptionStyle,
    Phrase,
    PlacedWord,
    get_box,
    get_box_radius,
    is_rtl,
)


class CaptionOverlay:
    """
    The captions as transparent pictures. Only the part of the screen that has captions is
    drawn.
    """

    def __init__(
        self, phrases: list[Phrase], style: CaptionStyle, size: tuple[int, int], fps: int
    ) -> None:
        """
        Args:
            phrases (list[Phrase]): The phrases
            style (CaptionStyle): The style
            size (tuple[int, int]): Width and height of the video
            fps (int): Frames per second
        """
        self.phrases = phrases
        self.style = style
        self.fps = fps
        self.unit = size[0] / 1080
        # Outline, blur of the shadow and the pop reach over the letters
        self.margin = math.ceil((style.outline + 32) * self.unit)

        words = [(phrase, word) for phrase in phrases for word in phrase.words]
        edge = self.margin + 0.2 * max(word.size for _, word in words)
        top = min(word.baseline + phrase.top for phrase, word in words) - edge
        bottom = max(word.baseline + phrase.bottom for phrase, word in words) + edge
        # H.264 stores the colors of 2x2 pixels together
        self.top = max(0, math.floor(top / 2) * 2)
        self.size = (size[0], min(size[1], math.ceil(bottom / 2) * 2) - self.top)
        self._draw_word = lru_cache(maxsize=128)(self._draw_word_uncached)
        self._draw_planes = lru_cache(maxsize=32)(self._draw_planes_uncached)
        self._index = 0

    def _get_color(self, mix: float) -> tuple:
        """
        Mixes the color of the text with the highlight.

        Args:
            mix (float): 0 for the normal color, 1 for the highlight

        Returns:
            color (tuple): Red, green and blue
        """
        normal = ImageColor.getrgb(self.style.color)
        highlight = ImageColor.getrgb(self.style.highlight)
        return tuple(round(a + (b - a) * mix) for a, b in zip(normal, highlight, strict=True))

    def _draw_word_uncached(self, word: PlacedWord, mix: float, is_shadow: bool) -> Image.Image:
        """
        Draws a word in its normal size.

        Args:
            word (PlacedWord): The word
            mix (float): 0 for the normal color, 1 for the highlight
            is_shadow (bool): Whether to draw the soft shadow instead of the word

        Returns:
            picture (Image.Image): The word, the center of the baseline is the center of it
        """
        font = word.font.load(word.size)
        left, top, right, bottom = font.getbbox(word.text, anchor="ms")
        half_width = math.ceil(max(-left, right)) + self.margin
        half_height = math.ceil(max(-top, bottom)) + self.margin
        center = (half_width, half_height)
        picture_size = (2 * half_width, 2 * half_height)

        text = word.text
        if not features.check("raqm"):
            # Without raqm, Pillow draws right-to-left text in the wrong order
            text = _reverse_rtl(text)

        if is_shadow:
            shape = Image.new("L", picture_size, 0)
            ImageDraw.Draw(shape).text(
                center, text, font=font, fill=255, anchor="ms",
                stroke_width=round((self.style.outline + 3) * self.unit),
            )
            shape = shape.filter(ImageFilter.GaussianBlur(9 * self.unit))
            picture = Image.new("RGBA", picture_size, (0, 0, 0, 0))
            picture.putalpha(shape.point(lambda value: round(value * self.style.shadow)))
            return picture

        # The transparent part has the color of the outline, so that no edge shines through
        outline = ImageColor.getrgb(self.style.outline_color)
        picture = Image.new("RGBA", picture_size, (*outline, 0))
        ImageDraw.Draw(picture).text(
            center, text, font=font, fill=self._get_color(mix), anchor="ms",
            stroke_width=round(self.style.outline * self.unit), stroke_fill=outline,
        )
        return picture

    def _paste(
        self, canvas: Image.Image, picture: Image.Image, x: float, y: float, scale: float
    ) -> None:
        """
        Draws a picture onto a frame.

        Args:
            canvas (Image.Image): The frame
            picture (Image.Image): The picture
            x (float): Horizontal center
            y (float): Vertical center in the video
            scale (float): Size, 1 is the original
        """
        if scale != 1:
            size = (round(picture.width * scale / 2) * 2, round(picture.height * scale / 2) * 2)
            picture = picture.resize(size, Image.Resampling.BICUBIC)
        left = round(x - picture.width / 2)
        top = round(y - self.top - picture.height / 2)
        # alpha_composite() does not accept negative positions
        source = (max(0, -left), max(0, -top))
        if source[0] < picture.width and source[1] < picture.height:
            canvas.alpha_composite(picture, (max(0, left), max(0, top)), source)

    def _draw_box(self, canvas: Image.Image, phrase: Phrase, word: PlacedWord, scale: float) -> None:
        """
        Draws the box behind the spoken word.

        Args:
            canvas (Image.Image): The frame
            phrase (Phrase): The phrase
            word (PlacedWord): The word
            scale (float): Size, 1 is the original
        """
        width, height, center = get_box(phrase, word)
        # Pillow does not smooth edges, so it is drawn larger
        picture = Image.new("L", (round(width * 4), round(height * 4)), 0)
        ImageDraw.Draw(picture).rounded_rectangle(
            (0, 0, picture.width - 1, picture.height - 1), get_box_radius(height) * 4, fill=255
        )
        size = (round(width * scale), round(height * scale))
        box = Image.new("RGBA", size, ImageColor.getrgb(self.style.box))
        box.putalpha(picture.resize(size, Image.Resampling.LANCZOS))
        self._paste(canvas, box, word.x, center, 1)

    def _draw_phrase(self, phrase: Phrase, state: tuple) -> Image.Image:
        """
        Draws a phrase.

        Args:
            phrase (Phrase): The phrase that is visible
            state (tuple): _get_state() of every word

        Returns:
            picture (Image.Image): The part of the screen with captions
        """
        canvas = Image.new("RGBA", self.size, (0, 0, 0, 0))
        words = list(zip(phrase.words, state, strict=True))
        if self.style.shadow > 0:
            for word, (scale, _, _, x, baseline) in words:
                shadow = self._draw_word(word, 0, True)
                self._paste(canvas, shadow, x, baseline + 5 * self.unit, scale)
        for word, (_, _, box_scale, _, _) in words:
            if box_scale:
                self._draw_box(canvas, phrase, word, box_scale)
        # The spoken word is in front of its neighbours
        for word, (scale, mix, _, x, baseline) in sorted(words, key=lambda entry: entry[1][1]):
            # The letters grow around their middle, not around the baseline
            middle = (phrase.top + phrase.bottom) / 2
            y = baseline + middle * (1 - scale)
            self._paste(canvas, self._draw_word(word, mix, False), x, y, scale)
        return canvas

    def _draw_planes_uncached(self, index: int, state: tuple) -> tuple:
        """
        Draws a phrase in the format of the video.

        Args:
            index (int): Number of the phrase
            state (tuple): _get_state() of every word

        Returns:
            captions (tuple): Planes, opacity of the brightness and of the colors, upper edge
        """
        picture = self._draw_phrase(self.phrases[index], state)
        half = picture.resize(
            (picture.width // 2, picture.height // 2), Image.Resampling.BOX
        )
        return to_yuv(picture), picture.getchannel("A"), half.getchannel("A"), self.top

    def _get_state(self, phrase: Phrase, word: PlacedWord, time: float) -> tuple:
        """
        Calculates how a word looks at a time.

        Args:
            phrase (Phrase): The phrase
            word (PlacedWord): The word
            time (float): The time in seconds

        Returns:
            state (tuple): Scale, highlight, scale of the box (0 for none), horizontal center
                and baseline
        """
        _, scale, mix = word.keys[-1]
        for (start, a, mix_a), (end, b, mix_b) in pairwise(word.keys):
            if time < end:
                part = min(max((time - start) / (end - start), 0), 1) if end > start else 1
                scale, mix = a + (b - a) * part, mix_a + (mix_b - mix_a) * part
                break

        box_scale = 0.0
        if self.style.box and word.on <= time < word.off:
            box_scale = 0.88 + 0.12 * min((time - word.on) / HIGHLIGHT_DURATION, 1)
        
        entered = min((time - phrase.start) / ENTER_DURATION, 1)
        x = word.enter_x + (word.x - word.enter_x) * entered
        baseline = word.enter_baseline + (word.baseline - word.enter_baseline) * entered
        return round(scale, 2), round(mix * 4) / 4, round(box_scale, 2), x, baseline

    def get_captions(self, frame: int) -> tuple | None:
        """
        Draws the captions of a frame. The frames have to be requested in order.

        Args:
            frame (int): Number of the frame

        Returns:
            captions (tuple | None): See draw_frames(), None if there are none
        """
        time = frame / self.fps
        while self._index < len(self.phrases) and self.phrases[self._index].end <= time:
            self._index += 1
        if self._index == len(self.phrases) or time < self.phrases[self._index].start:
            return None

        phrase = self.phrases[self._index]
        state = tuple(self._get_state(phrase, word, time) for word in phrase.words)
        return self._draw_planes(self._index, state)


def _reverse_rtl(text: str) -> str:
    """
    Reverses a word that is written from right to left.

    Args:
        text (str): The word

    Returns:
        text (str): The word in the order in which it is drawn
    """
    return text[::-1] if is_rtl(text) else text
