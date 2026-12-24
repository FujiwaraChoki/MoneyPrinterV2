"""
Slow camera moves over still images, with crossfades in between.

Pillow draws the frames, because it can cut out a part of an image that starts and ends
between two pixels. FFmpeg has two filters for this: zoompan jumps from pixel to pixel, which
is visible as jitter, and perspective takes four times as long.
"""

import math

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import pairwise
from typing import Callable, Generator

import numpy as np

from PIL import Image, ImageOps

# Where the camera starts and ends: zoom, and the position of the visible part in the
# image (0 is left or top, 1 is right or bottom). The order alternates between zooms and
# pans, so that neighbouring scenes never move the same way.
MOVES = [
    ((1.00, 0.5, 0.5), (1.14, 0.5, 0.45)),  # push in
    ((1.13, 0.0, 0.5), (1.13, 1.0, 0.5)),  # pan right
    ((1.15, 0.5, 0.4), (1.00, 0.5, 0.5)),  # pull out
    ((1.12, 0.5, 1.0), (1.12, 0.5, 0.0)),  # tilt up
    ((1.02, 0.2, 0.3), (1.16, 0.8, 0.5)),  # push in to the right
    ((1.13, 1.0, 0.4), (1.13, 0.0, 0.6)),  # pan left
    ((1.16, 0.2, 0.6), (1.02, 0.8, 0.5)),  # pull out to the right
    ((1.12, 0.4, 0.0), (1.12, 0.6, 1.0)),  # tilt down
]
MAX_ZOOM = 1.16

# Seconds that a whole move takes. Shorter scenes only get a part of it, in longer ones
# the camera turns around, so the speed is always about the same.
MOVE_DURATION = 5.0
MAX_MOVE_DURATION = 9.0

# Crossfade between two images. Scenes that are too short for it are cut.
FADE_FRAMES = 8
MIN_FADE_FRAMES = 4

# Behind transparent images
BACKGROUND = (16, 16, 20)

# BT.709 with limited range, like every HD video
RGB_TO_YUV = np.array(
    [
        [0.182586, 0.614231, 0.062007],
        [-0.100644, -0.338572, 0.439216],
        [0.439216, -0.398942, -0.040274],
    ],
    dtype=np.float32,
)


def to_yuv(image: Image.Image) -> tuple[Image.Image, Image.Image, Image.Image]:
    """
    Converts an image to brightness and colors as they are stored in a video. The colors
    have half the resolution.

    Args:
        image (Image.Image): The image, transparency is ignored

    Returns:
        planes (tuple[Image.Image, Image.Image, Image.Image]): Y, U and V
    """
    half = image.resize(
        ((image.width + 1) // 2, (image.height + 1) // 2), Image.Resampling.BOX
    )

    def convert(source: Image.Image, row: int, offset: int) -> Image.Image:
        pixels = np.asarray(source.convert("RGB"), dtype=np.float32) @ RGB_TO_YUV[row]
        return Image.fromarray((pixels + offset + 0.5).astype(np.uint8))

    return convert(image, 0, 16), convert(half, 1, 128), convert(half, 2, 128)


def load_image(image_path: str, size: tuple[int, int]) -> tuple:
    """
    Loads an image for the camera.

    Args:
        image_path (str): Path to the image
        size (tuple[int, int]): Width and height of the video

    Returns:
        planes (tuple): See to_yuv()

    Raises:
        OSError: If the image cannot be read
    """
    try:
        with Image.open(image_path) as opened:
            # Photos of phones are often stored sideways
            image = ImageOps.exif_transpose(opened)
            if image.has_transparency_data:
                image = image.convert("RGBA")
                background = Image.new("RGBA", image.size, BACKGROUND)
                image = Image.alpha_composite(background, image)
            image = image.convert("RGB")
    except (ValueError, SyntaxError, Image.DecompressionBombError) as e:
        raise OSError(str(e)) from e

    # More pixels than the largest zoom needs only cost time
    scale = max(size[0] / image.width, size[1] / image.height) * MAX_ZOOM
    if scale < 1:
        smaller = (math.ceil(image.width * scale), math.ceil(image.height * scale))
        image = image.resize(smaller, Image.Resampling.LANCZOS)
    return to_yuv(image)


def get_window(index: int, frame: int, frames: int, fps: int) -> tuple:
    """
    Calculates which part of an image the camera sees.

    Args:
        index (int): Number of the scene, decides how the camera moves
        frame (int): Number of the frame in the scene
        frames (int): Number of frames of the scene
        fps (int): Frames per second

    Returns:
        window (tuple): The left, top, right and bottom edge from 0 to 1
    """
    seconds = frames / fps
    progress = frame / max(frames - 1, 1)
    if seconds > MAX_MOVE_DURATION:
        turns = round(seconds / MOVE_DURATION)
        progress = (1 - math.cos(math.pi * turns * progress)) / 2
    elif seconds < MOVE_DURATION:
        progress = 0.5 + (progress - 0.5) * seconds / MOVE_DURATION

    edges = []
    for zoom, x, y in MOVES[index % len(MOVES)]:
        length = 1 / zoom
        left, top = (1 - length) * x, (1 - length) * y
        edges.append((left, top, left + length, top + length))
    return tuple(a + (b - a) * progress for a, b in zip(*edges, strict=True))


def _cut_out(plane: Image.Image, window: tuple, size: tuple[int, int]) -> Image.Image:
    """
    Scales a part of an image to the size of the video. Images of another shape are cropped.

    Args:
        plane (Image.Image): The image
        window (tuple): The part, from get_window()
        size (tuple[int, int]): Width and height of the result

    Returns:
        picture (Image.Image): The result
    """
    scale = min(plane.width / size[0], plane.height / size[1])
    width, height = size[0] * scale, size[1] * scale
    left, top = (plane.width - width) / 2, (plane.height - height) / 2
    box = (
        max(left + window[0] * width, 0),
        max(top + window[1] * height, 0),
        min(left + window[2] * width, plane.width),
        min(top + window[3] * height, plane.height),
    )
    return plane.resize(size, Image.Resampling.BICUBIC, box)


@dataclass(frozen=True)
class Shot:
    """
    An image in the video.

    Attributes:
        planes (tuple): The image, from load_image()
        start (int): The first frame
        end (int): The frame after the last one
    """

    planes: tuple
    start: int
    end: int


def get_scene_frames(starts: list[float], duration: float, fps: int) -> list[tuple[int, int]]:
    """
    Distributes all frames of the video to the scenes.

    Args:
        starts (list[float]): When every scene starts, in seconds, in ascending order
        duration (float): Length of the video in seconds
        fps (int): Frames per second

    Returns:
        spans (list[tuple[int, int]]): First frame and the frame after the last one of every
            scene. There are no gaps. Scenes without a single frame have the same number twice.
    """
    total = max(1, math.ceil(round(duration * fps, 3)))
    edges = [0]
    for start in starts[1:]:
        edges.append(min(max(round(start * fps), 0), total))
    edges.append(total)
    return list(pairwise(edges))


def _get_layers(shots: list[Shot], fades: list[int], frame: int) -> list[tuple]:
    """
    Finds the images that are visible in a frame.

    Args:
        shots (list[Shot]): All images of the video
        fades (list[int]): Length of the crossfade after every image but the last one
        frame (int): Number of the frame

    Returns:
        layers (list[tuple]): Number of the image, number of the frame in it, its number of
            frames, and its opacity over the one before. One layer, or two in a crossfade.
    """
    layers = []
    for index, shot in enumerate(shots):
        # A crossfade is centered on the cut, both images are shown a bit longer for it
        before = fades[index - 1] if index else 0
        after = fades[index] if index < len(fades) else 0
        start, end = shot.start - before // 2, shot.end + after // 2
        if start <= frame < end:
            opacity = min((frame - start + 1) / (before + 1), 1.0)
            layers.append((index, frame - start, end - start, opacity))
    return layers


def draw_frames(
    shots: list[Shot],
    size: tuple[int, int],
    fps: int,
    threads: int,
    get_captions: Callable[[int], tuple | None] = lambda frame: None,
) -> Generator[bytes, None, None]:
    """
    Draws all frames of the video.

    Args:
        shots (list[Shot]): The images, without gaps in between
        size (tuple[int, int]): Width and height of the video
        fps (int): Frames per second
        threads (int): Number of threads
        get_captions (Callable[[int], tuple | None]): Returns the captions of a frame as
            planes, opacity for the brightness and for the colors, and the upper edge.
            It is never called by two threads at once.

    Returns:
        frames (Generator[bytes, None, None]): The frames in the format yuv420p
    """
    fades = []
    for shot, following in pairwise(shots):
        shorter = min(shot.end - shot.start, following.end - following.start)
        length = min(FADE_FRAMES, shorter // 3) // 2 * 2
        fades.append(length if length >= MIN_FADE_FRAMES else 0)
    half = (size[0] // 2, size[1] // 2)

    def draw(frame: int, captions: tuple | None) -> bytes:
        pictures = None
        for index, position, frames, opacity in _get_layers(shots, fades, frame):
            window = get_window(index, position, frames, fps)
            layer = [
                _cut_out(plane, window, plane_size)
                for plane, plane_size in zip(shots[index].planes, (size, half, half), strict=True)
            ]
            if pictures:
                layer = [
                    Image.blend(a, b, opacity) for a, b in zip(pictures, layer, strict=True)
                ]
            pictures = layer

        if captions:
            planes, opacity, half_opacity, top = captions
            pictures[0].paste(planes[0], (0, top), opacity)
            pictures[1].paste(planes[1], (0, top // 2), half_opacity)
            pictures[2].paste(planes[2], (0, top // 2), half_opacity)
        return b"".join(picture.tobytes() for picture in pictures)

    # Pillow lets other threads run while it scales. Only a few frames wait in memory.
    pending: deque = deque()
    executor = ThreadPoolExecutor(threads, thread_name_prefix="camera")
    try:
        for frame in range(shots[-1].end):
            pending.append(executor.submit(draw, frame, get_captions(frame)))
            if len(pending) > 2 * threads:
                yield pending.popleft().result()
        while pending:
            yield pending.popleft().result()
    finally:
        executor.shutdown(cancel_futures=True)
