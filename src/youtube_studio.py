import re
import os
import sys

from typing import Callable

from selenium import webdriver
from selenium.common.exceptions import (
    ElementClickInterceptedException,
    ElementNotInteractableException,
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.remote.webelement import WebElement
from selenium.webdriver.support.ui import WebDriverWait

from browser import create_firefox, quit_browser
from config import get_is_for_kids, get_verbose
from constants import (
    CHECK_STUDIO_MESSAGE,
    YOUTUBE_DESCRIPTION_SELECTOR,
    YOUTUBE_DONE_BUTTON_ID,
    YOUTUBE_FILE_INPUT_SELECTOR,
    YOUTUBE_MADE_FOR_KIDS_NAME,
    YOUTUBE_NEXT_BUTTON_ID,
    YOUTUBE_NOT_MADE_FOR_KIDS_NAME,
    YOUTUBE_PUBLISH_ANYWAY_SELECTOR,
    YOUTUBE_STUDIO_URL,
    YOUTUBE_SUGGESTION_SELECTOR,
    YOUTUBE_TEXTBOX_ID,
    YOUTUBE_TITLE_SELECTOR,
    YOUTUBE_UPLOAD_ERROR_SELECTOR,
    YOUTUBE_UPLOAD_PROGRESS_SELECTOR,
    YOUTUBE_VIDEO_LINK_SELECTOR,
    YOUTUBE_VIDEO_ROW_SELECTOR,
)
from status import info, warning
from storyboard import close_hashtags

# Seconds to wait for YouTube Studio
STUDIO_TIMEOUT = 60
UPLOAD_TIMEOUT = 30 * 60

# The name attributes of the radio buttons, they do not depend on language or order
VISIBILITY_NAMES = {"unlisted": "UNLISTED", "private": "PRIVATE", "public": "PUBLIC"}

# Behind "Show more" in the first step of the upload dialog
SHOW_MORE_SELECTOR = "ytcp-uploads-dialog #toggle-button"
TAGS_SELECTOR = "ytcp-uploads-dialog #tags-container input"
TAGS_TIMEOUT = 10


class UploadError(RuntimeError):
    """
    Raised when YouTube Studio did not accept the video, or did not confirm that it did.
    """


class YouTubeStudio:
    """
    Class for uploading videos with YouTube Studio in Firefox.
    """

    def __init__(self, fp_profile_path: str, channel_id: str | None = None) -> None:
        """
        Constructor for YouTubeStudio Class. Firefox is only started once it is needed.

        Args:
            fp_profile_path (str): Path to the Firefox profile that is logged into YouTube
            channel_id (str | None): The channel to upload to. None uses the default channel
                of the account.

        Returns:
            None
        """
        self._fp_profile_path: str = fp_profile_path
        self._configured_channel_id: str | None = (channel_id or "").strip() or None
        self._browser: webdriver.Firefox | None = None

        self.channel_id: str | None = self._configured_channel_id

    @property
    def browser(self) -> webdriver.Firefox:
        """
        Getter Method for the browser. Starts Firefox on first use.

        Returns:
            browser (webdriver.Firefox): The browser
        """
        if self._browser is None:
            self._browser = create_firefox(self._fp_profile_path)

        return self._browser

    def quit(self) -> None:
        """
        Closes the browser, if it is running.

        Returns:
            None
        """
        browser, self._browser = self._browser, None
        quit_browser(browser)

    def _wait_until(
        self,
        condition: Callable,
        message: str,
        timeout: float | None = None,
        poll_frequency: float = 0.25,
    ):
        """
        Waits until a condition is met in the browser.

        Args:
            condition (Callable): Gets the browser, returns something truthy when it is met
            message (str): What went wrong if that does not happen
            timeout (float | None): Seconds to wait, None uses STUDIO_TIMEOUT
            poll_frequency (float): Seconds between two checks

        Returns:
            result (Any): What the condition returned
        """
        driver = self.browser
        # Studio renders its page again all the time
        wait = WebDriverWait(
            driver,
            STUDIO_TIMEOUT if timeout is None else timeout,
            poll_frequency=poll_frequency,
            ignored_exceptions=[StaleElementReferenceException],
        )
        try:
            return wait.until(condition)
        except TimeoutException as e:
            details = [
                element.text.strip()
                for element in driver.find_elements(
                    By.CSS_SELECTOR, YOUTUBE_UPLOAD_ERROR_SELECTOR
                )
                if element.is_displayed() and element.text.strip()
            ]
            if details:
                message += f' YouTube says: "{details[0]}"'
            raise UploadError(f"{message} (page: {driver.current_url})") from e

    def _find_displayed(self, by: str, selector: str) -> WebElement | None:
        """
        Finds the first visible element.

        Args:
            by (str): The locator strategy
            selector (str): The selector

        Returns:
            element (WebElement | None): The element, None if there is none
        """
        for element in self.browser.find_elements(by, selector):
            if element.is_displayed():
                return element

        return None

    def _try_click(self, by: str, selector: str) -> bool:
        """
        Clicks an element if that is possible right now.

        Args:
            by (str): The locator strategy
            selector (str): The selector

        Returns:
            is_clicked (bool): Whether the element was clicked
        """
        element = self._find_displayed(by, selector)
        if element is None or element.get_attribute("aria-disabled") == "true":
            return False

        self.browser.execute_script("arguments[0].scrollIntoView({block: 'center'})", element)
        try:
            element.click()
            return True
        except (ElementClickInterceptedException, ElementNotInteractableException):
            return False

    def _click(self, by: str, selector: str, name: str) -> None:
        """
        Clicks an element as soon as that is possible.

        Args:
            by (str): The locator strategy
            selector (str): The selector
            name (str): What the user calls the element, for the error message

        Returns:
            None
        """
        self._wait_until(
            lambda _: self._try_click(by, selector),
            f"Could not click {name} in YouTube Studio.",
        )

    def _select_radio(self, name: str, label: str) -> None:
        """
        Selects a radio button of YouTube Studio by its name.

        Args:
            name (str): The name attribute, it does not depend on language or order
            label (str): What the user calls the option, for the error message

        Returns:
            None
        """
        self._click(By.NAME, name, label)

        def is_selected(driver: webdriver.Firefox) -> bool:
            element = self._find_displayed(By.NAME, name)
            return element is not None and element.get_attribute("aria-checked") != "false"

        self._wait_until(is_selected, f"YouTube Studio did not select {label}.", timeout=10)

    def _fill_textbox(self, element: WebElement, text: str, name: str) -> None:
        """
        Replaces the content of a textbox of YouTube Studio. Does nothing if the textbox
        already has the content.

        Args:
            element (WebElement): The contenteditable element
            text (str): The new content
            name (str): What the user calls the textbox, for the error message

        Returns:
            None
        """
        # Tab leaves the textbox, and Selenium reads U+E000 to U+F8FF as special keys
        text = re.sub(r"[^\S\n]", " ", text.replace("\r\n", "\n"))
        text = re.sub(r"[\x00-\x09\x0b-\x1f\x7f\ue000-\uf8ff]", "", text)
        typed = close_hashtags(text)
        select_all = (Keys.COMMAND if sys.platform == "darwin" else Keys.CONTROL) + "a"

        def content() -> str:
            return "".join(str(element.get_property("innerText") or "").split())

        expected = "".join(text.split())
        if content() == expected:
            return

        for _ in range(3):
            try:
                element.click()
            except ElementClickInterceptedException:
                # Typing focuses the element as well
                pass

            # Element.clear() sets innerHTML, which the Content Security Policy of
            # YouTube Studio forbids
            element.send_keys(select_all)
            element.send_keys(Keys.DELETE)
            element.send_keys(typed)

            try:
                self._wait_until(lambda _: content() == expected, "", timeout=3)
                break
            except UploadError:
                continue
        else:
            if not content():
                raise UploadError(f"Could not enter the {name} in YouTube Studio.")
            warning(f"YouTube Studio changed the {name} to: {element.text}")

        # Not fatal, the next click waits as well
        try:
            self._wait_until(
                lambda _: self._find_displayed(By.CSS_SELECTOR, YOUTUBE_SUGGESTION_SELECTOR)
                is None,
                "",
                timeout=5,
            )
        except UploadError:
            pass

    def _find_textboxes(self, driver: webdriver.Firefox) -> tuple[WebElement, WebElement] | None:
        """
        Finds the textboxes of the upload dialog.

        Args:
            driver (webdriver.Firefox): The browser

        Returns:
            textboxes (tuple[WebElement, WebElement] | None): Title and description, None
                if the dialog does not show them yet
        """
        title = self._find_displayed(By.CSS_SELECTOR, YOUTUBE_TITLE_SELECTOR)
        description = self._find_displayed(By.CSS_SELECTOR, YOUTUBE_DESCRIPTION_SELECTOR)
        if title and description:
            return title, description

        textboxes = [
            element
            for element in driver.find_elements(By.ID, YOUTUBE_TEXTBOX_ID)
            if element.is_displayed()
        ]
        return (textboxes[0], textboxes[-1]) if len(textboxes) >= 2 else None

    def _is_uploading(self, driver: webdriver.Firefox) -> bool:
        """
        Checks if YouTube Studio is still receiving the video file. Closing the browser
        before that is done loses the video.

        Args:
            driver (webdriver.Firefox): The browser

        Returns:
            is_uploading (bool): True while the file is uploaded
        """
        for element in driver.find_elements(By.CSS_SELECTOR, YOUTUBE_UPLOAD_PROGRESS_SELECTOR):
            if element.get_attribute("uploading") is not None:
                return True
            if re.match(r"\s*upload(ing)?\b.*\d\s*%", element.text, re.IGNORECASE | re.DOTALL):
                return True

        return False

    def _find_video_id(self, driver: webdriver.Firefox) -> str | None:
        """
        Finds the ID of the new video in the upload dialog.

        Args:
            driver (webdriver.Firefox): The browser

        Returns:
            video_id (str | None): The ID, None if it is not shown (yet)
        """
        for link in driver.find_elements(By.CSS_SELECTOR, YOUTUBE_VIDEO_LINK_SELECTOR):
            match = re.search(
                r"(?:youtu\.be/|/shorts/|[?&]v=|/video/)([\w-]{11})(?![\w-])",
                link.get_attribute("href") or "",
            )
            if match:
                return match.group(1)

        return None

    def _find_video_id_in_list(self, title: str) -> str | None:
        """
        Finds the ID of the new video in the list of all Shorts of the channel.

        Args:
            title (str): The title of the video

        Returns:
            video_id (str | None): The ID, None if the video is not in the list
        """
        self.browser.get(f"{YOUTUBE_STUDIO_URL}/channel/{self.channel_id}/videos/short")
        title = "".join(title.split())

        def find(driver: webdriver.Firefox) -> str | None:
            for row in driver.find_elements(By.CSS_SELECTOR, YOUTUBE_VIDEO_ROW_SELECTOR):
                # The first row can be an older video while YouTube updates the list
                if title not in "".join(row.text.split()):
                    continue
                for link in row.find_elements(By.TAG_NAME, "a"):
                    match = re.search(r"/video/([\w-]{11})/", link.get_attribute("href") or "")
                    if match:
                        return match.group(1)
            return None

        try:
            return self._wait_until(find, "", timeout=min(STUDIO_TIMEOUT, 30))
        except UploadError:
            return None

    def get_channel_id(self) -> str:
        """
        Gets the Channel ID of the YouTube Account.

        Returns:
            channel_id (str): The Channel ID.
        """
        if self._configured_channel_id:
            return self._configured_channel_id

        self.browser.get(YOUTUBE_STUDIO_URL)
        match = self._wait_until(
            lambda driver: re.search(r"/channel/([\w-]+)", driver.current_url),
            "YouTube Studio did not open. Check that the Firefox profile is logged in to "
            "YouTube and that the account has a channel.",
        )
        self.channel_id = match.group(1)

        return self.channel_id

    def _open_upload_dialog(self, video_path: str) -> None:
        """
        Opens the upload dialog of the channel and selects the video file.

        Args:
            video_path (str): Path to the video

        Returns:
            None
        """
        channel_id = self.get_channel_id()
        driver = self.browser
        driver.get(f"{YOUTUBE_STUDIO_URL}/channel/{channel_id}/videos/upload?d=ud")

        file_inputs = self._wait_until(
            lambda _: driver.find_elements(By.CSS_SELECTOR, YOUTUBE_FILE_INPUT_SELECTOR),
            f"YouTube Studio did not open the upload dialog for the channel {channel_id}. Check "
            "that the Firefox profile is logged in and has access to this channel.",
        )

        # Never publish on another channel than the requested one
        opened = re.search(r"/channel/([\w-]+)", driver.current_url)
        if opened and opened.group(1) != channel_id:
            raise UploadError(
                f"YouTube Studio opened the channel {opened.group(1)} instead of {channel_id}. "
                "Switch to the right channel in this Firefox profile and try again."
            )

        file_inputs[0].send_keys(os.path.abspath(video_path))

    def _go_to_visibility(self) -> None:
        """
        Clicks through the steps of the upload dialog until the visibility can be selected.

        Returns:
            None
        """

        def is_visibility_shown(driver: webdriver.Firefox) -> bool:
            if self._find_displayed(By.NAME, VISIBILITY_NAMES["unlisted"]) is not None:
                return True

            # Usually takes three clicks, but some channels have additional steps
            self._try_click(By.ID, YOUTUBE_NEXT_BUTTON_ID)
            return False

        self._wait_until(
            is_visibility_shown,
            "YouTube Studio did not show the visibility options.",
            poll_frequency=1,
        )

    def _finish_upload(self) -> None:
        """
        Saves the video and waits until YouTube Studio confirms it.

        Returns:
            None

        Raises:
            UploadError: If the button could not be clicked, or if YouTube Studio did not
                confirm it. The message says so if the video may be online anyway.
        """
        is_clicked = False

        def is_saved(driver: webdriver.Firefox) -> bool:
            # Shown if the copyright checks are not finished yet
            if self._try_click(By.CSS_SELECTOR, YOUTUBE_PUBLISH_ANYWAY_SELECTOR):
                return False

            return self._find_displayed(By.ID, YOUTUBE_DONE_BUTTON_ID) is None

        try:
            self._click(By.ID, YOUTUBE_DONE_BUTTON_ID, "Done")
            is_clicked = True
            self._wait_until(is_saved, "YouTube Studio did not confirm that the video was saved.")
        except UploadError as e:
            if not is_clicked:
                raise
            raise UploadError(f"{e} {CHECK_STUDIO_MESSAGE}") from e
        except Exception as e:
            # Firefox is gone. If that happened during the click, nobody knows its result.
            reason = e.msg if isinstance(e, WebDriverException) else type(e).__name__
            raise UploadError(f"Firefox stopped answering ({reason}). {CHECK_STUDIO_MESSAGE}") from e

    def _enter_tags(self, tags: list[str]) -> None:
        """
        Enters the tags of the video. They hardly matter to YouTube, so an upload does not
        fail because of them.

        Args:
            tags (list[str]): The tags

        Returns:
            None
        """

        def find_input(_: webdriver.Firefox) -> WebElement | None:
            element = self._find_displayed(By.CSS_SELECTOR, TAGS_SELECTOR)
            if element is None:
                self._try_click(By.CSS_SELECTOR, SHOW_MORE_SELECTOR)
            return element

        try:
            element = self._wait_until(find_input, "", timeout=TAGS_TIMEOUT, poll_frequency=1)
            # A comma ends a tag. Selenium reads U+E000 to U+F8FF as special keys.
            text = re.sub(r"[\x00-\x1f\x7f\ue000-\uf8ff]", "", ",".join(tags))
            element.send_keys(f"{text},")
        except (UploadError, WebDriverException):
            warning("YouTube Studio did not accept the tags. Continuing without them...")

    def upload(
        self,
        video_path: str | None,
        title: str,
        description: str,
        tags: list[str] | None = None,
        visibility: str = "unlisted",
        on_progress: Callable[[float, str], None] | None = None,
    ) -> str | None:
        """
        Uploads a video. The browser stays open.

        Args:
            video_path (str | None): Path to the video
            title (str): The title
            description (str): The description
            tags (list[str] | None): The tags
            visibility (str): "unlisted", "private" or "public"
            on_progress (Callable[[float, str], None] | None): Gets the progress from 0 to 1
                and what is done now

        Returns:
            video_id (str | None): The ID of the video. None if the video is online, but its
                ID is unknown.

        Raises:
            UploadError: If the video is not online
        """

        def report(fraction: float, message: str) -> None:
            if get_verbose():
                info(f"\t=> {message}...")
            if on_progress is not None:
                on_progress(fraction, message)

        if not video_path or not os.path.isfile(video_path):
            raise UploadError(f"There is no video to upload: {video_path}")
        title = " ".join((title or "").split())
        if not title:
            raise UploadError("The video has no title.")
        if visibility not in VISIBILITY_NAMES:
            raise UploadError(
                f"Unknown visibility '{visibility}'. Use {', '.join(VISIBILITY_NAMES)}."
            )

        report(0.0, "Opening YouTube Studio")
        self._open_upload_dialog(video_path)

        title_el, description_el = self._wait_until(
            self._find_textboxes, "YouTube Studio did not accept the video file."
        )

        report(0.2, "Setting title")
        try:
            # Studio fills in the file name, which must not happen after typing the title
            self._wait_until(lambda _: title_el.text.strip(), "", timeout=5)
        except UploadError:
            pass
        self._fill_textbox(title_el, title, "title")

        report(0.3, "Setting description")
        self._fill_textbox(description_el, description or "", "description")
        # The file name can still arrive late
        self._fill_textbox(title_el, title, "title")

        report(0.4, "Setting `made for kids` option")
        if get_is_for_kids():
            self._select_radio(YOUTUBE_MADE_FOR_KIDS_NAME, "'made for kids'")
        else:
            self._select_radio(YOUTUBE_NOT_MADE_FOR_KIDS_NAME, "'not made for kids'")

        if tags:
            report(0.5, "Setting tags")
            self._enter_tags(tags)

        report(0.6, "Clicking next")
        self._go_to_visibility()

        report(0.7, f"Setting as {visibility}")
        self._select_radio(VISIBILITY_NAMES[visibility], f"'{visibility}'")

        report(0.8, "Waiting for the upload to finish")
        self._wait_until(
            lambda driver: not self._is_uploading(driver),
            "The upload did not finish in time.",
            timeout=UPLOAD_TIMEOUT,
        )
        video_id = self._find_video_id(self.browser)

        report(0.9, "Clicking done button")
        self._finish_upload()

        # The video is online now. Whatever fails from here on must not look like a failed
        # upload, or the video gets uploaded a second time.
        if video_id is None:
            try:
                report(0.95, "Getting video URL")
                video_id = self._find_video_id_in_list(title)
            except Exception as e:
                warning(f"Could not look up the URL of the video: {e}")

        return video_id
