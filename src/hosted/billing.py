"""
Subscriptions with Stripe. Without the settings for it, the hosted version is free.

People pay on pages of Stripe, no card ever reaches this server. What somebody has is always
asked from Stripe: an event only says that something changed, so late, repeated or missing
ones do no harm. The Stripe account may also sell other things. Everything made here carries
the address of this server, and everything without it is ignored.
"""

import hashlib
import hmac
import json
import os
import re
import sys
import threading
import time

from collections import defaultdict
from dataclasses import dataclass, field

import requests

from hosted.limits import Limits
from hosted.store import Store

API_URL = "https://api.stripe.com"
# Fields move between versions, so it does not depend on what the account is set to
API_VERSION = "2025-09-30.clover"
TIMEOUT_SECONDS = (10, 30)

# Events that are older were recorded by somebody
EVENT_SECONDS = 5 * 60
MAX_EVENT_BYTES = 512 * 1024
CHECKOUT_SECONDS = 60 * 60

# Stripe renews a subscription at the end of its month. Until this server knows about it,
# nobody who pays should have to wait.
GRACE_SECONDS = 24 * 60 * 60

ACTIVE_STATUSES = ("active", "trialing")
# Nothing happens anymore with these, and a new subscription is needed
ENDED_STATUSES = ("canceled", "incomplete_expired")

SYMBOLS = {"usd": "$", "eur": "€", "gbp": "£"}


class BillingError(RuntimeError):
    """Raised when Stripe does not do what it should. The details are only for the log."""

    def __init__(self, message: str, code: str = "") -> None:
        """
        Constructor for BillingError Class.

        Args:
            message (str): What happened
            code (str): The error code of Stripe

        Returns:
            None
        """
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class StripeSettings:
    """What the operator sets."""

    price: str
    secret_key: str = field(repr=False)
    webhook_secret: str = field(repr=False)
    # Stripe Tax adds the taxes to the price. It has to be set up there first.
    has_tax: bool = False

    @classmethod
    def from_environment(cls) -> "StripeSettings | None":
        """
        Reads the settings from the environment.

        Returns:
            stripe (StripeSettings | None): The settings, None if the server is free

        Raises:
            BillingError: If they are not complete
        """
        names = {"price": "PRICE", "secret_key": "SECRET_KEY", "webhook_secret": "WEBHOOK_SECRET"}
        values = {key: os.environ.get(f"MPV2_STRIPE_{name}", "").strip() for key, name in names.items()}
        if not any(values.values()):
            return None
        for key, prefixes in (("price", ("price_",)), ("secret_key", ("sk_", "rk_")), ("webhook_secret", ("whsec_",))):
            if not values[key].startswith(prefixes):
                raise BillingError(f"MPV2_STRIPE_{names[key]} is missing or wrong. It starts with {' or '.join(prefixes)}.")
        return cls(**values, has_tax=os.environ.get("MPV2_STRIPE_TAX", "").strip() == "1")


def _flatten(values: dict, prefix: str = "") -> dict[str, str]:
    """
    Writes nested values like Stripe wants them: "items[0][price]".

    Args:
        values (dict): The values
        prefix (str): The name of the value they belong to

    Returns:
        fields (dict[str, str]): The fields of the form
    """
    fields = {}
    for key, value in values.items():
        name = f"{prefix}[{key}]" if prefix else str(key)
        if isinstance(value, list):
            value = dict(enumerate(value))
        if isinstance(value, dict):
            fields |= _flatten(value, name)
        else:
            fields[name] = str(value).lower() if isinstance(value, bool) else str(value)
    return fields


def check_signature(payload: bytes, header: str, secret: str) -> bool:
    """
    Checks that an event comes from Stripe and is new.

    Args:
        payload (bytes): The body of the request
        header (str): The header Stripe-Signature
        secret (str): The secret of the webhook

    Returns:
        is_valid (bool): Whether it can be trusted
    """
    parts = [part.strip().partition("=") for part in header.split(",")]
    times = [value for name, _, value in parts if name == "t"]
    if len(times) != 1 or not times[0].isdecimal() or abs(time.time() - int(times[0])) > EVENT_SECONDS:
        return False
    expected = hmac.new(secret.encode(), times[0].encode() + b"." + payload, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(value.encode(), expected.encode()) for name, _, value in parts if name == "v1")


class Billing:
    """Sells the subscription and knows who has one."""

    def __init__(self, stripe: StripeSettings, limits: Limits, store: Store) -> None:
        """
        Constructor for Billing Class.

        Args:
            stripe (StripeSettings): The settings of the operator
            limits (Limits): The settings of the server
            store (Store): The users

        Returns:
            None
        """
        self._stripe = stripe
        self._limits = limits
        self._store = store
        self._price: dict | None = None
        # So that two clicks do not become two subscriptions
        self._selling: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)

    def _request(self, method: str, path: str, **values) -> dict:
        """
        Sends a request to Stripe.

        Args:
            method (str): The HTTP method
            path (str): The path after /v1/
            **values: The parameters

        Returns:
            answer (dict): The object

        Raises:
            BillingError: If it did not work
        """
        fields = _flatten(values)
        try:
            response = requests.request(
                method, f"{API_URL}/v1/{path}", timeout=TIMEOUT_SECONDS, allow_redirects=False,
                headers={"Authorization": f"Bearer {self._stripe.secret_key}", "Stripe-Version": API_VERSION},
                **({"params": fields} if method == "GET" else {"data": fields}),
            )
            answer = response.json()
        except (requests.RequestException, ValueError) as err:
            raise BillingError(f"Stripe does not answer {method} {path}: {type(err).__name__}") from err
        if not response.ok:
            error = answer.get("error") or {}
            code = error.get("code") or error.get("type") or ""
            raise BillingError(f"{method} {path}: {response.status_code} {code} {error.get('message', '')}", code)
        return answer

    # What it costs

    def load_price(self) -> dict:
        """
        Asks Stripe what the subscription costs.

        Returns:
            price (dict): "text" like "$29", "interval", "shorts" and "has_tax"

        Raises:
            BillingError: If there is no such price, or it is not a subscription
        """
        answer = self._request("GET", f"prices/{self._stripe.price}")
        interval = (answer.get("recurring") or {}).get("interval")
        amount, currency = answer.get("unit_amount"), answer.get("currency", "")
        if not interval or not amount or not answer.get("active"):
            raise BillingError("MPV2_STRIPE_PRICE must be an active price that repeats.")
        number = f"{amount / 100:,.2f}".removesuffix(".00")
        text = f"{SYMBOLS[currency]}{number}" if currency in SYMBOLS else f"{number} {currency.upper()}"
        # What the pages say has to be what people pay
        if self._stripe.has_tax and answer.get("tax_behavior") == "inclusive":
            raise BillingError("MPV2_STRIPE_PRICE includes the taxes, but they are added on top. Use another price.")
        self._price = self._describe(text, interval)
        return self._price

    def _describe(self, text: str, interval: str) -> dict:
        """
        Puts together what the pages say about the price.

        Args:
            text (str): The amount
            interval (str): How often it is paid

        Returns:
            price (dict): See load_price()
        """
        return {
            "text": text, "interval": interval, "shorts": self._limits.shorts_per_month, "has_tax": self._stripe.has_tax,
        }

    def describe_price(self) -> dict:
        """
        Gets what the pages say about the price.

        Returns:
            price (dict): See load_price(). "text" is empty if Stripe did not answer yet.
        """
        return self._price or self._describe("", "month")

    # Who has it

    def get_period(self, user_id: str) -> dict | None:
        """
        Gets the month a user has paid for.

        Args:
            user_id (str): The ID of the user

        Returns:
            period (dict | None): "starts" and "ends", None without a running subscription
        """
        found = self._store.get_subscription(user_id)
        if found and found["status"] in ACTIVE_STATUSES and time.time() < found["ends"] + GRACE_SECONDS:
            return found
        return None

    def describe(self, user_id: str) -> dict:
        """
        Gets what a user sees of the own subscription.

        Args:
            user_id (str): The ID of the user

        Returns:
            plan (dict): For the page
        """
        found = self._store.get_subscription(user_id)
        return {
            "is_active": self.get_period(user_id) is not None,
            # The card was refused. Stripe tries again, or the user changes it.
            "is_unpaid": bool(found) and found["status"] not in (*ACTIVE_STATUSES, *ENDED_STATUSES),
            "is_ending": bool(found and found["is_ending"]),
            "ends": found["ends"] if found else 0,
            "shorts": self._store.get_period_count(user_id, found["starts"]) if found else 0,
            "shorts_per_month": self._limits.shorts_per_month,
        }

    def _save(self, subscription: dict) -> None:
        """
        Remembers what Stripe says about a subscription.

        Args:
            subscription (dict): The subscription, as Stripe answered

        Returns:
            None
        """
        metadata = subscription.get("metadata") or {}
        user_id, status = metadata.get("mpv2_user", ""), subscription["status"]
        if metadata.get("mpv2_site") != self._limits.host:
            return
        if self._store.get_user(user_id) is None:
            if status not in ENDED_STATUSES:
                # Paid while the account was being deleted
                self._request("DELETE", f"subscriptions/{subscription['id']}")
                print(f"Ended {subscription['id']}, its user is gone. Look if a refund is due.", file=sys.stderr)
            return

        before = self._store.get_subscription(user_id)
        if before and before["subscription"] != subscription["id"] and before["status"] not in ENDED_STATUSES:
            if status not in ENDED_STATUSES:
                print(f"One user has {before['subscription']} and {subscription['id']}. End one of them.", file=sys.stderr)
            if status not in ACTIVE_STATUSES or before["status"] in ACTIVE_STATUSES:
                return
        item = subscription["items"]["data"][0]
        self._store.save_subscription(
            user_id, subscription=subscription["id"], customer=subscription["customer"], status=status,
            starts=item["current_period_start"], ends=item["current_period_end"],
            is_ending=bool(subscription.get("cancel_at_period_end") or subscription.get("cancel_at")),
        )

    def refresh(self, user_id: str) -> None:
        """
        Asks Stripe about the subscription of a user.

        Args:
            user_id (str): The ID of the user

        Returns:
            None

        Raises:
            BillingError: If Stripe does not answer
        """
        if found := self._store.get_subscription(user_id):
            self._save(self._request("GET", f"subscriptions/{found['subscription']}"))

    def tidy(self) -> None:
        """
        Looks for renewals that no event told about, and for the price if it is not known.

        Returns:
            None
        """
        try:
            if self._price is None:
                self.load_price()
            for user_id in self._store.list_overdue(int(time.time()), ENDED_STATUSES):
                self.refresh(user_id)
        except BillingError as err:
            print(f"Could not look after the subscriptions: {err}", file=sys.stderr)

    # Buying and leaving

    def start_checkout(self, user_id: str) -> str:
        """
        Opens a page of Stripe where a user can subscribe.

        Args:
            user_id (str): The ID of the user

        Returns:
            url (str): The address of the page, or of the page to manage a subscription that
                the user has already

        Raises:
            BillingError: If Stripe does not answer
        """
        user = self._store.get_user(user_id)
        with self._selling[user_id]:
            self._close_checkout(user_id)
            found = self._store.get_subscription(user_id)
            if found and found["status"] not in ENDED_STATUSES:
                return self.open_portal(user_id)

            taxes = {}
            if self._stripe.has_tax:
                # Companies can enter their VAT number, what that changes is up to Stripe Tax
                taxes = {"automatic_tax": {"enabled": True}, "tax_id_collection": {"enabled": True}}
                if found:
                    taxes["customer_update"] = {"address": "auto", "name": "auto"}
            marks = {"mpv2_site": self._limits.host, "mpv2_user": user_id}
            answer = self._request(
                "POST", "checkout/sessions", mode="subscription",
                line_items=[{"price": self._stripe.price, "quantity": 1}],
                client_reference_id=user_id, metadata=marks, subscription_data={"metadata": marks},
                success_url=f"{self._limits.public_url}/app#/plan/paid",
                cancel_url=f"{self._limits.public_url}/app#/plan",
                expires_at=int(time.time()) + CHECKOUT_SECONDS,
                **({"customer": found["customer"]} if found else {"customer_email": user["email"]}),
                branding_settings=self._get_branding(), **taxes,
            )
            self._store.set_note(f"checkout {user_id}", answer["id"])
        return answer["url"]

    def _get_branding(self) -> dict:
        """
        Gets how the page for paying looks. Without this, it shows the name and the logo of the
        account, which may belong to another product.

        Returns:
            branding (dict): For the checkout
        """
        return {
            "display_name": "MoneyPrinter",
            "icon": {"type": "url", "url": f"{self._limits.public_url}/landing/media/icon.png"},
            "background_color": "#ffc61a", "button_color": "#141416",
            "border_style": "pill", "font_family": "inter",
        }

    def _close_checkout(self, user_id: str) -> None:
        """
        Closes a page of Stripe that was opened before, so that nobody pays twice. If it was
        paid already, that is remembered.

        Args:
            user_id (str): The ID of the user

        Returns:
            None

        Raises:
            BillingError: If somebody could still pay there
        """
        status = self.confirm(user_id)
        if status != "open":
            return
        checkout = self._store.get_note(f"checkout {user_id}")
        try:
            self._request("POST", f"checkout/sessions/{checkout}/expire")
        except BillingError:
            # Maybe it was paid or got too old in this very moment
            if self.confirm(user_id) == "open":
                raise
        self._store.set_note(f"checkout {user_id}", "")

    def confirm(self, user_id: str) -> str:
        """
        Looks if the last checkout of a user was paid. Events may arrive later.

        Args:
            user_id (str): The ID of the user

        Returns:
            status (str): "open", "complete" or "expired", empty if there is none

        Raises:
            BillingError: If Stripe does not answer
        """
        checkout = self._store.get_note(f"checkout {user_id}")
        if not checkout:
            return ""
        answer = self._request("GET", f"checkout/sessions/{checkout}")
        if answer.get("status") == "complete" and answer.get("subscription"):
            self._save(self._request("GET", f"subscriptions/{answer['subscription']}"))
            self._store.set_note(f"checkout {user_id}", "")
        return answer.get("status") or ""

    def _get_portal(self) -> str:
        """
        Gets the settings for the page of Stripe where users manage their subscription. The
        account may have others for other products, which offer the wrong plans.

        Returns:
            configuration (str): The ID
        """
        name = "portal 2"
        if known := self._store.get_note(name):
            return known
        answer = self._request(
            "POST", "billing_portal/configurations",
            business_profile={"headline": "MoneyPrinter"},
            default_return_url=f"{self._limits.public_url}/app#/plan",
            metadata={"mpv2_site": self._limits.host},
            features={
                "customer_update": {"enabled": True, "allowed_updates": ["address", "name", "tax_id"]},
                "invoice_history": {"enabled": True},
                "payment_method_update": {"enabled": True},
                "subscription_cancel": {"enabled": True, "mode": "at_period_end"},
            },
        )
        self._store.set_note(name, answer["id"])
        return answer["id"]

    def open_portal(self, user_id: str) -> str:
        """
        Opens the page of Stripe for cards, invoices and cancelling.

        Args:
            user_id (str): The ID of the user, who must have had a subscription

        Returns:
            url (str): The address of the page

        Raises:
            BillingError: If Stripe does not answer
        """
        found = self._store.get_subscription(user_id)
        if found is None:
            raise BillingError("This user has no subscription.")
        return self._request(
            "POST", "billing_portal/sessions", customer=found["customer"], configuration=self._get_portal(),
            return_url=f"{self._limits.public_url}/app#/plan/back",
        )["url"]

    def end(self, user_id: str) -> None:
        """
        Ends the subscription of a user right away, before the account is deleted or blocked.

        Args:
            user_id (str): The ID of the user

        Returns:
            None

        Raises:
            BillingError: If it may still cost something
        """
        with self._selling[user_id]:
            self._close_checkout(user_id)
            found = self._store.get_subscription(user_id)
            if not found or found["status"] in ENDED_STATUSES:
                return
            try:
                self._request("DELETE", f"subscriptions/{found['subscription']}")
            except BillingError as err:
                if err.code != "resource_missing":
                    raise
            self._store.save_subscription(user_id, **{**found, "status": "canceled"})

    # Events

    def handle_event(self, payload: bytes, signature: str) -> bool:
        """
        Handles a message from Stripe.

        Args:
            payload (bytes): The body of the request
            signature (str): The header Stripe-Signature

        Returns:
            is_valid (bool): False if it does not come from Stripe

        Raises:
            BillingError: If Stripe should send it again
        """
        if not check_signature(payload, signature, self._stripe.webhook_secret):
            return False
        try:
            event = json.loads(payload)
            found, kind = event["data"]["object"], event["type"]
            is_ours = (found.get("metadata") or {}).get("mpv2_site") == self._limits.host
        except (ValueError, KeyError, TypeError, AttributeError) as err:
            raise BillingError("An event cannot be read.") from err
        if not is_ours:
            return True

        if kind == "checkout.session.completed":
            subscription = found.get("subscription")
        elif kind.startswith("customer.subscription."):
            subscription = found.get("id")
        else:
            return True
        if isinstance(subscription, str) and re.fullmatch(r"\w+", subscription):
            self._save(self._request("GET", f"subscriptions/{subscription}"))
        return True
