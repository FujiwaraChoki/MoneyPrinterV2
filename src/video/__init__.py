"""
Turns images, a voice and the spoken words into a finished Short with FFmpeg.

    render_short(
        [Scene("a.png", 0, 3.5), Scene("b.png", 3.5, 7)],
        "voice.wav",
        [Word(0.0, 0.4, "Hello"), Word(0.4, 0.9, "world")],
        "short.mp4",
        music_path="song.mp3",
        caption_style=CAPTION_PRESETS["bold"],
    )
"""

from .captions import CAPTION_PRESETS, CaptionStyle, Word
from .ffmpeg import RenderError
from .render import Scene, extract_thumbnail, render_short

__all__ = [
    "CAPTION_PRESETS",
    "CaptionStyle",
    "RenderError",
    "Scene",
    "Word",
    "extract_thumbnail",
    "render_short",
]
