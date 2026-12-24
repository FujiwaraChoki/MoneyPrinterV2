"""Renders a Short: Pillow moves the camera, FFmpeg does everything else in one pass."""

import os
import shutil
import tempfile

from dataclasses import dataclass
from typing import Callable

from PIL import features

from status import warning

from .audio import SAMPLE_RATE, get_audio_graph, prepare_music, prepare_voice
from .camera import Shot, draw_frames, get_scene_frames, load_image
from .captions import (
    CAPTION_PRESETS,
    CaptionStyle,
    Phrase,
    Word,
    get_ass_script,
    get_phrases,
    is_rtl,
)
from .ffmpeg import RenderError, has_filter, run_ffmpeg
from .overlay import CaptionOverlay

SIZE = (1080, 1920)
FPS = 30
COLORS = "colorspace=bt709:color_primaries=bt709:color_trc=bt709:range=tv"

# Two threads would double the time on a laptop, where the camera is the slowest part
MIN_CAMERA_THREADS = 4

# How much of the progress the preparation takes
PREPARATION = 0.08


@dataclass
class Scene:
    """
    An image and when it is shown.

    Attributes:
        image_path (str): Path to the image, of any size and shape
        start (float): When it appears, in seconds
        end (float): When it disappears, in seconds. It stays until the next scene starts,
            the last one until the voice ends.
    """

    image_path: str
    start: float
    end: float


def _prepare_shots(scenes: list[Scene], duration: float) -> list[Shot]:
    """
    Loads the images and calculates how long each one is shown.

    Args:
        scenes (list[Scene]): The scenes
        duration (float): Duration of the video in seconds

    Returns:
        shots (list[Shot]): The images in order

    Raises:
        RenderError: If no image can be used
    """
    usable = []
    for scene in sorted(scenes, key=lambda scene: scene.start):
        try:
            usable.append((scene.start, load_image(scene.image_path, SIZE)))
        except OSError as e:
            warning(f"Skipping unreadable image {scene.image_path}: {e}")
    if not usable:
        raise RenderError("There are no images to create a video from.")

    spans = get_scene_frames([start for start, _ in usable], duration, FPS)
    return [
        Shot(planes, start, end)
        for (_, planes), (start, end) in zip(usable, spans, strict=True)
        if end > start
    ]


def _can_use_libass(phrases: list[Phrase]) -> bool:
    """
    Decides whether libass or Pillow draws the captions. They look the same, but libass is
    not part of every FFmpeg build, and places a few Arabic words too far to the left. Pillow
    needs raqm for right-to-left text, which is missing on some Windows systems.

    Args:
        phrases (list[Phrase]): The phrases

    Returns:
        can_use_libass (bool): Whether to use libass
    """
    has_rtl = any(is_rtl(word.text) for phrase in phrases for word in phrase.words)
    return has_filter("ass") and not (has_rtl and features.check("raqm"))


def _prepare_libass(phrases: list[Phrase], style: CaptionStyle, folder: str) -> str:
    """
    Writes the files that libass needs.

    Args:
        phrases (list[Phrase]): The phrases
        style (CaptionStyle): The style
        folder (str): Working folder of FFmpeg, relative names need no escaping

    Returns:
        filter (str): The filter that draws the captions
    """
    # libass finds the fonts by name, so they are the only ones in this folder
    fonts_folder = os.path.join(folder, "fonts")
    os.makedirs(fonts_folder)
    paths = {word.font.path for phrase in phrases for word in phrase.words}
    for index, path in enumerate(sorted(paths)):
        extension = os.path.splitext(path)[1]
        shutil.copyfile(path, os.path.join(fonts_folder, f"{index}{extension}"))

    with open(os.path.join(folder, "captions.ass"), "w", encoding="utf-8") as file:
        file.write(get_ass_script(phrases, style, SIZE))
    return "ass=filename=captions.ass:fontsdir=fonts"


def render_short(
    scenes: list[Scene],
    voice_path: str,
    words: list[Word],
    output_path: str,
    music_path: str | None = None,
    caption_style: CaptionStyle | None = None,
    threads: int = 2,
    on_progress: Callable[[float], None] | None = None,
) -> str:
    """
    Renders a Short: moving images with crossfades, captions that follow the voice, and
    quiet music. The video is as long as the voice.

    Args:
        scenes (list[Scene]): The images and when they are shown
        voice_path (str): Path to the voice
        words (list[Word]): The spoken words for the captions, empty for none
        output_path (str): Path of the MP4 file. It only appears once it is complete.
        music_path (str | None): Path to a song, None for no music
        caption_style (CaptionStyle | None): Look of the captions, None for "bold"
        threads (int): Number of threads for the encoder. The camera uses as many, but
            at least MIN_CAMERA_THREADS if there are enough processor cores.
        on_progress (Callable[[float], None] | None): Called with the progress from 0 to 1

    Returns:
        path (str): The output path

    Raises:
        RenderError: If the video cannot be rendered
    """
    # FFmpeg runs in another folder
    output_path = os.path.abspath(output_path)
    voice_path = os.path.abspath(voice_path)
    style = caption_style or CAPTION_PRESETS["bold"]
    threads = max(1, int(threads))
    camera_threads = max(threads, min(MIN_CAMERA_THREADS, os.cpu_count() or 1))

    def report(fraction: float) -> None:
        if on_progress:
            on_progress(fraction)

    report(0.0)
    voice, duration = prepare_voice(voice_path)
    report(PREPARATION / 4)

    music = None
    if music_path:
        music_path = os.path.abspath(music_path)
        try:
            music = prepare_music(music_path, duration)
        except RenderError as e:
            warning(f"Continuing without music. {e}")

    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    partial_path = f"{os.path.splitext(output_path)[0]}.part.mp4"

    shots = _prepare_shots(scenes, duration)
    frames = shots[-1].end
    report(PREPARATION * 3 / 4)

    with tempfile.TemporaryDirectory(prefix="mpv2-render-") as folder:
        phrases = get_phrases(words, style, SIZE, duration)
        video_filters = ["setsar=1", f"setparams={COLORS}"]
        overlay = {}
        if phrases and _can_use_libass(phrases):
            video_filters.append(_prepare_libass(phrases, style, folder))
        elif phrases:
            overlay["get_captions"] = CaptionOverlay(phrases, style, SIZE, FPS).get_captions

        music_input = ["-stream_loop", "-1", "-i", music_path] if music else []
        graph = f"[0:v]{','.join(video_filters)}[video];{get_audio_graph(voice, music, 1, 2)}"
        report(PREPARATION)

        def on_frame(frame: int) -> None:
            # The file is only complete after the last report
            report(PREPARATION + (0.99 - PREPARATION) * min(frame / frames, 1))

        try:
            run_ffmpeg(
                [
                    "-f", "rawvideo", "-pixel_format", "yuv420p",
                    "-video_size", f"{SIZE[0]}x{SIZE[1]}", "-framerate", str(FPS),
                    "-i", "pipe:0",
                    "-i", voice_path, *music_input,
                    "-filter_complex", graph,
                    "-map", "[video]", "-map", "[audio]",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                    # The preset would make slow camera moves jump by half a pixel
                    "-subq", "4",
                    "-profile:v", "high", "-pix_fmt", "yuv420p", "-g", str(2 * FPS),
                    "-threads", str(threads),
                    "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                    "-color_range", "tv",
                    "-c:a", "aac", "-b:a", "192k", "-ar", str(SAMPLE_RATE),
                    # Players can start before the whole file is loaded
                    "-movflags", "+faststart", "-f", "mp4", partial_path,
                ],
                "render the video",
                cwd=folder,
                on_frame=on_frame,
                feed=draw_frames(shots, SIZE, FPS, camera_threads, **overlay),
            )
            os.replace(partial_path, output_path)
        finally:
            if os.path.exists(partial_path):
                os.remove(partial_path)

    report(1.0)
    return output_path


def extract_thumbnail(video_path: str, output_path: str, at: float = 0.5) -> str:
    """
    Saves a frame of a video as an image.

    Args:
        video_path (str): Path to the video
        output_path (str): Path of the image, e.g. a .jpg file
        at (float): Position in the video, 0 is the start and 1 the end

    Returns:
        path (str): The output path

    Raises:
        RenderError: If there is no frame to save
    """
    output_path = os.path.abspath(output_path)
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    action = f"create a thumbnail of {video_path}"

    # Copying the video stream without decoding it is enough to find out its length
    progress, _ = run_ffmpeg(
        ["-i", video_path, "-map", "0:v:0", "-c", "copy", "-f", "null", "-"], action
    )
    try:
        duration = int(progress["out_time_us"]) / 1_000_000
    except (KeyError, ValueError):
        duration = 0.0

    # There is no frame at the very end
    position = max(0.0, min(max(at, 0.0), 1.0) * duration - 0.1)
    run_ffmpeg(
        ["-ss", f"{position:.3f}", "-i", video_path, "-map", "0:v:0", "-frames:v", "1",
         "-update", "1", "-q:v", "2", output_path],
        action,
    )
    if not os.path.isfile(output_path):
        raise RenderError(f"Could not {action}: there is no picture at {position:.1f} seconds")
    return output_path
