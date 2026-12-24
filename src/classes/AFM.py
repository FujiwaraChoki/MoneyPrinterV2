from typing import List, Optional
from urllib.parse import urlparse
from selenium import webdriver
from selenium.common.exceptions import TimeoutException, WebDriverException
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from browser import create_firefox, quit_browser
from config import get_verbose
from constants import (
    AMAZON_CAPTCHA_SELECTOR,
    AMAZON_FEATURE_BULLETS_ID,
    AMAZON_PRODUCT_TITLE_ID,
)
from llm_provider import generate_text
from status import info
from .Twitter import Twitter


def is_valid_affiliate_link(link: str) -> bool:
    """
    Checks whether a link can be opened in a browser.

    Args:
        link (str): The affiliate link

    Returns:
        valid (bool): True for a full http(s) URL
    """
    try:
        parsed_link = urlparse(link)
    except ValueError:
        return False

    return parsed_link.scheme in ("http", "https") and bool(parsed_link.netloc)


class AffiliateMarketing:
    """
    This class will be used to handle all the affiliate marketing related operations.
    """

    # Seconds
    PRODUCT_TIMEOUT: float = 15

    def __init__(
        self,
        affiliate_link: str,
        fp_profile_path: str,
        twitter_account_uuid: str,
        account_nickname: str,
        topic: str,
    ) -> None:
        """
        Initializes the Affiliate Marketing class.

        Args:
            affiliate_link (str): The affiliate link
            fp_profile_path (str): The path to the Firefox profile
            twitter_account_uuid (str): The Twitter account UUID
            account_nickname (str): The account nickname
            topic (str): The topic of the product

        Returns:
            None
        """
        # Set the affiliate link
        self.affiliate_link: str = affiliate_link.strip()

        if not is_valid_affiliate_link(self.affiliate_link):
            raise ValueError(
                f"Affiliate link is invalid. Expected a full URL, got: {self.affiliate_link}"
            )

        self._fp_profile_path: str = fp_profile_path

        # Set the Twitter account UUID
        self.account_uuid: str = twitter_account_uuid

        # Set the Twitter account nickname
        self.account_nickname: str = account_nickname

        # Set the Twitter topic
        self.topic: str = topic

        self.browser: Optional[webdriver.Firefox] = None
        self.product_title: str = ""
        self.features: List[str] = []
        self.pitch: str = ""

        # Scrape the product information
        self.scrape_product_information()

    def scrape_product_information(self) -> None:
        """
        This method will be used to scrape the product
        information from the affiliate link.

        Raises:
            RuntimeError: If the page does not show a product
        """
        try:
            if self.browser is None:
                self.browser = create_firefox(self._fp_profile_path)

            # Open the affiliate link
            self.browser.get(self.affiliate_link)

            # Get the product name
            self.product_title = self._get_product_title()

            # Get the features of the product, collapsed ones have no visible text
            bullets = self.browser.find_elements(
                By.CSS_SELECTOR, f"#{AMAZON_FEATURE_BULLETS_ID} li"
            )
            texts = [
                " ".join((bullet.get_attribute("textContent") or "").split())
                for bullet in bullets
            ]
            self.features = [text for text in texts if text]
        except WebDriverException as e:
            raise RuntimeError(
                f"Could not read the product page {self.affiliate_link}: "
                f"{e.msg or type(e).__name__}"
            ) from e
        finally:
            # Posting needs the same Firefox profile, which only one browser can use
            self.quit()

        if get_verbose():
            info(f"Product Title: {self.product_title}")
            info(f"Features: {self.features}")

    def _get_product_title(self) -> str:
        """
        Waits for the product title of the opened page.

        Returns:
            title (str): The product title

        Raises:
            RuntimeError: If there is no title, for example because of a captcha
        """
        title_locator = (By.ID, AMAZON_PRODUCT_TITLE_ID)
        captcha_locator = (By.CSS_SELECTOR, AMAZON_CAPTCHA_SELECTOR)

        try:
            WebDriverWait(self.browser, self.PRODUCT_TIMEOUT).until(
                EC.any_of(
                    EC.presence_of_element_located(title_locator),
                    EC.presence_of_element_located(captcha_locator),
                )
            )
        except TimeoutException:
            pass

        for element in self.browser.find_elements(*title_locator):
            title = " ".join((element.get_attribute("textContent") or "").split())
            if title:
                return title

        if self.browser.find_elements(*captcha_locator):
            raise RuntimeError(
                "Amazon shows a captcha instead of the product. Open the link in Firefox with "
                f"the profile {self._fp_profile_path}, solve the captcha and try again."
            )

        raise RuntimeError(
            f"No product title found at {self.browser.current_url} (page title: "
            f'"{self.browser.title}"). Check that the affiliate link opens an Amazon product '
            "page and that the product still exists."
        )

    def generate_response(self, prompt: str) -> str:
        """
        This method will be used to generate the response for the user.

        Args:
            prompt (str): The prompt for the user.

        Returns:
            response (str): The response for the user.
        """
        return generate_text(prompt)

    def generate_pitch(self) -> str:
        """
        This method will be used to generate a pitch for the product.

        Returns:
            pitch (str): The pitch for the product.
        """
        features: str = "\n".join(f"- {feature}" for feature in self.features)

        # Generate the response
        pitch: str = (
            self.generate_response(
                "I want to promote this product on Twitter. Generate a brief pitch about this "
                "product with at most 200 characters, return nothing else except the pitch. "
                f'Information:\nTitle: "{self.product_title}"\nFeatures:\n{features or "unknown"}'
            )
            + "\nYou can buy the product here: "
            + self.affiliate_link
        )

        self.pitch = pitch

        # Return the response
        return pitch

    def share_pitch(self, where: str) -> None:
        """
        This method will be used to share the pitch on the specified platform.

        Args:
            where (str): The platform where the pitch will be shared.

        Raises:
            ValueError: If the platform is not supported
        """
        if where != "twitter":
            raise ValueError(f"Unsupported platform '{where}'. Expected 'twitter'.")

        if not self.pitch:
            self.generate_pitch()

        # Twitter opens the same Firefox profile
        self.quit()

        # Initialize the Twitter class
        twitter: Twitter = Twitter(
            self.account_uuid,
            self.account_nickname,
            self._fp_profile_path,
            self.topic,
        )

        # Share the pitch
        try:
            twitter.post(self.pitch)
        finally:
            twitter.quit()

    def quit(self) -> None:
        """
        This method will be used to quit the browser, if it is running.
        """
        browser, self.browser = self.browser, None
        quit_browser(browser)
