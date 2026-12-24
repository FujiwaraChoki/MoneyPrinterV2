"""Subscriptions with a made up Stripe: who may make Shorts, and that nobody pays for nothing."""
import hashlib
import hmac
import json
import re
import threading
import time

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

import pytest

from test_hosted import (  # noqa: F401 (fixtures)
    PASSWORD, URL, Visitor, add_channel, finish, get_dashboard, inbox, join, make_app, make_short, wait_for_jobs,
)

from hosted import billing
from hosted.billing import BillingError, StripeSettings, _flatten, check_signature

SECRET = "whsec_test"
MONTH = 30 * 24 * 60 * 60


class Stripe(BaseHTTPRequestHandler):
    """Knows as much of Stripe as the server uses."""

    def log_message(self, *_):
        pass

    def answer(self, status, content):
        body = json.dumps(content).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_request(self):
        shop, url = self.server, urlsplit(self.path)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        values = dict(parse_qsl(body or url.query, keep_blank_values=True))
        path = url.path.removeprefix("/v1/")
        shop.requests.append((self.command, path, values))
        assert self.headers["Authorization"] == "Bearer sk_test_1" and self.headers["Stripe-Version"]
        if shop.is_broken:
            return self.answer(500, {"error": {"type": "api_error", "message": "secret details"}})
        if path == "prices/price_1":
            return self.answer(200, shop.price)
        if path == "checkout/sessions":
            name = f"cs_{len(shop.checkouts) + 1}"
            shop.checkouts[name] = {"id": name, "status": "open", "url": f"https://pay.example/{name}", "values": values}
            if shop.checkout_url:
                shop.checkouts[name]["url"] = shop.checkout_url
                shop.pay(name)
            return self.answer(200, shop.checkouts[name])
        if match := re.fullmatch(r"checkout/sessions/(\w+)(/expire)?", path):
            checkout = shop.checkouts[match[1]]
            if match[2]:
                if shop.pays_at_the_last_moment:
                    shop.pay(match[1])
                if checkout["status"] != "open":
                    return self.answer(400, {"error": {"type": "invalid_request_error", "message": "not open"}})
                checkout["status"] = "expired"
            return self.answer(200, checkout)
        if match := re.fullmatch(r"subscriptions/(\w+)", path):
            if match[1] not in shop.subscriptions:
                return self.answer(404, {"error": {"code": "resource_missing"}})
            if self.command == "DELETE":
                shop.subscriptions[match[1]]["status"] = "canceled"
            return self.answer(200, shop.subscriptions[match[1]])
        if path == "billing_portal/configurations":
            return self.answer(200, {"id": "bpc_1"})
        if path == "billing_portal/sessions":
            return self.answer(200, {"url": "https://pay.example/portal"})
        return self.answer(404, {"error": {"code": "unknown"}})

    do_GET = do_POST = do_DELETE = handle_request


class Shop(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Stripe)
        self.requests, self.checkouts, self.subscriptions = [], {}, {}
        # Set by a browser, which pays by opening it
        self.checkout_url = ""
        self.is_broken = self.pays_at_the_last_moment = False
        self.price = {"active": True, "unit_amount": 2900, "currency": "usd", "recurring": {"interval": "month"}}

    def pay(self, checkout, starts=None):
        """What happens at Stripe when somebody enters a card."""
        entry, starts = self.checkouts[checkout], starts or int(time.time()) - 60
        marks = {key: entry["values"][f"subscription_data[metadata][{key}]"] for key in ("mpv2_site", "mpv2_user")}
        name = checkout.replace("cs", "sub")
        entry |= {"status": "complete", "subscription": name, "metadata": marks}
        self.subscriptions[name] = {
            "id": name, "customer": "cus_1", "status": "active", "metadata": marks, "cancel_at_period_end": False,
            "items": {"data": [{"current_period_start": starts, "current_period_end": starts + MONTH}]},
        }
        return self.subscriptions[name]

    def count(self, method, path):
        return sum(entry[:2] == (method, path) for entry in self.requests)


@pytest.fixture
def shop(monkeypatch):
    server = Shop()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(billing, "API_URL", f"http://127.0.0.1:{server.server_port}")
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def make_paid_app(make_app, shop, monkeypatch):  # noqa: F811
    from hosted import server

    original = server.HostedApp.__init__
    stripe = StripeSettings("price_1", "sk_test_1", SECRET)
    monkeypatch.setattr(server.HostedApp, "__init__",
                        lambda self, limits, mailer: original(self, limits, mailer, None, stripe))
    return make_app


@pytest.fixture
def app(make_paid_app):
    return make_paid_app()


def send_event(app, kind, content, secret=SECRET, when=None):
    payload = json.dumps({"type": kind, "data": {"object": content}}).encode()
    when = when or int(time.time())
    signature = hmac.new(secret.encode(), f"{when}.".encode() + payload, hashlib.sha256).hexdigest()
    return Visitor(app).client.post("/api/billing/events", content=payload, headers={
        "Stripe-Signature": f"t={when},v1=00,v1={signature}"})


def subscribe(app, shop, visitor):
    url = visitor.post("/api/billing/checkout").json()["url"]
    subscription = shop.pay(url.rpartition("/")[2])
    assert visitor.post("/api/billing/refresh").json()["plan"]["is_active"]
    return subscription


def test_a_short_needs_a_subscription(app, shop, join, finish):  # noqa: F811
    ann = join(app)
    channel = add_channel(ann)
    response = make_short(ann, channel)
    assert response.status_code == 402 and "subscription" in response.json()["error"]

    url = ann.post("/api/billing/checkout").json()["url"]
    assert url == "https://pay.example/cs_1"
    values = shop.checkouts["cs_1"]["values"]
    assert values["line_items[0][price]"] == "price_1" and values["customer_email"] == "ann@example.com"
    assert values["success_url"] == f"{URL}/app#/plan/paid" and "automatic_tax[enabled]" not in values
    assert values["branding_settings[display_name]"] == "MoneyPrinter"
    assert Visitor(app).get(values["branding_settings[icon][url]"].removeprefix(URL)).headers["content-type"] == "image/png"
    # Coming back without paying changes nothing
    assert not ann.post("/api/billing/refresh").json()["plan"]["is_active"]

    shop.pay("cs_1")
    plan = ann.post("/api/billing/refresh").json()["plan"]
    assert plan["is_active"] and (plan["shorts"], plan["shorts_per_month"]) == (0, 60)
    assert make_short(ann, channel).status_code == 200
    wait_for_jobs(app)
    assert ann.get("/api/usage").json()["plan"]["shorts"] == 1


def test_the_event_is_enough(app, shop, join):  # noqa: F811
    ann = join(app)
    ann.post("/api/billing/checkout")
    subscription = shop.pay("cs_1")
    # The event may be old, what counts is what Stripe says now
    assert send_event(app, "checkout.session.completed", shop.checkouts["cs_1"]).status_code == 200
    assert ann.get("/api/usage").json()["plan"]["is_active"]
    subscription["cancel_at_period_end"] = True
    send_event(app, "customer.subscription.updated", {**subscription, "cancel_at_period_end": False})
    assert ann.get("/api/usage").json()["plan"]["is_ending"]
    subscription["status"] = "past_due"
    send_event(app, "customer.subscription.updated", subscription)
    plan = ann.get("/api/usage").json()["plan"]
    assert plan["is_unpaid"] and not plan["is_active"]
    subscription["status"] = "canceled"
    send_event(app, "customer.subscription.deleted", subscription)
    plan = ann.get("/api/usage").json()["plan"]
    assert not plan["is_unpaid"] and not plan["is_active"]


def test_forged_old_and_foreign_events_do_nothing(app, shop, join, capsys):  # noqa: F811
    ann = join(app)
    ann.post("/api/billing/checkout")
    subscription = shop.pay("cs_1")
    before = len(shop.requests)
    assert send_event(app, "customer.subscription.updated", subscription, secret="whsec_wrong").status_code == 400
    assert send_event(app, "customer.subscription.updated", subscription, when=int(time.time()) - 900).status_code == 400
    assert not check_signature(b"{}", "", SECRET) and not check_signature(b"{}", "t=x,v1=y", SECRET)
    assert Visitor(app).client.post("/api/billing/events", content=b"x" * 600_000).status_code == 413
    # Another product in the same Stripe account
    for metadata in ({}, None, {"mpv2_site": "other.example.com", "mpv2_user": subscription["metadata"]["mpv2_user"]}):
        assert send_event(app, "customer.subscription.updated", {"id": "sub_9", "metadata": metadata}).status_code == 200
    assert len(shop.requests) == before
    assert not ann.get("/api/usage").json()["plan"]["is_active"]
    shop.is_broken = True
    assert send_event(app, "customer.subscription.updated", subscription).status_code == 500


def test_the_month_has_an_end(make_paid_app, shop, join, finish):  # noqa: F811
    app = make_paid_app(shorts_per_month=2, shorts_per_day=9, shorts_waiting=9)
    ann = join(app)
    channel = add_channel(ann)
    subscription = subscribe(app, shop, ann)
    make_short(ann, channel, "broken")
    wait_for_jobs(app)
    assert ann.get("/api/usage").json()["plan"]["shorts"] == 0
    for _ in range(2):
        assert make_short(ann, channel).status_code == 200
        wait_for_jobs(app)
    response = make_short(ann, channel)
    assert response.status_code == 429 and "this month" in response.json()["error"]

    # A renewal without an event is found when tidying up
    period = subscription["items"]["data"][0]
    app.store._run("UPDATE subscriptions SET ends = ?", int(time.time()) - 5)
    period["current_period_start"] += 50
    app.workspaces.tidy()
    assert ann.get("/api/usage").json()["plan"]["shorts"] == 0
    assert make_short(ann, channel).status_code == 200
    # Without any news, it ends after a day
    app.store._run("UPDATE subscriptions SET ends = ?", int(time.time()) - 2 * 86400)
    assert not ann.get("/api/usage").json()["plan"]["is_active"]


def test_nobody_pays_twice(app, shop, join):  # noqa: F811
    ann = join(app)
    ann.post("/api/billing/checkout")
    assert ann.post("/api/billing/checkout").json()["url"].endswith("cs_2")
    assert shop.checkouts["cs_1"]["status"] == "expired"
    # Paid in the other tab
    shop.pay("cs_2")
    assert ann.post("/api/billing/checkout").json()["url"] == "https://pay.example/portal"
    assert len(shop.checkouts) == 2
    assert ann.post("/api/billing/portal").json()["url"] == "https://pay.example/portal"
    assert shop.count("POST", "billing_portal/configurations") == 1


def test_a_payment_while_the_old_page_is_closed_counts(app, shop, join):  # noqa: F811
    ann = join(app)
    ann.post("/api/billing/checkout")
    shop.pays_at_the_last_moment = True
    assert ann.post("/api/billing/checkout").json()["url"] == "https://pay.example/portal"
    assert ann.get("/api/usage").json()["plan"]["is_active"] and len(shop.checkouts) == 1


def test_a_deleted_account_costs_nothing(app, shop, join, capsys):  # noqa: F811
    ann = join(app)
    subscription = subscribe(app, shop, ann)
    shop.is_broken = True
    response = ann.post("/api/user/delete", {"password": PASSWORD})
    assert response.status_code == 502 and "secret" not in response.text
    assert "secret details" in capsys.readouterr().err
    assert ann.get("/api/usage").status_code == 200 and subscription["status"] == "active"
    shop.is_broken = False
    assert ann.post("/api/user/delete", {"password": PASSWORD}).status_code == 200
    assert subscription["status"] == "canceled" and app.store.list_users() == []

    # Somebody who pays on a page that was still open gets it ended as well
    subscription["status"] = "active"
    send_event(app, "customer.subscription.updated", subscription)
    assert subscription["status"] == "canceled"
    assert "refund" in capsys.readouterr().err


def test_an_open_checkout_is_closed_with_the_account(app, shop, join):  # noqa: F811
    ann = join(app)
    ann.post("/api/billing/checkout")
    assert ann.post("/api/user/delete", {"password": PASSWORD}).status_code == 200
    assert shop.checkouts["cs_1"]["status"] == "expired"


def test_the_pages_know_the_price(app, shop, make_app):  # noqa: F811
    visitor = Visitor(app)
    assert "A subscription for 60 Shorts" in visitor.get("/").text
    app.workspaces.tidy()
    text = visitor.get("/").text
    assert "$29 a month for 60 Shorts. Cancel anytime." in text and "Free, up to" not in text and "<!--" not in text
    assert visitor.get("/api/session").json()["hosted"]["price"] == {"text": "$29", "interval": "month", "shorts": 60, "has_tax": False}
    shop.price |= {"unit_amount": 2950, "currency": "chf"}
    assert app._billing.load_price()["text"] == "29.50 CHF"
    shop.price["recurring"] = None
    with pytest.raises(BillingError, match="repeats"):
        app._billing.load_price()


def test_taxes_are_added_to_the_price(app, shop, join, monkeypatch):  # noqa: F811
    monkeypatch.setattr(app._billing, "_stripe", StripeSettings("price_1", "sk_test_1", SECRET, has_tax=True))
    app.workspaces.tidy()
    assert "$29 a month plus tax for 60 Shorts" in Visitor(app).get("/").text
    ann = join(app)
    subscription = subscribe(app, shop, ann)
    values = shop.checkouts["cs_1"]["values"]
    assert values["automatic_tax[enabled]"] == values["tax_id_collection[enabled]"] == "true"
    assert "customer_update[address]" not in values
    # The second time, Stripe knows the customer
    subscription["status"] = "canceled"
    send_event(app, "customer.subscription.deleted", subscription)
    ann.post("/api/billing/checkout")
    values = shop.checkouts["cs_2"]["values"]
    assert values["customer"] == "cus_1" and values["customer_update[address]"] == "auto"
    shop.price["tax_behavior"] = "inclusive"
    with pytest.raises(BillingError, match="on top"):
        app._billing.load_price()


def test_without_stripe_everything_is_free(make_app, join, finish):  # noqa: F811
    app = make_app()
    text = Visitor(app).get("/").text
    assert "Free, up to 3 Shorts a day" in text and "<!--" not in text
    ann = join(app)
    assert ann.get("/api/usage").json()["plan"] is None
    assert ann.post("/api/billing/checkout").status_code in (404, 405)
    assert Visitor(app).client.post("/api/billing/events", content=b"{}").status_code in (401, 404, 405)
    assert make_short(ann, add_channel(ann)).status_code == 200


def test_the_settings_come_from_the_environment(monkeypatch):
    for name in ("PRICE", "SECRET_KEY", "WEBHOOK_SECRET", "TAX"):
        monkeypatch.delenv(f"MPV2_STRIPE_{name}", raising=False)
    assert StripeSettings.from_environment() is None
    monkeypatch.setenv("MPV2_STRIPE_PRICE", "prod_1")
    with pytest.raises(BillingError, match="MPV2_STRIPE_PRICE .* price_"):
        StripeSettings.from_environment()
    monkeypatch.setenv("MPV2_STRIPE_PRICE", "price_1")
    monkeypatch.setenv("MPV2_STRIPE_SECRET_KEY", "rk_live_1")
    with pytest.raises(BillingError, match="WEBHOOK_SECRET"):
        StripeSettings.from_environment()
    monkeypatch.setenv("MPV2_STRIPE_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("MPV2_STRIPE_TAX", "1")
    stripe = StripeSettings.from_environment()
    assert stripe.has_tax and "rk_live" not in repr(stripe) and SECRET not in repr(stripe)
    assert _flatten({"a": [{"b": True}], "c": {"d": 1}}) == {"a[0][b]": "true", "c[d]": "1"}
