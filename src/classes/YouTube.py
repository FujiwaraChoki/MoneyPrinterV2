import os
import queue
import threading

import soundfile as sf

from uuid import uuid4
from typing import Callable, List
from datetime import datetime
from selenium import webdriver
from selenium.common.exceptions import WebDriverException

from .Tts import TTS, check_tts_provider, find_locale
from browser import BrowserError
from cache import get_account, get_cache_path, update_account
from config import (
    get_assemblyai_api_key,
    get_caption_style,
    get_script_sentence_length,
    get_stt_provider,
    get_threads,
    get_verbose,
    get_whisper_compute_type,
    get_whisper_device,
    get_whisper_model,
    get_youtube_visibility,
)
from drafts import list_drafts
from previews import find_file
from image_provider import ImageError, check_image_provider, generate_image, get_image_credit
from llm_provider import generate_text
from status import error, info, success, warning
from storyboard import (
    MAX_DESCRIPTION_LENGTH,
    StoryScene,
    StoryWriter,
    VideoGenerationError,
    clean_script,
    join_narrations,
    split_words,
    text_length,
    time_scenes,
)
from utils import build_url, choose_random_song, get_temp_file_prefix
from video import CAPTION_PRESETS, CaptionStyle, Scene, Word, render_short
from youtube_studio import UploadError, YouTubeStudio

# Images that are requested at the same time
IMAGE_WORKERS = 3
# Without a voice, for reading along
SECONDS_PER_WORD = 0.42
IMAGE_MAX_FAILURES_IN_A_ROW = 3

# Whisper and the voices use different codes for a few languages
WHISPER_LANGUAGES = {"nb": "no", "fil": "tl", "jv": "jw"}

ProgressCallback = Callable[[str, float, str], None]


class YouTube:
    """
    Class for YouTube Automation.

    Steps to create a YouTube Short, each reported as a stage to on_progress:
    1. topic: find a topic, unless there is one
    2. script: write the script as scenes, the title, the description and the tags
    3. images: generate one image per scene
    4. voice: convert the script to speech
    5. captions: find out when every word is spoken
    6. render: put everything together
    7. upload: upload the video with YouTube Studio
    """

    def __init__(
        self,
        account_uuid: str,
        account_nickname: str,
        fp_profile_path: str,
        niche: str,
        language: str,
        channel_id: str | None = None,
        persona: str = "",
        on_progress: ProgressCallback | None = None,
    ) -> None:
        """
        Constructor for YouTube Class. Firefox is only started once it is needed.

        Args:
            account_uuid (str): The unique identifier for the YouTube account.
            account_nickname (str): The nickname for the YouTube account.
            fp_profile_path (str): Path to the firefox profile that is logged into the specificed YouTube Account.
            niche (str): The niche of the provided YouTube Channel.
            language (str): The language of the Automation.
            channel_id (str | None): The channel to upload to. None uses the default channel of the account.
            persona (str): The voice and style of the account, may be empty.
            on_progress (Callable[[str, float, str], None] | None): Gets the stage, how much
                of this stage is done (0 to 1) and a message.

        Returns:
            None
        """
        self._account_uuid: str = account_uuid
        self._account_nickname: str = account_nickname
        self._niche: str = niche
        self._language: str = language
        self._persona: str = persona or ""
        self._on_progress: ProgressCallback | None = on_progress

        self._writer = StoryWriter(niche, language, self._persona)
        self._studio = YouTubeStudio(fp_profile_path, channel_id)

        self.uploaded_video_url: str | None = None
        self.upload_error: str = ""
        self._reset()

    def _reset(self) -> None:
        """
        Forgets the previous video, its temporary files may not exist anymore.

        Returns:
            None
        """
        self.subject: str = ""
        self.script: str = ""
        self.metadata: dict = {}
        self.scenes: List[StoryScene] = []
        # Start, end and text of every spoken word
        self.words: List[tuple[float, float, str]] = []
        # Whom to credit for the images
        self.credits: List[str] = []
        self.tts_path: str | None = None
        self.video_path: str | None = None
        self._spoken_words: List[tuple[float, float, str]] = []

    @property
    def niche(self) -> str:
        """
        Getter Method for the niche.

        Returns:
            niche (str): The niche
        """
        return self._niche

    @property
    def language(self) -> str:
        """
        Getter Method for the language to use.

        Returns:
            language (str): The language
        """
        return self._language

    @property
    def persona(self) -> str:
        """
        Getter Method for the voice and style of the account.

        Returns:
            persona (str): The persona, may be empty
        """
        return self._persona

    @property
    def image_prompts(self) -> List[str]:
        """
        Getter Method for the image prompts of all scenes.

        Returns:
            image_prompts (List[str]): The image prompts
        """
        return [scene.image_prompt for scene in self.scenes]

    @property
    def images(self) -> List[str]:
        """
        Getter Method for the images of the scenes. Scenes can share an image.

        Returns:
            images (List[str]): The paths to the images
        """
        return [scene.image_path for scene in self.scenes if scene.image_path]

    @property
    def channel_id(self) -> str | None:
        """
        Getter Method for the channel to upload to.

        Returns:
            channel_id (str | None): The Channel ID, None if it is not known yet
        """
        return self._studio.channel_id

    @property
    def browser(self) -> webdriver.Firefox:
        """
        Getter Method for the browser. Starts Firefox on first use.

        Returns:
            browser (webdriver.Firefox): The browser
        """
        return self._studio.browser

    def quit(self) -> None:
        """
        Closes the browser, if it is running.

        Returns:
            None
        """
        self._studio.quit()

    def _report(self, stage: str, fraction: float, message: str) -> None:
        """
        Reports the progress to whoever is interested.

        Args:
            stage (str): The stage, see the class description
            fraction (float): How much of the stage is done, from 0 to 1
            message (str): What is done right now

        Returns:
            None
        """
        if self._on_progress is not None:
            self._on_progress(stage, min(1.0, max(0.0, fraction)), message)

    def _temp_path(self, extension: str) -> str:
        """
        Gets the path for a new temporary file in .mp.

        Args:
            extension (str): The file extension, without dot

        Returns:
            path (str): Absolute path of a file that does not exist yet
        """
        directory = get_cache_path()
        os.makedirs(directory, exist_ok=True)

        return os.path.join(directory, f"{get_temp_file_prefix()}{uuid4()}.{extension}")

    def generate_response(self, prompt: str, model_name: str | None = None) -> str:
        """
        Generates an LLM Response based on a prompt and the user-provided model.

        Args:
            prompt (str): The prompt to use in the text generation.

        Returns:
            response (str): The generated AI Repsonse.
        """
        return generate_text(prompt, model_name=model_name)

    # Writing

    def _get_recent_titles(self) -> List[str]:
        """
        Gets what the videos and drafts of this account are about.

        Returns:
            titles (List[str]): Titles and topics, oldest first
        """
        titles = [str(video.get("title") or "") for video in self.get_videos()]
        for draft in reversed(list_drafts()):
            if draft.get("account_id") == self._account_uuid:
                titles += [str(draft.get("title") or ""), str(draft.get("topic") or "")]

        return [title for title in titles if title.strip()]

    def generate_topic(self) -> str:
        """
        Generates a topic based on the YouTube Channel niche, which is not similar to the
        recent videos and drafts of the account.

        Returns:
            topic (str): The generated topic.
        """
        self.subject = self._writer.write_topic(self._get_recent_titles())

        return self.subject

    def set_topic(self, topic: str) -> str:
        """
        Sets a user-provided topic for the next video instead of generating one.

        Args:
            topic (str): The topic / video idea supplied by the user.

        Returns:
            topic (str): The cleaned topic that was stored.

        Raises:
            ValueError: If the topic is empty or whitespace only.
        """
        cleaned = " ".join(str(topic).split())

        if not cleaned:
            raise ValueError("Topic cannot be empty.")

        self.subject = cleaned

        return cleaned

    def generate_script(self) -> str:
        """
        Generates the script of the video as scenes with matching image prompts.

        Returns:
            script (str): The script of the video.
        """
        self.scenes = self._writer.write_storyboard(self.subject, get_script_sentence_length())
        self.script = join_narrations([scene.narration for scene in self.scenes])

        if get_verbose():
            info(f" => Script: {self.script}")

        return self.script

    def generate_metadata(self) -> dict:
        """
        Generates the metadata for the finished script.

        Returns:
            metadata (dict): "title", "description" and "tags"
        """
        self.metadata = self._writer.write_metadata(self.subject, self.script)

        return self.metadata

    def generate_prompts(self) -> List[str]:
        """
        Gets the AI Image Prompts for the script. They are only generated if the script did
        not come from generate_script().

        Returns:
            image_prompts (List[str]): One image prompt per scene.
        """
        if join_narrations([scene.narration for scene in self.scenes]) != self.script:
            self.script = clean_script(self.script)
            self.scenes = self._writer.illustrate(self.subject, self.script)

        if get_verbose():
            info(f" => Generated Image Prompts: {self.image_prompts}")
        success(f"Generated {len(self.scenes)} Image Prompts.")

        return self.image_prompts

    # Images

    def _run_image_workers(self, stop: threading.Event) -> queue.SimpleQueue:
        """
        Starts to generate the images of all scenes, a few at the same time.

        Args:
            stop (threading.Event): No further images are requested once it is set

        Returns:
            results (queue.SimpleQueue): Gets a scene and an exception (None if it has an
                image now) for every finished image, and None when a worker is done
        """
        jobs: queue.SimpleQueue = queue.SimpleQueue()
        results: queue.SimpleQueue = queue.SimpleQueue()
        for scene in self.scenes:
            jobs.put(scene)

        def work() -> None:
            while not stop.is_set():
                try:
                    scene = jobs.get_nowait()
                except queue.Empty:
                    break
                try:
                    scene.image_path = generate_image(scene.image_prompt, self._temp_path("png"))
                    results.put((scene, None))
                except Exception as e:
                    # Right here, or this worker would send one more request in the meantime
                    if isinstance(e, ImageError) and e.is_permanent:
                        stop.set()
                    results.put((scene, e))
            results.put(None)

        for _ in range(IMAGE_WORKERS):
            # Daemons, so that Ctrl+C does not wait for the image API
            threading.Thread(target=work, daemon=True).start()

        return results

    def generate_images(self) -> List[str]:
        """
        Generates the images for all scenes. A scene whose image failed shows the image of
        its neighbour.

        Returns:
            images (List[str]): The paths to the images, one per scene

        Raises:
            VideoGenerationError: If there is not a single image
        """
        total = len(self.scenes)
        reason = "there are no image prompts"
        finished = failures_in_a_row = 0
        running = IMAGE_WORKERS
        stop = threading.Event()
        results = self._run_image_workers(stop)

        try:
            while running:
                try:
                    # Windows only notices Ctrl+C between two attempts
                    result = results.get(timeout=1)
                except queue.Empty:
                    continue
                if result is None:
                    running -= 1
                    continue

                scene, problem = result
                finished += 1
                if problem is None:
                    failures_in_a_row = 0
                    if get_verbose():
                        info(f' => Wrote image to "{scene.image_path}"')
                elif not isinstance(problem, ImageError):
                    raise problem
                else:
                    reason = str(problem)
                    failures_in_a_row += 1
                    warning(f"Failed to generate image: {reason}")
                    if failures_in_a_row == IMAGE_MAX_FAILURES_IN_A_ROW:
                        stop.set()
                self._report("images", finished / total, f"{finished} of {total} images")
        finally:
            stop.set()

        created = [index for index, scene in enumerate(self.scenes) if scene.image_path]
        if not created:
            raise VideoGenerationError(f"No images could be generated: {reason}")

        if len(created) < total:
            warning(f"Continuing with {len(created)} of {total} images.")
            paths = [
                self.scenes[min(created, key=lambda i, at=at: abs(i - at))].image_path
                for at in range(total)
            ]
            for scene, path in zip(self.scenes, paths, strict=True):
                scene.image_path = path

        credits = [get_image_credit(path) for path in dict.fromkeys(self.images)]
        self.credits = list(dict.fromkeys(filter(None, credits)))
        self._add_image_credits()

        return self.images

    def _add_image_credits(self) -> None:
        """
        Adds whom to credit for the images to the description. Generated images have no
        credits, but stock photos do.

        Returns:
            None
        """
        description = self.metadata.get("description")
        for credit in self.credits:
            extended = f"{description}\n{credit}"
            if description and text_length(extended) <= MAX_DESCRIPTION_LENGTH:
                description = extended
                self.metadata["description"] = description

    # Voice and captions

    def generate_script_to_speech(self, tts_instance: TTS) -> str:
        """
        Converts the generated script into Speech and returns the path to the wav file.

        Args:
            tts_instance (tts): Instance of TTS Class.

        Returns:
            path_to_wav (str): Path to generated audio (WAV Format).
        """
        path = self._temp_path("wav")

        self.script = clean_script(self.script)

        self.tts_path = tts_instance.synthesize(self.script, path) or path
        # Not every voice reports when it says a word
        self._spoken_words = [
            (float(start), float(end), str(text))
            for start, end, text in getattr(tts_instance, "last_words", None) or []
        ]

        if get_verbose():
            info(f' => Wrote TTS to "{self.tts_path}"')

        return self.tts_path

    def _get_speech_language(self) -> str | None:
        """
        Gets the code of the language of the account for the speech recognition.

        Returns:
            code (str | None): For example "de", None if the language is unknown
        """
        locale = find_locale(self.language)
        if locale is None:
            return None

        code = locale.split("-")[0]
        return WHISPER_LANGUAGES.get(code, code)

    def transcribe(self, audio_path: str) -> List[tuple[float, float, str]]:
        """
        Finds out when something is said, using the configured STT provider.

        Args:
            audio_path (str): The path to the audio file.

        Returns:
            words (List[tuple[float, float, str]]): Start and end in seconds and the text of
                what was heard

        Raises:
            RuntimeError: If no speech was found or the provider failed
        """
        provider = str(get_stt_provider() or "local_whisper").lower()

        if provider == "third_party_assemblyai":
            return self._transcribe_assemblyai(audio_path)

        if provider != "local_whisper":
            warning(f"Unknown stt_provider '{provider}'. Falling back to local_whisper.")
        return self._transcribe_local_whisper(audio_path)

    def _transcribe_assemblyai(self, audio_path: str) -> List[tuple[float, float, str]]:
        """
        Finds out when something is said using AssemblyAI.

        Args:
            audio_path (str): Audio file path

        Returns:
            words (List[tuple[float, float, str]]): See transcribe
        """
        api_key = get_assemblyai_api_key()
        if not api_key:
            raise RuntimeError("assembly_ai_api_key is not configured")

        import assemblyai as aai

        # The API expects English if it does not know better
        code = self._get_speech_language()
        config = aai.TranscriptionConfig(
            **({"language_code": code} if code else {"language_detection": True})
        )
        aai.settings.api_key = api_key
        transcript = aai.Transcriber(config=config).transcribe(audio_path)

        if transcript.status == aai.TranscriptStatus.error:
            raise RuntimeError(f"AssemblyAI could not transcribe the audio: {transcript.error}")
        if not transcript.words:
            raise RuntimeError("AssemblyAI found no speech in the audio")

        # Milliseconds
        return [(word.start / 1000, word.end / 1000, word.text) for word in transcript.words]

    def _transcribe_local_whisper(self, audio_path: str) -> List[tuple[float, float, str]]:
        """
        Finds out when something is said using local Whisper (faster-whisper).

        Args:
            audio_path (str): Audio file path

        Returns:
            words (List[tuple[float, float, str]]): See transcribe
        """
        from faster_whisper import WhisperModel

        code = self._get_speech_language()

        def recognize(device: str, compute_type: str) -> list:
            model = WhisperModel(get_whisper_model(), device=device, compute_type=compute_type)
            segments, _ = model.transcribe(
                audio_path,
                language=code if code in model.supported_languages else None,
                vad_filter=True,
                word_timestamps=True,
            )
            return list(segments)

        device, compute_type = get_whisper_device(), get_whisper_compute_type()
        try:
            segments = recognize(device, compute_type)
        except (RuntimeError, ValueError) as e:
            if (device, compute_type) == ("cpu", "int8"):
                raise
            # "auto" picks every NVIDIA GPU, but the CUDA libraries are often not installed
            warning(f"Whisper failed on device '{device}' ({e}). Using the CPU instead.")
            segments = recognize("cpu", "int8")

        words = []
        for segment in segments:
            if segment.words:
                words += [
                    (float(word.start), float(word.end), word.word) for word in segment.words
                ]
            else:
                words.append((segment.start, segment.end, segment.text))

        if not words:
            raise RuntimeError("Whisper found no speech in the audio")

        return words

    def generate_captions(self) -> List[tuple[float, float, str]]:
        """
        Finds out when every word of the script is spoken, and shows every scene while its
        narration is spoken.

        Returns:
            words (List[tuple[float, float, str]]): Start, end and text of every word. The
                text is the one of the script, even if the speech recognition misheard it.
        """
        heard = self._spoken_words
        if not heard:
            try:
                heard = self.transcribe(self.tts_path)
            except Exception as e:
                # The times are known roughly without it: the voice speaks evenly
                warning(f"Speech recognition failed, estimating the times of the captions: {e}")

        self.words = time_scenes(self.scenes, heard, sf.info(self.tts_path).duration)

        return self.words

    # Video

    def _get_caption_style(self) -> CaptionStyle | None:
        """
        Gets the look of the captions from "caption_style" in config.json.

        Returns:
            style (CaptionStyle | None): The style, None to show no captions
        """
        name = get_caption_style()
        if name == "none":
            return None
        if name not in CAPTION_PRESETS:
            warning(
                f"Unknown caption_style '{name}'. Falling back to bold. "
                f"Available: {', '.join(CAPTION_PRESETS)}, none."
            )
            name = "bold"

        return CAPTION_PRESETS[name]

    def combine(self) -> str:
        """
        Combines everything into the final video.

        Returns:
            path (str): The path to the generated MP4 File.
        """
        scenes = [
            Scene(scene.image_path, scene.start, scene.end)
            for scene in self.scenes
            if scene.image_path and scene.end > scene.start
        ]
        if not scenes:
            raise VideoGenerationError("There are no images to create a video from.")

        style = self._get_caption_style()
        path = render_short(
            scenes,
            self.tts_path,
            [Word(*word) for word in self.words] if style else [],
            self._temp_path("mp4"),
            music_path=choose_random_song(),
            caption_style=style,
            threads=get_threads(),
            on_progress=lambda fraction: self._report("render", fraction, "Rendering the video"),
        )

        success(f'Wrote Video to "{path}"')

        return path

    def _check_providers(self) -> None:
        """
        Checks the settings first, the steps before the images and the voice take minutes.

        Returns:
            None

        Raises:
            VideoGenerationError: If images or speech cannot be generated
        """
        problem = check_image_provider()
        if problem:
            raise VideoGenerationError(f"Images cannot be generated. {problem}")

        problem = check_tts_provider(self.language)
        if problem:
            raise VideoGenerationError(f"Speech cannot be generated. {problem}")

    def generate_preview(self, tts_instance: TTS, topic: str, on_change: Callable[[], None]) -> None:
        """
        Makes everything a video consists of, but not the video. See previews.py.

        Args:
            tts_instance (TTS): Instance of TTS Class.
            topic (str): The topic
            on_change (Callable[[], None]): Called whenever there is more to show

        Returns:
            None

        Raises:
            VideoGenerationError: If there is no script or not a single image
        """
        self._reset()
        self._check_providers()
        self.set_topic(topic)

        self._report("script", 0.0, "Generating the script")
        self.generate_script()
        self.generate_prompts()
        on_change()

        report = self._on_progress

        def report_image(*progress) -> None:
            on_change()
            if report is not None:
                report(*progress)

        self._on_progress = report_image
        try:
            self._report("images", 0.0, "Generating the images")
            self.generate_images()
        finally:
            self._on_progress = report

        self._report("voice", 0.0, "Generating the voiceover")
        try:
            self.generate_script_to_speech(tts_instance)
            self.generate_captions()
        except Exception as e:
            # Without a voice, the preview can still be read
            warning(f"The preview has no voice: {e}")
            self.tts_path = None
            words = sum(len(split_words(scene.narration)) for scene in self.scenes)
            self.words = time_scenes(self.scenes, [], words * SECONDS_PER_WORD)

    def _use_preview(self, preview: dict) -> None:
        """
        Takes over the script and the images of a preview.

        Args:
            preview (dict): The preview, see previews.py

        Returns:
            None
        """
        self.set_topic(preview["topic"])
        self.script = preview["script"]
        self.credits = preview["credits"]
        self.scenes = [
            StoryScene(scene["narration"], scene["image_prompt"], find_file(scene["image"]))
            for scene in preview["scenes"]
        ]

    def _use_preview_voice(self, preview: dict, tts_instance: TTS) -> str:
        """
        Takes over the voice of a preview, or generates one if it has none.

        Args:
            preview (dict): The preview
            tts_instance (TTS): Instance of TTS Class.

        Returns:
            path (str): Path to the audio (WAV Format)
        """
        voice = find_file(preview["voice"])
        if not voice:
            return self.generate_script_to_speech(tts_instance)

        self.tts_path = self._temp_path("wav")
        samples, rate = sf.read(voice, dtype="float32")
        sf.write(self.tts_path, samples, rate, format="WAV")
        self._spoken_words = [(float(start), float(end), str(text)) for start, end, text in preview["words"]]
        return self.tts_path

    def generate_video(self, tts_instance: TTS, topic: str | None = None, preview: dict | None = None) -> str:
        """
        Generates a YouTube Short based on the provided niche and language. Afterwards,
        subject, script, scenes, metadata and video_path describe the video.

        Args:
            tts_instance (TTS): Instance of TTS Class.
            topic (str | None): Optional user-provided topic. When given, the
                LLM topic generation step is skipped and this topic is used
                as the subject of the video instead.
            preview (dict | None): The video is made of this preview if there is one,
                see previews.py

        Returns:
            path (str): The path to the generated MP4 File.

        Raises:
            VideoGenerationError: If the video could not be generated
        """
        self._reset()
        self._check_providers()

        steps: list[tuple[str, float, str, Callable]] = [
            ("script", 0.0, "Generating the script", self.generate_script),
            ("script", 0.6, "Generating the title and description", self.generate_metadata),
            ("script", 0.9, "Generating the image prompts", self.generate_prompts),
            ("images", 0.0, "Generating the images", self.generate_images),
            (
                "voice",
                0.0,
                "Generating the voiceover",
                lambda: self.generate_script_to_speech(tts_instance),
            ),
            ("captions", 0.0, "Timing the captions", self.generate_captions),
            ("render", 0.0, "Combining everything", self.combine),
        ]

        # Use the custom topic if one was supplied, otherwise generate one
        if preview is not None:
            self._use_preview(preview)
            steps[0:5] = [
                ("script", 0.0, "Generating the title and description", self.generate_metadata),
                ("images", 0.0, "Adding the credits", self._add_image_credits),
                ("voice", 0.0, "Preparing the voiceover", lambda: self._use_preview_voice(preview, tts_instance)),
            ]
        elif topic is not None and topic.strip():
            self.set_topic(topic)

            if get_verbose():
                info(f" => Using custom topic: {self.subject}")
        else:
            steps.insert(0, ("topic", 0.0, "Generating a topic", self.generate_topic))

        path = ""
        for index, (stage, fraction, label, step) in enumerate(steps, start=1):
            # A local LLM can take minutes per step without any other output
            info(f" => [{index}/{len(steps)}] {label}...")
            self._report(stage, fraction, label)
            try:
                path = step()
            except VideoGenerationError:
                raise
            except Exception as e:
                raise VideoGenerationError(f"{label} failed: {e}") from e

            if index == len(steps) or steps[index][0] != stage:
                self._report(stage, 1.0, label)

        if get_verbose():
            info(f" => Generated Video: {path}")

        self.video_path = os.path.abspath(path)

        return path

    # Upload

    def get_channel_id(self) -> str:
        """
        Gets the Channel ID of the YouTube Account.

        Returns:
            channel_id (str): The Channel ID.
        """
        return self._studio.get_channel_id()

    def upload_video(self, visibility: str | None = None) -> bool:
        """
        Uploads the video to YouTube. The browser is closed afterwards.

        Args:
            visibility (str | None): "unlisted", "private" or "public". None uses
                "youtube_visibility" in config.json.

        Returns:
            success (bool): Whether the upload was successful or not. If not, upload_error
                contains the reason.
        """
        self.uploaded_video_url = None
        self.upload_error = ""

        try:
            video_id = self._studio.upload(
                self.video_path,
                self.metadata.get("title") or "",
                self.metadata.get("description") or "",
                tags=self.metadata.get("tags") or [],
                visibility=visibility or get_youtube_visibility(),
                on_progress=lambda fraction, message: self._report("upload", fraction, message),
            )
        except Exception as e:
            message = e.msg if isinstance(e, WebDriverException) else e
            # These explain themselves
            is_explained = isinstance(e, (UploadError, BrowserError))
            self.upload_error = str(e) if is_explained else f"{type(e).__name__}: {message}"
            error(f"Failed to upload the video: {self.upload_error}")
            return False
        finally:
            # Also after Ctrl+C
            self.quit()

        # The video is online now. Whatever fails from here on must not look like a failed
        # upload, or the video gets uploaded a second time.
        if video_id:
            self.uploaded_video_url = build_url(video_id)
            success(f" => Uploaded Video: {self.uploaded_video_url}")
        else:
            warning("Uploaded the video, but YouTube Studio did not show its URL.")

        try:
            # Add video to cache
            self.add_video(
                {
                    "title": self.metadata["title"],
                    "description": self.metadata.get("description", ""),
                    "url": self.uploaded_video_url or "",
                    "date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                }
            )
            self._report("upload", 1.0, "Uploaded")
        except Exception as e:
            warning(f"Could not save the video in the list of uploaded videos: {e}")

        return True

    def add_video(self, video: dict) -> None:
        """
        Adds a video to the cache.

        Args:
            video (dict): The video to add

        Returns:
            None
        """
        update_account(
            "youtube",
            self._account_uuid,
            lambda account: account.setdefault("videos", []).append(video),
        )

    def get_videos(self) -> List[dict]:
        """
        Gets the uploaded videos from the YouTube Channel.

        Returns:
            videos (List[dict]): The uploaded videos.
        """
        account = get_account("youtube", self._account_uuid) or {}

        return account.get("videos", [])
