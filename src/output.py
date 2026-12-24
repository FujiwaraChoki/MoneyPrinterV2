import os
import re
import shutil

from datetime import datetime

from config import ROOT_DIR


def get_output_dir() -> str:
    """
    Gets the folder finished videos are kept in.

    Returns:
        path (str): The path to the output folder
    """
    return os.path.join(ROOT_DIR, "output")


def save_video(video_path: str, title: str = "") -> str:
    """
    Moves a finished video out of the temporary `.mp` folder, which is emptied
    before the next video, into the output folder.

    Args:
        video_path (str): Path to the generated video
        title (str): Title of the video, used for the file name

    Returns:
        path (str): The new path of the video
    """
    output_dir = get_output_dir()
    os.makedirs(output_dir, exist_ok=True)

    slug = re.sub(r"[\W_]+", "-", title).strip("-")[:50].rstrip("-") or "short"
    name = f"{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}_{slug}"
    extension = os.path.splitext(video_path)[1]

    saved_path = os.path.join(output_dir, name + extension)
    copy_number = 2
    while os.path.exists(saved_path):
        saved_path = os.path.join(output_dir, f"{name}-{copy_number}{extension}")
        copy_number += 1

    shutil.move(video_path, saved_path)

    return saved_path
