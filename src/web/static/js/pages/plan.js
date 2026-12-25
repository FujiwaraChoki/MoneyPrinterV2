// The subscription in the hosted version. Paying and cancelling happens on pages of Stripe.

import { api, loadSession, state } from "../api.js";
import { busy, button, fill, h, toast } from "../dom.js";
import { getWaitingTopic, planText, priceText } from "../hosted.js";

const openStripe = (label, path, kind) => button(label, {
  kind,
  onclick: (event) => busy(event.currentTarget, async () => {
    location.href = (await api(`/api/billing/${path}`, { method: "POST" })).url;
    // Stays busy until the browser has left
    await new Promise((resolve) => { setTimeout(resolve, 8000); });
  }),
});

export function planPanel(plan) {
  const { price } = state.hosted;
  if (plan.is_active || plan.is_unpaid) {
    return h("section", { class: "plan" },
      h("h1", {}, plan.is_unpaid ? "Your payment did not work" : "Your subscription"),
      h("p", { class: "lead" }, planText(plan)),
      h("div", { class: "actions" }, openStripe(plan.is_unpaid ? "Update the card" : "Card, invoices and cancelling", "portal", "primary")));
  }

  const topic = getWaitingTopic();
  return h("section", { class: "plan" },
    h("h1", {}, priceText(price)),
    h("p", { class: "lead" }, topic
      ? ["\u201c", h("strong", {}, topic), "\u201d is ready to print."]
      : "Scripts, pictures, voices and captions, ready to download."),
    h("ul", { class: "plan-list" },
      h("li", {}, `${price.shorts} finished vertical videos every ${price.interval}, up to ${state.hosted.shorts_per_day} a day`),
      h("li", {}, `Each one waits ${state.hosted.days_kept} days for you to download it`),
      h("li", {}, state.hosted.is_included
        ? "Scripts, photos, voices and captions are included, you need no other accounts"
        : "You use your own keys for texts and pictures, free ones are enough"),
      h("li", {}, "Cancel anytime, it then runs until the end of the month you paid for")),
    h("div", { class: "actions" }, openStripe("Subscribe", "checkout", "primary")),
    h("p", { class: "help" }, "You pay on a page of Stripe."));
}

export async function renderPlan(root, { parameter }) {
  if (!state.hosted?.price) {
    location.hash = "#/home";
    return;
  }
  // Back from Stripe
  let usage = await api(parameter ? "/api/billing/refresh" : "/api/usage", parameter ? { method: "POST" } : {});
  for (let tries = 0; parameter === "paid" && !usage.plan.is_active && tries < 5; tries += 1) {
    await new Promise((resolve) => { setTimeout(resolve, 1500); });
    usage = await api("/api/billing/refresh", { method: "POST" });
  }
  if (parameter) {
    history.replaceState(null, "", "#/plan");
    await loadSession();
  }
  if (parameter === "paid" && usage.plan.is_active) {
    // They have seen a preview, and paid to get the video of it
    if (state.hosted.is_included && (await api("/api/start").catch(() => null))?.preview?.is_ready) {
      location.href = "/start#print";
      return;
    }
    toast("Thank you. The press is yours.");
    location.hash = "#/new";
    return;
  }
  fill(root, planPanel(usage.plan));
}
