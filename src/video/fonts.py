"""Finds fonts that have all letters of the captions."""

import os
import struct
import unicodedata

from dataclasses import dataclass
from functools import cached_property, lru_cache

from PIL import ImageFont

from config import ROOT_DIR, ConfigError, get_font, get_fonts_dir
from status import warning

from .ffmpeg import RenderError

BUNDLED_FONT = os.path.join(ROOT_DIR, "fonts", "bold_font.ttf")

# Looked up in the font folders of the system if the configured font lacks a letter.
# Pillow searches them by file name. The number is the index of the font in the file.
FALLBACK_FONTS = [
    # Latin, Greek, Cyrillic. The ones of Windows and macOS also have Arabic and Hebrew.
    ("NotoSans-Bold.ttf", 0),
    ("DejaVuSans-Bold.ttf", 0),
    ("LiberationSans-Bold.ttf", 0),
    ("arialbd.ttf", 0),
    ("Arial Bold.ttf", 0),
    # Arabic, Hebrew
    ("NotoSansArabic-Bold.ttf", 0),
    ("NotoSansHebrew-Bold.ttf", 0),
    # Chinese, Japanese, Korean
    ("NotoSansCJK-Bold.ttc", 0),
    ("YuGothB.ttc", 0),
    ("msyhbd.ttc", 0),
    ("malgunbd.ttf", 0),
    ("Hiragino Sans GB.ttc", 0),
    ("AppleSDGothicNeo.ttc", 0),
    # India and Southeast Asia
    *(
        (f"NotoSans{script}-Bold.ttf", 0)
        for script in (
            "Devanagari", "Bengali", "Tamil", "Telugu", "Gujarati", "Gurmukhi", "Kannada",
            "Malayalam", "Sinhala", "Thai", "Lao", "Khmer", "Myanmar", "Georgian", "Armenian",
            "Ethiopic",
        )
    ),
    ("NirmalaB.ttf", 0),
    ("Nirmala.ttc", 1),
    ("LeelaUIb.ttf", 0),
    ("Arial Unicode.ttf", 0),
]

# Han characters look different in every country. Index in NotoSansCJK-Bold.ttc.
NOTO_CJK_JAPANESE, NOTO_CJK_KOREAN, NOTO_CJK_CHINESE = 0, 1, 2


@dataclass(frozen=True)
class Font:
    """
    A font file.

    Attributes:
        path (str): Path to the file
        index (int): Which font of the file, for collections
    """

    path: str
    index: int = 0

    def load(self, size: float) -> ImageFont.FreeTypeFont:
        """
        Loads the font.

        Args:
            size (float): Size in pixels

        Returns:
            font (ImageFont.FreeTypeFont): The font
        """
        return _load(self.path, self.index, size)

    @cached_property
    def _tables(self) -> dict[str, bytes]:
        """
        Reads the tables that Pillow gives no access to.

        Returns:
            tables (dict[str, bytes]): The content of the tables by name
        """
        with open(self.path, "rb") as file:
            data = file.read()

        start = 0
        if data[:4] == b"ttcf":
            start = struct.unpack_from(">I", data, 12 + 4 * self.index)[0]
        tables = {}
        for entry in range(struct.unpack_from(">H", data, start + 4)[0]):
            tag, _, offset, length = struct.unpack_from(">4sIII", data, start + 12 + 16 * entry)
            if tag in (b"head", b"OS/2", b"hhea", b"name", b"CFF "):
                tables[tag.decode()] = data[offset : offset + length]
        return tables

    @cached_property
    def line_metrics(self) -> tuple[float, float]:
        """
        Height above and depth below the baseline, relative to the font size. libass uses
        the values that Windows uses, and scales fonts so that their sum is the font size.

        Returns:
            metrics (tuple[float, float]): Ascent and descent, both positive
        """
        units = struct.unpack_from(">H", self._tables["head"], 18)[0]
        ascent, descent = struct.unpack_from(">HH", self._tables.get("OS/2", b"\0" * 78), 74)
        if ascent + descent == 0:
            ascent, descent = struct.unpack_from(">hh", self._tables["hhea"], 4)
        return ascent / units, abs(descent) / units

    @cached_property
    def full_name(self) -> str:
        """
        The name that identifies the font together with its weight, e.g. "Noto Sans Bold".
        libass compares the PostScript name for fonts with PostScript outlines, and the
        full name for others.

        Returns:
            name (str): The name
        """
        wanted_id = 6 if "CFF " in self._tables else 4
        table = self._tables.get("name", b"")
        if table:
            count, strings = struct.unpack_from(">HH", table, 2)
            for entry in range(count):
                platform, _, _, name_id, length, offset = struct.unpack_from(
                    ">6H", table, 6 + 12 * entry
                )
                if platform == 3 and name_id == wanted_id:
                    raw = table[strings + offset : strings + offset + length]
                    return raw.decode("utf-16-be", "replace")
        return self.load(40).getname()[0]

    def get_missing(self, text: str) -> set[str]:
        """
        Finds the characters that the font cannot show.

        Args:
            text (str): The text

        Returns:
            missing (set[str]): The missing characters
        """
        # U+FFFF is never a character, so it shows what the font draws instead
        placeholder = _draw(self, "\uffff")
        return {
            character
            for character in set(text)
            # Joiners and direction marks are never visible
            if not character.isspace()
            and unicodedata.category(character) not in ("Cf", "Mn")
            and _draw(self, character) == placeholder
        }


@lru_cache(maxsize=256)
def _load(path: str, index: int, size: float) -> ImageFont.FreeTypeFont:
    """
    Loads a font once per size.

    Args:
        path (str): Path to the file
        index (int): Which font of the file
        size (float): Size in pixels

    Returns:
        font (ImageFont.FreeTypeFont): The font
    """
    return ImageFont.truetype(path, size, index=index)


@lru_cache(maxsize=4096)
def _draw(font: Font, character: str) -> tuple:
    """
    Draws a character to compare it with others.

    Args:
        font (Font): The font
        character (str): The character

    Returns:
        picture (tuple): Size and pixels
    """
    mask = font.load(40).getmask(character)
    return mask.size, bytes(mask)


def _find_configured_font(path: str | None) -> str:
    """
    Finds the font of the caption style.

    Args:
        path (str | None): Path to a font, None for the one in config.json

    Returns:
        path (str): Path to a font
    """
    if path:
        return path
    try:
        return os.path.join(get_fonts_dir(), get_font())
    except ConfigError:
        return BUNDLED_FONT


def find_font(text: str, path: str | None = None) -> Font:
    """
    Finds a font that has all characters of a text. The configured font is preferred, but
    display fonts often have no accents or other scripts, and the characters would be
    missing in the video.

    Args:
        text (str): The text to show
        path (str | None): Path to the preferred font, None for the one in config.json

    Returns:
        font (Font): The first font with all characters, or the one that lacks the fewest

    Raises:
        RenderError: If there is no font at all
    """
    configured = _find_configured_font(path)
    has_kana = any("\u3040" <= character <= "\u30ff" for character in text)
    has_hangul = any("\uac00" <= character <= "\ud7a3" for character in text)

    candidates = []
    for name, index in [(configured, 0), (BUNDLED_FONT, 0), *FALLBACK_FONTS]:
        if name == "NotoSansCJK-Bold.ttc":
            index = (
                NOTO_CJK_JAPANESE if has_kana
                else NOTO_CJK_KOREAN if has_hangul
                else NOTO_CJK_CHINESE
            )
        try:
            # Pillow returns the path that it found
            font = Font(str(ImageFont.truetype(name, 40, index=index).path), index)
            missing = font.get_missing(text)
        except OSError:
            if name == configured:
                warning(f"Could not load the font {configured}. Trying another one.")
            continue

        if not missing:
            return font
        candidates.append((len(missing), len(candidates), font))

    if not candidates:
        raise RenderError("No usable font found, check 'font' in config.json.")

    return min(candidates)[2]
