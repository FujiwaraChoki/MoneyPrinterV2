#!/usr/bin/env python3
"""Non-interactive CLI for MoneyPrinterV2.

`src/main.py` is a menu loop driven by input(); this script exposes the same
workflows as single commands so they can be scripted or driven by an agent
(see .claude/skills/moneyprinter-v2/SKILL.md).

Run from the project root:

    python scripts/mpv2_cli.py accounts list youtube
    python scripts/mpv2_cli.py youtube generate --account <uuid> --topic "..."
    python scripts/mpv2_cli.py twitter post --account <uuid> --dry-run
"""
import argparse
import json
import os
import shutil
import sys
from uuid import uuid4

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

# config.ROOT_DIR is os.path.dirname(sys.path[0]); sys.path[0] is scripts/, so
# it resolves to the project root. Insert src/ after it, never in front of it.
if SRC_DIR not in sys.path:
    sys.path.insert(1, SRC_DIR)

PROVIDERS = ("youtube", "twitter")


def _emit(payload: dict) -> None:
    """Prints a JSON result line so callers can parse the outcome."""
    print("MPV2_RESULT " + json.dumps(payload, ensure_ascii=False))


def _find_account(provider: str, account_id: str) -> dict:
    from cache import get_accounts
    from config import assert_folder_structure

    assert_folder_structure()

    for acc in get_accounts(provider):
        if acc["id"] == account_id:
            return acc
    raise SystemExit(f"No {provider} account with id '{account_id}'. "
                     f"Run: python scripts/mpv2_cli.py accounts list {provider}")


def _prepare_runtime(model: str | None) -> str:
    """Mirrors src/main.py startup: folders, temp cleanup, songs, model."""
    from config import assert_folder_structure, get_ollama_model
    from llm_provider import list_models, select_model
    from utils import fetch_songs, rem_temp_files

    assert_folder_structure()
    rem_temp_files()
    fetch_songs()

    chosen = model or get_ollama_model()
    if not chosen:
        models = list_models()
        if not models:
            raise SystemExit("No Ollama models found. Pull one first, e.g. 'ollama pull llama3.2:3b'.")
        chosen = models[0]
    select_model(chosen)
    return chosen


# ---------------------------------------------------------------- accounts
def cmd_accounts_list(args) -> int:
    from config import assert_folder_structure
    from cache import get_accounts

    assert_folder_structure()
    accounts = get_accounts(args.provider)
    for acc in accounts:
        topic = acc.get("niche") or acc.get("topic") or ""
        print(f"{acc['id']}  {acc.get('nickname', '')}  [{topic}]  {acc.get('firefox_profile', '')}")
    _emit({"provider": args.provider, "count": len(accounts),
           "accounts": [{k: v for k, v in a.items() if k not in ("videos", "posts")} for a in accounts]})
    return 0


def cmd_accounts_add(args) -> int:
    from config import assert_folder_structure, get_firefox_profile_path
    from cache import add_account

    assert_folder_structure()
    profile = args.firefox_profile or get_firefox_profile_path()
    if not profile or not os.path.isdir(profile):
        raise SystemExit(f"Firefox profile directory not found: '{profile}'")

    account = {"id": str(uuid4()), "nickname": args.nickname, "firefox_profile": profile}
    if args.provider == "youtube":
        if not args.niche:
            raise SystemExit("--niche is required for youtube accounts")
        account.update({"niche": args.niche, "language": args.language, "videos": []})
    else:
        if not args.topic:
            raise SystemExit("--topic is required for twitter accounts")
        account.update({"topic": args.topic, "posts": []})

    add_account(args.provider, account)
    _emit({"created": account})
    return 0


def cmd_accounts_remove(args) -> int:
    from cache import remove_account

    _find_account(args.provider, args.account)
    remove_account(args.provider, args.account)
    _emit({"removed": args.account, "provider": args.provider})
    return 0


# ------------------------------------------------------------------ models
def cmd_models(args) -> int:
    from llm_provider import list_models

    models = list_models()
    for m in models:
        print(m)
    _emit({"models": models})
    return 0


# ----------------------------------------------------------------- youtube
def cmd_youtube_generate(args) -> int:
    acc = _find_account("youtube", args.account)
    model = _prepare_runtime(args.model)

    from classes.Tts import TTS
    from classes.YouTube import YouTube
    from post_bridge_integration import maybe_crosspost_youtube_short

    youtube = YouTube(acc["id"], acc["nickname"], acc["firefox_profile"],
                      acc["niche"], acc["language"])
    result = {"account": acc["id"], "model": model}
    try:
        youtube.generate_video(TTS(), topic=args.topic)
        result.update({
            "subject": getattr(youtube, "subject", None),
            "script": getattr(youtube, "script", None),
            "metadata": getattr(youtube, "metadata", {}),
            "video_path": youtube.video_path,
        })

        # .mp/ is wiped of non-JSON files on the next run; keep a copy.
        out_dir = os.path.abspath(args.output_dir)
        os.makedirs(out_dir, exist_ok=True)
        kept = os.path.join(out_dir, os.path.basename(youtube.video_path))
        shutil.copy2(youtube.video_path, kept)
        result["saved_copy"] = kept
        sidecar = os.path.splitext(kept)[0] + ".json"
        with open(sidecar, "w", encoding="utf-8") as f:
            json.dump({k: result.get(k) for k in ("account", "subject", "script", "metadata")},
                      f, ensure_ascii=False, indent=2)
        result["metadata_file"] = sidecar

        if args.upload:
            ok = youtube.upload_video()
            result["uploaded"] = bool(ok)
            if ok:
                maybe_crosspost_youtube_short(
                    video_path=youtube.video_path,
                    title=youtube.metadata.get("title", ""),
                    interactive=False,
                )
        else:
            result["uploaded"] = False
    finally:
        try:
            youtube.browser.quit()
        except Exception:
            pass

    _emit(result)
    return 0 if (not args.upload or result.get("uploaded")) else 1


def cmd_youtube_upload(args) -> int:
    """Uploads an MP4 produced by `youtube generate` without regenerating it."""
    acc = _find_account("youtube", args.account)
    video = os.path.abspath(args.video)
    if not os.path.isfile(video):
        raise SystemExit(f"Video not found: {video}")

    sidecar = os.path.splitext(video)[0] + ".json"
    metadata = {}
    if os.path.isfile(sidecar):
        with open(sidecar, encoding="utf-8") as f:
            metadata = json.load(f).get("metadata") or {}
    if args.title:
        metadata["title"] = args.title
    if args.description:
        metadata["description"] = args.description
    if not metadata.get("title"):
        raise SystemExit("No title: pass --title or keep the .json saved next to the MP4.")
    metadata.setdefault("description", "")

    from config import assert_folder_structure
    from classes.YouTube import YouTube
    from post_bridge_integration import maybe_crosspost_youtube_short

    assert_folder_structure()
    youtube = YouTube(acc["id"], acc["nickname"], acc["firefox_profile"],
                      acc["niche"], acc["language"])
    try:
        youtube.video_path = video
        youtube.metadata = metadata
        ok = bool(youtube.upload_video())
        if ok:
            maybe_crosspost_youtube_short(video_path=video, title=metadata["title"],
                                          interactive=False)
    finally:
        try:
            youtube.browser.quit()
        except Exception:
            pass

    _emit({"account": acc["id"], "video_path": video, "uploaded": ok,
           "url": getattr(youtube, "uploaded_video_url", None)})
    return 0 if ok else 1


def cmd_youtube_videos(args) -> int:
    acc = _find_account("youtube", args.account)
    videos = acc.get("videos", [])
    _emit({"account": acc["id"], "videos": videos})
    return 0


# ----------------------------------------------------------------- twitter
def cmd_twitter_post(args) -> int:
    acc = _find_account("twitter", args.account)
    model = _prepare_runtime(args.model)

    if args.dry_run:
        from config import get_twitter_language
        from llm_provider import generate_text

        text = args.text or generate_text(
            f"Generate a Twitter post about: {acc['topic']} in {get_twitter_language()}. "
            "The Limit is 2 sentences. Choose a specific sub-topic of the provided topic."
        ).replace("*", "").replace('"', "")
        _emit({"account": acc["id"], "model": model, "dry_run": True, "text": text})
        return 0

    from classes.Twitter import Twitter

    twitter = Twitter(acc["id"], acc["nickname"], acc["firefox_profile"], acc["topic"])
    try:
        twitter.post(args.text)
    finally:
        try:
            twitter.browser.quit()
        except Exception:
            pass
    _emit({"account": acc["id"], "model": model, "posted": True})
    return 0


# --------------------------------------------------------------- affiliate
def _validate_link(link: str) -> str:
    from urllib.parse import urlparse

    parsed = urlparse(link)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise SystemExit(f"Affiliate link must be a full http(s) URL, got: {link}")
    return link


def _find_product(product_id: str) -> dict:
    from cache import get_products
    from config import assert_folder_structure

    assert_folder_structure()
    for product in get_products():
        if product["id"] == product_id:
            return product
    raise SystemExit(f"No affiliate product with id '{product_id}'. "
                     "Run: python scripts/mpv2_cli.py affiliate list")


def cmd_affiliate_list(args) -> int:
    from cache import get_products
    from config import assert_folder_structure

    assert_folder_structure()
    products = get_products()
    for product in products:
        print(f"{product['id']}  {product['affiliate_link']}  -> twitter {product['twitter_uuid']}")
    _emit({"count": len(products), "products": products})
    return 0


def cmd_affiliate_add(args) -> int:
    from cache import add_product

    _find_account("twitter", args.account)
    product = {"id": str(uuid4()), "affiliate_link": _validate_link(args.link),
               "twitter_uuid": args.account}
    add_product(product)
    _emit({"created": product})
    return 0


def cmd_affiliate_pitch(args) -> int:
    """Scrapes the Amazon page and writes a pitch. Never posts anything."""
    product = _find_product(args.product)
    acc = _find_account("twitter", product["twitter_uuid"])
    model = _prepare_runtime(args.model)

    from classes.AFM import AffiliateMarketing

    afm = AffiliateMarketing(product["affiliate_link"], acc["firefox_profile"],
                             acc["id"], acc["nickname"], acc["topic"])
    try:
        pitch = afm.generate_pitch()
        title = afm.product_title
    finally:
        # Close it now: posting later opens Firefox on the same profile.
        afm.quit()

    out_dir = os.path.abspath(args.output_dir)
    os.makedirs(out_dir, exist_ok=True)
    pitch_file = os.path.join(out_dir, f"pitch-{product['id']}.txt")
    with open(pitch_file, "w", encoding="utf-8") as f:
        f.write(pitch)

    _emit({"product": product["id"], "twitter_account": acc["id"], "model": model,
           "product_title": title, "pitch": pitch, "pitch_file": pitch_file,
           "length": len(pitch)})
    return 0


# -------------------------------------------------------------------- main
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mpv2_cli", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)

    acc = sub.add_parser("accounts", help="Manage cached YouTube/Twitter accounts")
    acc_sub = acc.add_subparsers(dest="action", required=True)

    a_list = acc_sub.add_parser("list")
    a_list.add_argument("provider", choices=PROVIDERS)
    a_list.set_defaults(func=cmd_accounts_list)

    a_add = acc_sub.add_parser("add")
    a_add.add_argument("provider", choices=PROVIDERS)
    a_add.add_argument("--nickname", required=True)
    a_add.add_argument("--firefox-profile", help="Defaults to config.json firefox_profile")
    a_add.add_argument("--niche", help="YouTube: channel niche")
    a_add.add_argument("--language", default="English", help="YouTube: video language")
    a_add.add_argument("--topic", help="Twitter: account topic")
    a_add.set_defaults(func=cmd_accounts_add)

    a_rm = acc_sub.add_parser("remove")
    a_rm.add_argument("provider", choices=PROVIDERS)
    a_rm.add_argument("--account", required=True)
    a_rm.set_defaults(func=cmd_accounts_remove)

    m = sub.add_parser("models", help="List models on the Ollama server")
    m.set_defaults(func=cmd_models)

    yt = sub.add_parser("youtube", help="YouTube Shorts workflow")
    yt_sub = yt.add_subparsers(dest="action", required=True)
    gen = yt_sub.add_parser("generate", help="Generate a Short (upload only with --upload)")
    gen.add_argument("--account", required=True)
    gen.add_argument("--topic", help="Custom topic; omitted = LLM picks one from the niche")
    gen.add_argument("--model", help="Ollama model; defaults to config.json ollama_model")
    gen.add_argument("--upload", action="store_true", help="Upload to YouTube after generating")
    gen.add_argument("--output-dir", default=os.path.join(ROOT_DIR, "output"),
                     help="Where to keep a copy of the MP4 (default: ./output)")
    gen.set_defaults(func=cmd_youtube_generate)
    up = yt_sub.add_parser("upload", help="Upload an MP4 made by 'youtube generate'")
    up.add_argument("--account", required=True)
    up.add_argument("--video", required=True, help="Path to the MP4 (e.g. from ./output)")
    up.add_argument("--title", help="Override title (default: from the sidecar .json)")
    up.add_argument("--description", help="Override description")
    up.set_defaults(func=cmd_youtube_upload)
    vids = yt_sub.add_parser("videos", help="List videos uploaded by an account")
    vids.add_argument("--account", required=True)
    vids.set_defaults(func=cmd_youtube_videos)

    tw = sub.add_parser("twitter", help="Twitter/X bot workflow")
    tw_sub = tw.add_subparsers(dest="action", required=True)
    post = tw_sub.add_parser("post")
    post.add_argument("--account", required=True)
    post.add_argument("--text", help="Exact text; omitted = LLM generates it")
    post.add_argument("--model")
    post.add_argument("--dry-run", action="store_true",
                      help="Only generate and print the text, do not open a browser")
    post.set_defaults(func=cmd_twitter_post)

    af = sub.add_parser("affiliate", help="Amazon affiliate pitches (posting goes via 'twitter post')")
    af_sub = af.add_subparsers(dest="action", required=True)
    af_list = af_sub.add_parser("list")
    af_list.set_defaults(func=cmd_affiliate_list)
    af_add = af_sub.add_parser("add")
    af_add.add_argument("--link", required=True, help="Full Amazon affiliate URL")
    af_add.add_argument("--account", required=True, help="Twitter account UUID to post from")
    af_add.set_defaults(func=cmd_affiliate_add)
    af_pitch = af_sub.add_parser("pitch", help="Scrape the product and write a pitch (no posting)")
    af_pitch.add_argument("--product", required=True)
    af_pitch.add_argument("--model")
    af_pitch.add_argument("--output-dir", default=os.path.join(ROOT_DIR, "output"))
    af_pitch.set_defaults(func=cmd_affiliate_pitch)

    return p


def main(argv=None) -> int:
    os.chdir(ROOT_DIR)
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
