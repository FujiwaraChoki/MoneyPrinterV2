#!/usr/bin/env python3
"""Generate a single YouTube Short MP4 + metadata.json without Firefox or Ollama."""

import argparse
import json
import os
import re
import shutil
import sys
from datetime import datetime, timezone
from uuid import uuid4

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)


def _slugify(text: str, max_length: int = 40) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().lower()).strip("-")
    return (slug[:max_length].rstrip("-") or "short")


def _print_readiness_check(args: argparse.Namespace) -> int:
    import config
    from llm_provider import get_active_model

    provider = config.get_llm_provider()
    api_key = config.get_gemini_api_key()
    imagemagick = config.get_imagemagick_path()
    ffmpeg_path = shutil.which("ffmpeg")
    songs_dir = os.path.join(ROOT_DIR, "Songs")
    songs = []
    if os.path.isdir(songs_dir):
        songs = [
            f
            for f in os.listdir(songs_dir)
            if os.path.isfile(os.path.join(songs_dir, f))
            and f.lower().endswith((".mp3", ".wav", ".m4a", ".aac", ".ogg"))
        ]

    print("=== YouTube Shorts Readiness Check (Generate-Only Mode) ===")
    print(f"[INFO] llm_provider      : {provider}")
    print(f"[INFO] gemini_api_mode   : {config.get_gemini_api_mode()}")
    print(f"[INFO] text_model        : {get_active_model()}")
    print(f"[INFO] image_provider    : {config.get_image_provider()}")
    print(f"[INFO] image_model       : {config.get_nanobanana2_model()}")
    print(f"[INFO] max_images        : {args.max_images or config.get_youtube_max_images()}")
    print(f"[INFO] language          : {args.language}")
    print(f"[INFO] niche             : {args.niche}")
    print(f"[INFO] topic             : {args.topic or '(auto-generate via Gemini)'}")
    print(f"[{'OK' if api_key else 'MISSING'}] GEMINI_API_KEY")
    print(
        f"[{'OK' if (imagemagick and os.path.exists(imagemagick)) else 'WARN'}] "
        f"ImageMagick ({imagemagick or 'not set'}) — optional, subtitles skipped if missing"
    )
    print(
        f"[{'OK' if ffmpeg_path else 'WARN'}] "
        f"ffmpeg ({ffmpeg_path or 'not installed; MoviePy bundles/uses ffmpeg'})"
    )
    print(
        f"[{'OK' if songs else 'INFO'}] Background music files in Songs/: {len(songs)} (optional)"
    )

    if not api_key:
        print(
            "\nNext step: create a Gemini API key at Google AI Studio and set "
            "GEMINI_API_KEY in your environment (or gemini_api_key in config.json)."
        )
        return 1

    print("\nReady to generate a Short without Firefox or Ollama.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate a YouTube Short (MP4 + metadata.json) for manual upload."
    )
    parser.add_argument(
        "--topic",
        type=str,
        default=None,
        help="Optional custom video topic. When omitted, Gemini generates one from --niche.",
    )
    parser.add_argument(
        "--niche",
        type=str,
        default="Interesting facts",
        help="Channel niche used when --topic is omitted (default: 'Interesting facts').",
    )
    parser.add_argument(
        "--language",
        type=str,
        default="English",
        help="Script language (default: 'English').",
    )
    parser.add_argument(
        "--max-images",
        type=int,
        default=None,
        help="Number of AI images to generate (default: youtube_max_images from config, or 5).",
    )
    parser.add_argument(
        "--output-dir",
        type=str,
        default=os.path.join(ROOT_DIR, "output"),
        help="Directory where short.mp4 and metadata.json will be saved.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate configuration and environment without calling any APIs.",
    )
    args = parser.parse_args()

    # Force Gemini text provider unless the caller explicitly set LLM_PROVIDER.
    os.environ.setdefault("LLM_PROVIDER", "gemini")

    if args.dry_run:
        return _print_readiness_check(args)

    import config
    from classes.Tts import TTS
    from classes.YouTube import YouTube
    from llm_provider import select_model
    from utils import fetch_songs

    config.assert_folder_structure()

    if not config.get_gemini_api_key():
        print(
            "[ERROR] GEMINI_API_KEY is not set. Run with --dry-run to inspect setup.",
            file=sys.stderr,
        )
        return 1

    if config.get_llm_provider() == "gemini":
        select_model(config.get_gemini_text_model())

    if config.get_zip_url().strip():
        fetch_songs()

    youtube = YouTube(
        account_uuid=str(uuid4()),
        account_nickname="cli-short",
        fp_profile_path="",
        niche=args.niche,
        language=args.language,
        init_browser=False,
    )
    tts = TTS()

    video_path = youtube.generate_video(
        tts_instance=tts,
        topic=args.topic,
        max_images=args.max_images,
    )

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    subject = getattr(youtube, "subject", args.topic or args.niche)
    bundle_dir = os.path.join(args.output_dir, f"{timestamp}_{_slugify(subject)}")
    os.makedirs(bundle_dir, exist_ok=True)

    final_mp4 = os.path.join(bundle_dir, "short.mp4")
    shutil.copy2(video_path, final_mp4)

    metadata = {
        "topic": subject,
        "niche": args.niche,
        "language": args.language,
        "title": youtube.metadata.get("title", ""),
        "description": youtube.metadata.get("description", ""),
        "script": getattr(youtube, "script", ""),
        "image_prompts": getattr(youtube, "image_prompts", []),
        "video_path": os.path.abspath(final_mp4),
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    metadata_path = os.path.join(bundle_dir, "metadata.json")
    with open(metadata_path, "w", encoding="utf-8") as handle:
        json.dump(metadata, handle, indent=2, ensure_ascii=False)
        handle.write("\n")

    print("\n=== YouTube Short Ready for Manual Upload ===")
    print(f"Video   : {final_mp4}")
    print(f"Metadata: {metadata_path}")
    print(f"Title   : {metadata['title']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
