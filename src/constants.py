"""
This file contains all the constants used in the program.
"""

# Twitter Section
TWITTER_COMPOSE_URL = "https://x.com/compose/post"
TWITTER_MAX_LENGTH = 280
TWITTER_DIALOG_SELECTOR = "[role='dialog']"
# The tag names changed before (div -> button), so only the test ids are used
TWITTER_TEXTBOX_SELECTOR = "[data-testid='tweetTextarea_0'][role='textbox'], [data-testid='tweetTextarea_0'] [role='textbox']"
TWITTER_POST_BUTTON_SELECTOR = "[data-testid='tweetButton'], [data-testid='tweetButtonInline']"
TWITTER_TOAST_SELECTOR = "[data-testid='toast']"

OPTIONS = [
    "YouTube Shorts Automation",
    "Twitter Bot",
    "Affiliate Marketing",
    "Outreach",
    "Drafts",
    "Open Dashboard",
    "Quit"
]

TWITTER_OPTIONS = [
    "Post something",
    "Show all Posts",
    "Setup CRON Job",
    "Quit"
]

TWITTER_CRON_OPTIONS = [
    "Once a day",
    "Twice a day",
    "Thrice a day",
    "At other times",
    "Remove the CRON Job",
    "Quit"
]

YOUTUBE_OPTIONS = [
    "Upload Short",
    "Upload Short with custom topic",
    "Show all Shorts",
    "Setup CRON Job",
    "Quit"
]

YOUTUBE_CRON_OPTIONS = [
    "Once a day",
    "Twice a day",
    "Thrice a day",
    "At other times",
    "Remove the CRON Job",
    "Quit"
]

DRAFT_OPTIONS = [
    "Show details",
    "Publish",
    "Edit title and description",
    "Delete",
    "Quit"
]

# YouTube Section
CHECK_STUDIO_MESSAGE = (
    "The video may be online already, so check YouTube Studio before you publish it again."
)
YOUTUBE_STUDIO_URL = "https://studio.youtube.com"
YOUTUBE_FILE_INPUT_SELECTOR = "ytcp-uploads-file-picker input[type='file']"
YOUTUBE_TEXTBOX_ID = "textbox"
YOUTUBE_TITLE_SELECTOR = "#title-textarea #textbox"
YOUTUBE_DESCRIPTION_SELECTOR = "#description-textarea #textbox"
YOUTUBE_SUGGESTION_SELECTOR = "[id^='social-suggestion-']"
YOUTUBE_MADE_FOR_KIDS_NAME = "VIDEO_MADE_FOR_KIDS_MFK"
YOUTUBE_NOT_MADE_FOR_KIDS_NAME = "VIDEO_MADE_FOR_KIDS_NOT_MFK"
YOUTUBE_NEXT_BUTTON_ID = "next-button"
YOUTUBE_DONE_BUTTON_ID = "done-button"
YOUTUBE_UPLOAD_PROGRESS_SELECTOR = "ytcp-video-upload-progress"
YOUTUBE_UPLOAD_ERROR_SELECTOR = "ytcp-uploads-dialog .error-short"
YOUTUBE_VIDEO_LINK_SELECTOR = "ytcp-video-info a[href], a.ytcp-video-info[href]"
YOUTUBE_PUBLISH_ANYWAY_SELECTOR = "ytcp-prechecks-warning-dialog #secondary-action-button"
YOUTUBE_VIDEO_ROW_SELECTOR = "ytcp-video-row"

# Amazon Section (AFM)
AMAZON_PRODUCT_TITLE_ID = "productTitle"
AMAZON_FEATURE_BULLETS_ID = "feature-bullets"
AMAZON_CAPTCHA_SELECTOR = "form[action*='validateCaptcha'], #captchacharacters"
