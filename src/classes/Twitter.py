import re
import sys
import time

from typing import List, Optional
from datetime import datetime
from difflib import SequenceMatcher
from urllib.parse import urlparse
from termcolor import colored
from selenium import webdriver
from selenium.common.exceptions import (
    StaleElementReferenceException,
    TimeoutException,
    WebDriverException,
)
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.remote.webelement import WebElement
from selenium.webdriver.support.ui import WebDriverWait

from browser import create_firefox, quit_browser
from cache import get_account, update_account
from config import get_twitter_language, get_verbose
from constants import (
    TWITTER_COMPOSE_URL,
    TWITTER_DIALOG_SELECTOR,
    TWITTER_MAX_LENGTH,
    TWITTER_POST_BUTTON_SELECTOR,
    TWITTER_TEXTBOX_SELECTOR,
    TWITTER_TOAST_SELECTOR,
)
from llm_provider import EmptyReplyError, LLMError, generate_json, generate_text
from status import info, success, warning

# X replaces every link by a t.co link of this length
TWITTER_LINK_LENGTH = 23

URL_PATTERN = re.compile(r"https?://[!-~]+", re.IGNORECASE)

# X also links domains without a scheme
LINK_PATTERN = re.compile(
    r"https?://[!-~]+|(?<![\w@.-])(?:[a-z0-9-]+\.)+[a-z]{2,}(?:/[!-~]*)?", re.IGNORECASE
)
LINK_TRAILING_PUNCTUATION = ".,!?;:'\")]}"

CANDIDATE_COUNT = 3
MAX_GENERATION_ATTEMPTS = 3

CANDIDATES_SCHEMA = {
    "type": "object",
    "properties": {"posts": {"type": "array", "items": {"type": "string"}}},
    "required": ["posts"],
    "additionalProperties": False,
}

# How many of the last posts a new one is compared with, and how many the model sees
RECENT_POSTS = 30
RECENT_POSTS_IN_PROMPT = 8

# From 0 (nothing in common) to 1 (equal)
MAX_SIMILARITY = 0.6

# A post with this penalty is only used if the model does not come up with a better one
UNUSABLE_PENALTY = 100

COMFORTABLE_LENGTH = (40, 240)
MAX_HASHTAGS = 1
MAX_EMOJI = 2

# What makes a post sound like it was written by a machine
CLICHES = (
    "game changer", "game-changer", "dive in", "dive into", "deep dive", "delve",
    "unlock the", "unlock your", "unleash", "supercharge", "revolutioni", "elevate your",
    "fast-paced world", "in today's world", "digital age", "the future of", "the future is",
    "buckle up", "let that sink in", "here's the thing", "look no further", "embark on",
    "take it to the next level", "next level", "the power of", "a testament to", "tapestry",
    "ever wondered", "did you know", "say goodbye to", "stay tuned", "it's not just",
)

EMOJI_PATTERN = re.compile("[\U0001f300-\U0001faff\u2600-\u27bf]")


def _weighted_length(text: str) -> int:
    """
    Counts characters like X does: Latin and similar scripts count 1, everything else
    (for example Chinese, Japanese or emoji) counts 2.

    Args:
        text (str): Text without links

    Returns:
        length (int): The weighted length
    """
    return sum(
        1
        if ord(char) <= 4351
        or 8192 <= ord(char) <= 8205
        or 8208 <= ord(char) <= 8223
        or 8242 <= ord(char) <= 8247
        else 2
        for char in text
    )


def get_tweet_length(text: str) -> int:
    """
    Gets the length of a text the way X counts it. Emoji made of several code points are
    counted slightly too high, never too low.

    Args:
        text (str): The text of the post

    Returns:
        length (int): The length in terms of the 280 character limit
    """
    length = 0
    position = 0

    for match in LINK_PATTERN.finditer(text):
        link = match.group().rstrip(LINK_TRAILING_PUNCTUATION)
        length += _weighted_length(text[position:match.start()])

        if link.lower().startswith("http"):
            length += TWITTER_LINK_LENGTH
        else:
            # Might also be a missing space ("end.Next"), so take the higher count
            length += max(TWITTER_LINK_LENGTH, _weighted_length(link))

        position = match.start() + len(link)

    return length + _weighted_length(text[position:])


def _cut_text(text: str, limit: int) -> str:
    """
    Cuts a text at a word boundary and marks the cut with "...".

    Args:
        text (str): The text to cut
        limit (int): The maximum length of the result

    Returns:
        text (str): The cut text, empty if there is no room for it
    """
    if get_tweet_length(text) <= limit:
        return text

    low, high = 0, len(text)
    while low < high:
        middle = (low + high + 1) // 2
        if get_tweet_length(text[:middle]) + 3 <= limit:
            low = middle
        else:
            high = middle - 1

    cut = text[:low]
    if low < len(text) and not text[low].isspace():
        word_start = max(cut.rfind(" "), cut.rfind("\n")) + 1
        # Languages without spaces have to be cut inside of a "word", links never
        if word_start > low // 2 or URL_PATTERN.match(text, word_start):
            cut = cut[:word_start]

    cut = cut.rstrip(" \n\t,.;:-\u200d")
    return f"{cut}..." if cut else ""


def shorten_tweet(text: str, limit: int = TWITTER_MAX_LENGTH) -> str:
    """
    Shortens a text to the character limit of X. A link at the end is kept, together with
    the line it is on.

    Args:
        text (str): The text of the post
        limit (int): The maximum length

    Returns:
        text (str): The text, shortened if needed
    """
    text = text.strip()
    if get_tweet_length(text) <= limit:
        return text

    links = list(URL_PATTERN.finditer(text))
    if not links or text[links[-1].end():].strip():
        return _cut_text(text, limit)

    link_start = links[-1].start()
    line_start = text.rfind("\n", 0, link_start) + 1
    ending = text[link_start:]
    separator = " "

    if line_start > 0 and get_tweet_length(text[line_start:]) <= limit // 2:
        ending = text[line_start:]
        separator = "\n"

    beginning = text[: len(text) - len(ending)].rstrip()
    room = limit - get_tweet_length(ending) - len(separator)

    return f"{_cut_text(beginning, room)}{separator}{ending}".strip()


def _clean_text(text: str) -> str:
    """
    Removes everything from a text that would act as a special key while typing it.

    Args:
        text (str): The text of the post

    Returns:
        text (str): The cleaned text
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # A tab would move the focus out of the text box
    text = re.sub(r"[ \t]+", " ", text)
    # Selenium uses U+E000 to U+E05D for keys, control characters are not typeable
    text = re.sub(r"[\x00-\x09\x0b-\x1f\x7f\ue000-\ue05d]", "", text)
    return text.strip()


def _get_keys(text: str) -> str:
    """
    Converts a text to the keys that have to be pressed to type it into the X editor.

    Args:
        text (str): The cleaned text of the post

    Returns:
        keys (str): The keys for Selenium
    """
    # A space after a hashtag or mention closes the suggestions, otherwise Enter picks one
    spaced = re.sub(r"(?<!\S)([#@$]\S+)(?=\n|$)", r"\1 ", text)
    if get_tweet_length(spaced) <= TWITTER_MAX_LENGTH:
        text = spaced

    # The editor mixes up the order of the characters after a plain "\n"
    return text.replace("\n", Keys.ENTER)


def _without_spaces(text: str) -> str:
    """
    Removes all whitespace, because the editor of X renders line breaks differently.

    Args:
        text (str): Any text

    Returns:
        text (str): The text without whitespace
    """
    return re.sub(r"[\s\u200b\ufeff]+", "", text)


def _clean_candidate(text: str) -> str:
    """
    Removes what models like to add around a post: markdown, quotes, numbers and labels.

    Args:
        text (str): The text from the model

    Returns:
        text (str): The post, shortened to the limit of X
    """
    text = _clean_text(text.replace("*", ""))
    text = re.sub(r"^(?:\d+[.)]\s+|(?:tweet|post)(?:\s*\d+)?\s*:\s*)", "", text, flags=re.IGNORECASE)

    for opening, closing in ('""', "''", "\u201c\u201d", "\u201e\u201c", "\u00ab\u00bb"):
        inner = text[1:-1]
        # Not for a post that starts and ends with two different quotations
        if len(text) >= 2 and text[0] == opening and text[-1] == closing and opening not in inner:
            text = inner.strip()

    return shorten_tweet(text)


def _get_similarity(text: str, other: str) -> float:
    """
    Compares two posts, ignoring case, links and punctuation.

    Args:
        text (str): A post
        other (str): Another post

    Returns:
        similarity (float): From 0 (nothing in common) to 1 (equal)
    """
    first, second = (
        re.findall(r"\w+", LINK_PATTERN.sub(" ", post.lower())) for post in (text, other)
    )
    if not first or not second:
        return 0.0

    # The order of the letters works for languages without spaces, the words find a post
    # that says the same in another order
    letters = SequenceMatcher(None, " ".join(first), " ".join(second), autojunk=False).ratio()
    words = len(set(first) & set(second)) / len(set(first) | set(second))

    # Unrelated texts in the same language already share many letters
    return max(words, letters if letters > 0.75 else 0.0)


def rate_post(text: str, recent_posts: List[str]) -> int:
    """
    Rates a generated post with simple rules.

    Args:
        text (str): The post
        recent_posts (List[str]): What the account posted before

    Returns:
        penalty (int): 0 is best. From UNUSABLE_PENALTY on, it should not be posted.
    """
    if not text:
        return 2 * UNUSABLE_PENALTY

    penalty = 0
    if any(_get_similarity(text, post) > MAX_SIMILARITY for post in recent_posts):
        penalty += UNUSABLE_PENALTY

    lowered = text.lower().replace("\u2019", "'")
    penalty += 3 * sum(cliche in lowered for cliche in CLICHES)
    penalty += 2 * max(0, len(re.findall(r"(?<!\w)#\w+", text)) - MAX_HASHTAGS)
    penalty += max(0, len(EMOJI_PATTERN.findall(text)) - MAX_EMOJI)

    shortest, longest = COMFORTABLE_LENGTH
    if not shortest <= get_tweet_length(text) <= longest:
        penalty += 2
    # shorten_tweet() had to cut it
    if text.endswith("..."):
        penalty += 3

    return penalty


class Twitter:
    """
    Class for the Bot, that grows a Twitter account.
    """

    # Seconds
    ELEMENT_TIMEOUT: float = 30
    DIALOG_TIMEOUT: float = 5
    CONFIRM_TIMEOUT: float = 30
    TOAST_TIMEOUT: float = 8
    ERROR_TOAST_TIMEOUT: float = 3

    def __init__(
        self,
        account_uuid: str,
        account_nickname: str,
        fp_profile_path: str,
        topic: str,
        persona: str = "",
    ) -> None:
        """
        Initializes the Twitter Bot. The browser is started when it is needed.

        Args:
            account_uuid (str): The account UUID
            account_nickname (str): The account nickname
            fp_profile_path (str): The path to the Firefox profile
            topic (str): What the account posts about
            persona (str): The voice and style of the account, can be empty

        Returns:
            None
        """
        self.account_uuid: str = account_uuid
        self.account_nickname: str = account_nickname
        self.fp_profile_path: str = fp_profile_path
        self.topic: str = topic
        self.persona: str = (persona or "").strip()
        self.browser: Optional[webdriver.Firefox] = None

    def quit(self) -> None:
        """
        Closes the browser, if it is running.

        Returns:
            None
        """
        browser, self.browser = self.browser, None
        quit_browser(browser)

    def post(self, text: Optional[str] = None) -> None:
        """
        Posts to Twitter and saves the post once X accepted it.

        Args:
            text (str): The text to post, generated if None

        Returns:
            None

        Raises:
            RuntimeError: If the post could not be generated or X did not confirm it
        """
        content: str = text if text is not None else self.generate_post()
        body: str = shorten_tweet(_clean_text(content))

        if not body:
            raise RuntimeError("There is no text to post.")

        preview: str = " ".join(body.split())
        print(
            colored(" => Posting to Twitter:", "blue"),
            preview if len(preview) <= 60 else preview[:57] + "...",
        )

        try:
            if self.browser is None:
                self.browser = create_firefox(self.fp_profile_path)

            self._publish(body)
        except WebDriverException as e:
            raise RuntimeError(f"Could not post to X: {e.msg or type(e).__name__}") from e
        finally:
            # An open browser would lock the profile for CRON jobs and other features
            self.quit()

        # Add the post to the cache
        try:
            self.add_post(
                {"content": body, "date": datetime.now().strftime("%m/%d/%Y, %H:%M:%S")}
            )
        except (KeyError, OSError) as e:
            # Raising here would look like a failed post and lead to posting twice
            warning(f"The post is online, but it could not be saved to the post history: {e!r}")

        success("Posted to Twitter successfully!")

    def _publish(self, body: str) -> None:
        """
        Fills in the X composer, sends the post and waits for the confirmation.

        Args:
            body (str): The text to post

        Returns:
            None
        """
        self.browser.get(TWITTER_COMPOSE_URL)

        text_box: WebElement = self._find_text_box()
        self._enter_text(text_box, body)
        post_button: WebElement = self._find_post_button(text_box)

        typed: str = self._read_text(text_box)
        old_toasts: List[str] = [toast["text"] for toast in self._read_page_state()["toasts"]]

        try:
            post_button.click()
        except WebDriverException:
            # Something like the hashtag suggestions covers the button
            self.browser.execute_script("arguments[0].click();", post_button)

        if get_verbose():
            info(" => Pressed the Post button on X, waiting for the confirmation...")

        self._wait_for_confirmation(typed, old_toasts)

    def _find_visible(self, selector: str, scope: Optional[WebElement] = None) -> Optional[WebElement]:
        """
        Finds the first visible element.

        Args:
            selector (str): The CSS selector
            scope (Optional[WebElement]): Only search inside of this element

        Returns:
            element (Optional[WebElement]): The element, None if nothing is visible
        """
        try:
            for element in (scope or self.browser).find_elements("css selector", selector):
                if element.is_displayed():
                    return element
        except StaleElementReferenceException:
            # The page was rendered again, the next poll sees the new elements
            pass

        return None

    def _find_text_box(self) -> WebElement:
        """
        Waits for the text box of the composer.

        Returns:
            text_box (WebElement): The text box

        Raises:
            RuntimeError: If X shows no composer, for example because of a missing login
        """
        inline_since: Optional[float] = None
        deadline: float = time.monotonic() + self.ELEMENT_TIMEOUT

        while time.monotonic() < deadline:
            path = urlparse(self.browser.current_url).path.rstrip("/")
            if path.endswith("/login"):
                raise RuntimeError(
                    f"The Firefox profile {self.fp_profile_path} is not logged into X. Open "
                    "Firefox with this profile, log into x.com and try again."
                )
            if path.endswith("/account/access"):
                raise RuntimeError(
                    "X locked this account or wants a verification. Open x.com in Firefox with "
                    f"the profile {self.fp_profile_path} and follow the instructions."
                )

            dialog = self._find_visible(TWITTER_DIALOG_SELECTOR)
            if dialog is not None:
                text_box = self._find_visible(TWITTER_TEXTBOX_SELECTOR, dialog)
                if text_box is not None:
                    return text_box

            text_box = self._find_visible(TWITTER_TEXTBOX_SELECTOR)
            if text_box is not None:
                # The timeline has a composer too, which the dialog covers as soon as it opens
                inline_since = inline_since or time.monotonic()
                if time.monotonic() - inline_since >= self.DIALOG_TIMEOUT:
                    return text_box

            time.sleep(0.2)

        raise RuntimeError(
            "Could not find the text box on the X compose page. Make sure that you are logged "
            f"into X in the Firefox profile {self.fp_profile_path}."
        )

    def _find_post_button(self, text_box: WebElement) -> WebElement:
        """
        Waits until the Post button that belongs to the text box can be pressed.

        Args:
            text_box (WebElement): The text box of the composer

        Returns:
            post_button (WebElement): The Post button

        Raises:
            RuntimeError: If there is no button or it stays disabled
        """
        dialog: Optional[WebElement] = self.browser.execute_script(
            "return arguments[0].closest(arguments[1]);", text_box, TWITTER_DIALOG_SELECTOR
        )
        found: bool = False

        def enabled_button(_) -> Optional[WebElement]:
            nonlocal found
            button = self._find_visible(TWITTER_POST_BUTTON_SELECTOR, dialog)
            if button is None:
                return None
            found = True
            if button.is_enabled() and button.get_attribute("aria-disabled") != "true":
                return button
            return None

        try:
            return WebDriverWait(
                self.browser,
                self.ELEMENT_TIMEOUT,
                poll_frequency=0.2,
                ignored_exceptions=[StaleElementReferenceException],
            ).until(enabled_button)
        except TimeoutException:
            if found:
                raise RuntimeError(
                    "The Post button on X stayed disabled. X did not accept the text, it may be "
                    "too long for this account."
                ) from None
            raise RuntimeError("Could not find the Post button on the X compose page.") from None

    def _read_text(self, text_box: WebElement) -> str:
        """
        Reads the current content of the text box.

        Args:
            text_box (WebElement): The text box of the composer

        Returns:
            text (str): The content without whitespace
        """
        return _without_spaces(
            self.browser.execute_script("return arguments[0].innerText;", text_box) or ""
        )

    def _enter_text(self, text_box: WebElement, body: str) -> None:
        """
        Writes the text into the text box and checks that it arrived completely.

        Args:
            text_box (WebElement): The text box of the composer
            body (str): The text to post

        Returns:
            None

        Raises:
            RuntimeError: If the text box does not contain the text afterwards
        """
        expected: str = _without_spaces(body)

        try:
            text_box.click()
            text_box.send_keys(_get_keys(body))
        except WebDriverException as e:
            if get_verbose():
                warning(f"Typing into the X text box failed, pasting instead: {e.msg}")

        if self._wait_for_text(text_box, expected):
            return

        # Typing can go wrong, e.g. if a suggestion was inserted
        select_all: str = Keys.COMMAND if sys.platform == "darwin" else Keys.CONTROL
        self.browser.execute_script("arguments[0].focus();", text_box)
        text_box.send_keys(select_all + "a" + Keys.NULL)
        text_box.send_keys(Keys.BACKSPACE)
        self.browser.execute_script(
            """
            const event = new ClipboardEvent("paste", { bubbles: true, cancelable: true });
            event.clipboardData.setData("text/plain", arguments[1]);
            arguments[0].dispatchEvent(event);
            """,
            text_box,
            body,
        )

        if self._wait_for_text(text_box, expected):
            return

        # X may render emoji as images, so only letters and digits have to match
        actual: str = self._read_text(text_box)
        letters: str = re.sub(r"\W+", "", expected)
        if letters and re.sub(r"\W+", "", actual) == letters:
            return

        raise RuntimeError("Could not enter the text into the X text box. Nothing was posted.")

    def _wait_for_text(self, text_box: WebElement, expected: str) -> bool:
        """
        Waits shortly until the text box contains the expected text.

        Args:
            text_box (WebElement): The text box of the composer
            expected (str): The expected text without whitespace

        Returns:
            matches (bool): True if the text box contains exactly the expected text
        """
        for _ in range(10):
            if self._read_text(text_box) == expected:
                return True
            time.sleep(0.1)

        return False

    def _read_page_state(self) -> dict:
        """
        Reads what is needed to tell if a post was sent.

        Returns:
            state (dict): "boxes" with the texts of all visible text boxes and "toasts" with
                the text of every notification and whether it links to a sent post
        """
        return self.browser.execute_script(
            """
            const visible = (element) => element.getClientRects().length > 0;
            return {
                boxes: [...document.querySelectorAll(arguments[0])]
                    .filter(visible).map((box) => box.innerText),
                toasts: [...document.querySelectorAll(arguments[1])]
                    .filter(visible).map((toast) => ({
                        text: toast.innerText.trim(),
                        sent: toast.querySelector("a[href*='/status/']") !== null
                    }))
            };
            """,
            TWITTER_TEXTBOX_SELECTOR,
            TWITTER_TOAST_SELECTOR,
        )

    def _wait_for_confirmation(self, typed: str, old_toasts: List[str]) -> None:
        """
        Waits until X confirms the post: with a notification that links to it, or by closing
        the composer without showing an error.

        Args:
            typed (str): The content of the text box before sending
            old_toasts (List[str]): Notifications that were visible before sending

        Returns:
            None

        Raises:
            RuntimeError: If X shows an error or the composer stays open
        """
        closed_since: Optional[float] = None
        toast_since: Optional[float] = None
        toast_text: str = ""
        deadline: float = time.monotonic() + self.CONFIRM_TIMEOUT

        while True:
            state = self._read_page_state()
            now = time.monotonic()

            for toast in state["toasts"]:
                if toast["text"] in old_toasts:
                    continue
                if toast["sent"]:
                    return
                if toast["text"]:
                    toast_since = toast_since or now
                    toast_text = " ".join(toast["text"].split())

            if toast_since and now - toast_since >= self.ERROR_TOAST_TIMEOUT:
                raise RuntimeError(
                    f'X did not confirm the post. It says: "{toast_text}". Check your account '
                    "before you post again."
                )

            if any(_without_spaces(box) == typed for box in state["boxes"]):
                closed_since = None
                if now >= deadline:
                    raise RuntimeError(
                        "X did not send the post, the composer is still open. Nothing was saved."
                    )
            else:
                closed_since = closed_since or now
                if not toast_since and now - closed_since >= self.TOAST_TIMEOUT:
                    return

            time.sleep(0.2)

    def get_posts(self) -> List[dict]:
        """
        Gets the posts from the cache.

        Returns:
            posts (List[dict]): The posts
        """
        account: Optional[dict] = get_account("twitter", self.account_uuid)

        if account is None:
            return []

        return account.get("posts") or []

    def add_post(self, post: dict) -> None:
        """
        Adds a post to the cache.

        Args:
            post (dict): The post to add

        Returns:
            None

        Raises:
            KeyError: If the account is not in the cache
        """

        def append_post(account: dict) -> None:
            account["posts"] = (account.get("posts") or []) + [post]

        update_account("twitter", self.account_uuid, append_post)

    def _build_instructions(self, recent_posts: List[str]) -> tuple[str, str]:
        """
        Builds the prompt for new posts.

        Args:
            recent_posts (List[str]): What the account posted before, newest last

        Returns:
            instructions (tuple[str, str]): The system prompt and the task
        """
        system = (
            "You write posts for an X (Twitter) account, as the person behind it would. "
            "Be specific and concrete, write plainly and never like an advertisement. Do not "
            "invent personal experiences, numbers, studies or quotes."
        )
        if self.persona:
            system += f"\n\nThe voice and style of the account:\n{self.persona}"

        task = (
            f"Generate a Twitter post about: {self.topic} in {get_twitter_language()}. "
            f"The limit is 2 sentences and {COMFORTABLE_LENGTH[1]} characters. "
            "Choose a specific sub-topic of the provided topic. Use no more than one hashtag, "
            "no links and no common phrases like 'game changer' or 'dive in'."
        )
        if recent_posts:
            previous = "\n".join(
                f"- {' '.join(post.split())}" for post in recent_posts[-RECENT_POSTS_IN_PROMPT:]
            )
            task += f"\n\nThese posts are already online, write about something else:\n{previous}"

        return system, task

    def _request_candidates(self, system: str, task: str) -> List[str]:
        """
        Asks the model for several different posts in one request. Small models sometimes
        cannot answer in the needed format, they are asked for a single post then.

        Args:
            system (str): The system prompt
            task (str): What to write

        Returns:
            candidates (List[str]): The cleaned posts, empty if the model wrote nothing

        Raises:
            LLMError: If the model cannot be used
        """
        try:
            reply = generate_json(
                f"{task}\n\nWrite {CANDIDATE_COUNT} versions, each about a different sub-topic. "
                'Answer with a JSON object: {"posts": ["...", "...", "..."]}',
                CANDIDATES_SCHEMA,
                system=system,
            )
            texts = reply["posts"]
        except LLMError as e:
            if get_verbose():
                warning(f"No list of posts from the model, asking for a single one: {e}")
            try:
                texts = [generate_text(f"{task}\n\nOnly return the post.", system=system)]
            except EmptyReplyError:
                texts = []

        return [text for text in map(_clean_candidate, texts) if text]

    def generate_post(self) -> str:
        """
        Generates a post for the Twitter account based on the topic. The model writes
        several ones and the best is taken, see rate_post().

        Returns:
            post (str): The post

        Raises:
            RuntimeError: If the model returns nothing usable
        """
        if get_verbose():
            info("Generating a post...")

        recent_posts = [
            post["content"] for post in self.get_posts()[-RECENT_POSTS:] if post.get("content")
        ]
        system, task = self._build_instructions(recent_posts)

        best, best_penalty = "", 2 * UNUSABLE_PENALTY
        for _ in range(MAX_GENERATION_ATTEMPTS):
            for candidate in self._request_candidates(system, task):
                penalty = rate_post(candidate, recent_posts)
                if penalty < best_penalty:
                    best, best_penalty = candidate, penalty
            if best_penalty < UNUSABLE_PENALTY:
                break

        if not best:
            raise RuntimeError("Failed to generate a post, the model returned no text.")
        if best in recent_posts:
            raise RuntimeError("The model only repeated a post that is already online.")
        if best_penalty >= UNUSABLE_PENALTY:
            warning("The new post is similar to an earlier one, the model had no other idea.")

        if get_verbose():
            info(f"Length of post: {get_tweet_length(best)}")

        return best
