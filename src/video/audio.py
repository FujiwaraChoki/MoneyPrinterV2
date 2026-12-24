"""Loudness of the voice and the music."""

import re

from .ffmpeg import RenderError, run_ffmpeg

SAMPLE_RATE = 48000

# What YouTube plays back without turning it down
VOICE_LUFS = -14.0
LOUDNESS_TOLERANCE = 0.3
# Without the voice. While somebody speaks, the music is about 8 dB lower.
MUSIC_LUFS = -27.0
MUSIC_FADE_IN = 0.4
MUSIC_FADE_OUT = 2.0
# Longer songs are not measured completely
MUSIC_MEASURED_SECONDS = 90

# EBU R 128 reports this for silence
SILENCE_LUFS = -69.0
MAX_GAIN = 40.0

FORMAT = f"aresample={SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo"
# 0.79 is -2 dB: leaves room for the peaks between the samples and those that AAC adds
LIMITER = "alimiter=limit=0.79:attack=4:release=60:level=0"


def measure_audio(path: str, filters: str, limit: float | None = None) -> tuple[float, float]:
    """
    Decodes a sound file and measures it.

    Args:
        path (str): Path to the sound file
        filters (str): Filters to apply before the measurement
        limit (float | None): Seconds to measure, None for everything

    Returns:
        loudness (float): The integrated loudness in LUFS
        duration (float): The exact duration in seconds, not what the file header claims

    Raises:
        RenderError: If the file has no sound that can be decoded
    """
    length = [] if limit is None else ["-t", str(limit)]
    progress, log = run_ffmpeg(
        [*length, "-i", path, "-map", "0:a:0",
         "-af", f"{filters},ebur128=framelog=verbose", "-f", "null", "-"],
        f"read the sound of {path}",
    )

    loudness = re.findall(r"\bI:\s+(-?[\d.]+|-?inf|nan) LUFS", log)
    try:
        duration = int(progress["out_time_us"]) / 1_000_000
    except (KeyError, ValueError):
        duration = 0.0
    if not loudness or duration <= 0:
        raise RenderError(f"There is no sound in {path}")

    value = float(loudness[-1])
    return (value if value > SILENCE_LUFS else float("-inf")), duration


def _get_gain(loudness: float, target: float) -> float:
    """
    Calculates how much louder a sound has to be.

    Args:
        loudness (float): The measured loudness in LUFS
        target (float): The wanted loudness in LUFS

    Returns:
        gain (float): The gain in dB, 0 for silence
    """
    if loudness == float("-inf"):
        return 0.0
    return min(target - loudness, MAX_GAIN)


def prepare_voice(voice_path: str) -> tuple[str, float]:
    """
    Finds the filters that bring the voice to VOICE_LUFS. The limiter makes a voice with
    loud peaks quieter, so the result is measured and corrected.

    Args:
        voice_path (str): Path to the voice

    Returns:
        filters (str): The filters for the voice
        duration (float): The exact duration in seconds
    """
    loudness, duration = measure_audio(voice_path, FORMAT)

    # Rumble uses up headroom. The compressor evens out loud and quiet words.
    base = (
        f"{FORMAT},highpass=f=70,volume={_get_gain(loudness, -20.0):.2f}dB,"
        "acompressor=threshold=-22dB:ratio=2.5:attack=8:release=150"
    )
    gain = VOICE_LUFS + 20.0
    for _ in range(4):
        filters = f"{base},volume={gain:.2f}dB,{LIMITER}"
        loudness, _ = measure_audio(voice_path, filters)
        correction = _get_gain(loudness, VOICE_LUFS)
        if abs(correction) <= LOUDNESS_TOLERANCE:
            break
        gain = min(gain + correction, MAX_GAIN)

    return filters, duration


def prepare_music(music_path: str, duration: float) -> str:
    """
    Finds the filters that turn a song into quiet background music.

    Args:
        music_path (str): Path to the song
        duration (float): Duration of the video in seconds

    Returns:
        filters (str): The filters for the song

    Raises:
        RenderError: If the song cannot be decoded
    """
    loudness, _ = measure_audio(music_path, FORMAT, min(duration, MUSIC_MEASURED_SECONDS))
    fade_out = min(MUSIC_FADE_OUT, duration / 3)
    return (
        f"{FORMAT},volume={_get_gain(loudness, MUSIC_LUFS):.2f}dB,"
        f"atrim=0:{duration:.6f},afade=t=in:d={min(MUSIC_FADE_IN, duration / 3):.3f},"
        f"afade=t=out:st={duration - fade_out:.3f}:d={fade_out:.3f}"
    )


def get_audio_graph(voice: str, music: str | None, voice_input: int, music_input: int) -> str:
    """
    Creates the part of the filter graph that mixes the sound to [audio].

    Args:
        voice (str): Filters for the voice, from prepare_voice()
        music (str | None): Filters for the music, from prepare_music()
        voice_input (int): Number of the FFmpeg input with the voice
        music_input (int): Number of the FFmpeg input with the music

    Returns:
        graph (str): The part of the graph
    """
    if music is None:
        return f"[{voice_input}:a:0]{voice}[audio]"

    return (
        f"[{voice_input}:a:0]{voice},asplit[voice][key];"
        f"[{music_input}:a:0]{music}[music];"
        # The voice pushes the music down
        "[music][key]sidechaincompress=threshold=0.03:ratio=2.2:attack=25:release=450[bed];"
        f"[voice][bed]amix=inputs=2:duration=first:normalize=0,{LIMITER}[audio]"
    )
