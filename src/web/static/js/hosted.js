// The hosted version: signing up, logging in, and the account of the user.

import { api, publicRequest, state } from "./api.js";
import { busy, button, choices, field, fill, h, link, openDialog, toast } from "./dom.js";
import { THEMES, getTheme, plural, setTheme } from "./format.js";

const MIN_PASSWORD_LENGTH = 10;

// The topic somebody typed on the first page, see src/hosted/landing/js/main.js. It waits in
// the browser until they have an account.
const TOPIC_KEY = "mpv2-topic";

export function getWaitingTopic() {
  try {
    return (localStorage.getItem(TOPIC_KEY) || "").slice(0, 200);
  } catch {
    return "";
  }
}

export function forgetWaitingTopic() {
  try {
    localStorage.removeItem(TOPIC_KEY);
  } catch {
    // Then there was none
  }
}

/** Whether new users go to the first steps by themselves. They can skip them, see src/hosted/landing/js/start.js */
export function wantsStart() {
  try {
    return !sessionStorage.getItem("mpv2-skipped-start");
  } catch {
    return false;
  }
}

/** These pages have no navigation around them, and work with and without a login. */
export const isOutside = (hash) => /^#\/(?:login|signup|about|password\/.*)$/.test(hash);

const frame = (...children) => h("main", { id: "main", class: "outside", tabindex: "-1" },
  h("a", { class: "brand", href: "/" }, h("img", { src: "icon.svg", alt: "", width: 28, height: 28 }), h("span", {}, "MoneyPrinter")),
  h("div", { class: "outside-body" }, children),
  h("footer", {},
    h("a", { href: "#/about" }, "What is stored"),
    h("a", { href: state.hosted.source_url, target: "_blank", rel: "noopener noreferrer" }, "Source code"),
    state.hosted.contact && h("a", { href: `mailto:${state.hosted.contact}` }, "Contact")));

function form(submitLabel, fields, submit) {
  const problem = h("p", { class: "form-error", role: "alert" });
  const element = button(submitLabel, { kind: "primary", type: "submit" });
  return h("form", {
    onsubmit: (event) => {
      event.preventDefault();
      problem.textContent = "";
      busy(element, async () => {
        try {
          await submit();
        } catch (error) {
          problem.textContent = error.message;
        }
      });
    },
  }, fields, problem, element);
}

const emailInput = () => h("input", { type: "email", name: "email", autocomplete: "email", required: true, maxlength: 254, placeholder: "you@example.com" });

function linkSent(email) {
  return [
    h("h1", {}, "Check your inbox"),
    h("p", { class: "lead" }, "We sent a link to ", h("strong", {}, email), ". Open it to choose your password. It works for one hour."),
    h("p", { class: "help" }, "Nothing there after a few minutes? Look into the spam folder."),
  ];
}

function signUp(show) {
  const email = emailInput();
  const { shorts_per_day: perDay, price } = state.hosted;
  const topic = getWaitingTopic();
  return [
    h("h1", {}, "Turn a topic into a Short"),
    topic ? h("p", { class: "lead" }, "“", h("strong", {}, topic), "” is ready to print. It waits for you in your new account.")
      : h("p", { class: "lead" }, "MoneyPrinter writes the script, finds the pictures, reads it out loud and adds captions. You get a vertical video to download."),
    form("Sign up", field("Email address", email), async () => {
      await publicRequest("/api/link", { email: email.value });
      show(linkSent(email.value));
    }),
    h("p", { class: "help" }, price ? `The account is free. ${priceText(price)} once you want to make them.` : `Free, up to ${plural(perDay, "Short", "Shorts")} per day.`, state.hosted.is_included ? " Texts, pictures and voices are included." : " You connect your own accounts for texts and images, free ones are enough."),
    h("p", { class: "outside-switch" }, "Have an account? ", h("a", { class: "text-link", href: "#/login" }, "Log in")),
  ];
}

function logIn(show, onLogin) {
  const email = emailInput();
  const password = h("input", { type: "password", name: "password", autocomplete: "current-password", required: true });
  return [
    h("h1", {}, "Log in"),
    form("Log in", [field("Email address", email), field("Password", password)], async () => {
      await publicRequest("/api/login", { email: email.value, password: password.value });
      onLogin();
    }),
    h("p", { class: "outside-switch" },
      h("button", {
        type: "button", class: "text-link",
        onclick: (event) => busy(event.currentTarget, async () => {
          if (!email.reportValidity()) return;
          await publicRequest("/api/link", { email: email.value });
          show(linkSent(email.value));
        }),
      }, "Forgot the password?"),
      h("span", {}, "New here? ", h("a", { class: "text-link", href: "#/signup" }, "Sign up"))),
  ];
}

function choosePassword(token, onLogin) {
  const password = h("input", { type: "password", name: "password", autocomplete: "new-password", required: true, minlength: MIN_PASSWORD_LENGTH, maxlength: 200 });
  return [
    h("h1", {}, "Choose a password"),
    form("Save and continue", field("Password", password, { help: `At least ${MIN_PASSWORD_LENGTH} characters.` }), async () => {
      await publicRequest("/api/password", { token, password: password.value });
      onLogin();
    }),
    h("p", { class: "outside-switch" }, "Link too old? ", h("a", { class: "text-link", href: "#/signup" }, "Get a new one")),
  ];
}

function about() {
  const { days_kept: days, contact, video_host: videoHost } = state.hosted;
  const part = (title, ...texts) => h("section", {}, h("h2", {}, title), texts.filter(Boolean).map((text) => h("p", {}, text)));
  return [
    h("h1", {}, "What is stored"),
    part("About you", "Your email address, a hash of your password, and when you last logged in. There is one cookie, which keeps you logged in. Nothing here tracks you."),
    !state.hosted.is_included && part("Your keys", "The keys you enter are saved on this server without encryption, because it uses them to call the services for you. Other users cannot read them. They are never shown again, and only sent to the service they belong to. Use keys with a spending limit, and revoke them there when you stop using MoneyPrinter."),
    part("Your Shorts", `Videos, previews and their texts are deleted ${plural(days, "day", "days")} after they were made. Download what you want to keep.`,
      videoHost && `The video files are kept at ${videoHost}. Only links that this server makes for you open them, and each works for one hour.`,
      state.hosted.is_included
        ? "To make a Short, your topic and what you wrote about your channel go to a language model through OpenRouter, search words go to Pexels, and the script goes to Microsoft if you use one of its voices. They do not learn who you are from us."
        : "Topics and scripts are sent to the services for texts, images and voices that you select in the settings."),
    state.hosted.price && part("Your payments", "You pay on a page of Stripe. This server never sees your card, it only stores which customer you are at Stripe and until when you have paid."),
    part("The rules", "You are responsible for what you make here and what you do with it. Do not use this for spam, or to deceive or harm anybody. Accounts that do are blocked."),
    part("Leaving", `Under Settings, you can delete your account with everything in it. That happens right away${state.hosted.price ? ", and ends your subscription" : ""}.`),
    contact && h("p", {}, "Questions? Write to ", h("a", { class: "text-link", href: `mailto:${contact}` }, contact), "."),
    h("p", {}, link("Back", "/")),
  ];
}

/** Shows one of the pages without navigation. */
export function showOutside(app, hash, onLogin) {
  const [, name, token] = /^#\/(\w+)\/?(.*)$/.exec(hash) || [];
  const enter = () => {
    history.replaceState(null, "", "#/home");
    onLogin();
  };
  const show = (content, title = "MoneyPrinter") => {
    document.title = title;
    fill(app, frame(content));
    window.scrollTo(0, 0);
    (app.querySelector("input") || app.querySelector("main")).focus({ preventScroll: true });
  };

  if (name === "about") show(about(), "What is stored - MoneyPrinter");
  else if (name === "password") show(choosePassword(token, enter), "Choose a password - MoneyPrinter");
  else if (name === "login") show(logIn(show, enter), "Log in - MoneyPrinter");
  else show(signUp(show));
}

/** "$29 a month plus tax for 60 Shorts" */
export const priceText = (price) => `${price.text ? `${price.text} a ${price.interval}${price.has_tax ? " plus tax" : ""}` : "A subscription"} for ${price.shorts} Shorts`;

const day = (seconds) => new Date(seconds * 1000).toLocaleDateString("en", { day: "numeric", month: "long" });

/** What the subscription is doing, in one sentence. */
export function planText(plan) {
  if (plan.is_unpaid) return "The last payment did not work. Update your card to go on.";
  if (!plan.is_active) return "You have no subscription.";
  return `${plan.shorts} of ${plan.shorts_per_month} Shorts made this month. ${plan.is_ending ? "Your subscription ends" : "It renews"} on ${day(plan.ends)}.`;
}

export function usageText(usage) {
  if (usage.plan) return `${usage.plan.shorts} of ${usage.plan.shorts_per_month} Shorts made this month`;
  return `${usage.shorts_today} of ${plural(usage.shorts_per_day, "Short", "Shorts")} made today`;
}

function deleteAccount() {
  const password = h("input", { type: "password", autocomplete: "current-password", required: true });
  openDialog("Delete your account?", (close) => {
    const problem = h("p", { class: "form-error", role: "alert" });
    const submit = button("Delete everything", { kind: "danger", type: "submit" });
    return h("form", {
      onsubmit: (event) => {
        event.preventDefault();
        problem.textContent = "";
        busy(submit, async () => {
          try {
            await api("/api/user/delete", { method: "POST", body: { password: password.value } });
          } catch (error) {
            problem.textContent = error.message;
            return;
          }
          close();
          location.hash = "#/signup";
          location.reload();
        });
      },
    },
    h("div", { class: "dialog-body" },
      h("p", {}, `This deletes your Shorts, your ${state.hosted.is_included ? "channels" : "keys"} and your account from this server. You cannot get them back.${state.hosted.price ? " A subscription ends right away, without a refund for the rest of the month." : ""}`),
      field("Your password", password), problem),
    h("footer", { class: "dialog-actions" }, button("Cancel", { onclick: close }), submit));
  });
}

/** The last section of the settings. */
export function accountSection() {
  const { email } = state.hosted;
  const usage = h("p", { class: "help" });
  api("/api/usage").then((next) => { usage.textContent = next.plan ? planText(next.plan) : `${usageText(next)}. The day starts at midnight UTC.`; }).catch(() => {});

  return h("section", { class: "settings-group", id: "group-account", "aria-labelledby": "title-account" },
    h("div", { class: "settings-title" }, h("h2", { id: "title-account", tabindex: "-1" }, "Account")),
    h("div", { class: "card settings-fields" },
      h("div", { class: "field setting-plain" }, h("h3", {}, email), usage),
      h("div", { class: "field setting-plain" }, choices("Theme of this browser", "theme",
        Object.entries(THEMES).map(([value, label]) => ({ value, label })), getTheme(), setTheme)),
      state.hosted.price && h("div", { class: "field setting-plain actions" }, link("Your subscription", "#/plan")),
      h("div", { class: "field setting-plain actions" },
        button("Log out", { onclick: () => window.dispatchEvent(new CustomEvent("mpv2-logout")) }),
        button("Change password", {
          onclick: (event) => busy(event.currentTarget, async () => {
            await publicRequest("/api/link", { email });
            toast(`We sent a link to ${email}.`);
          }),
        }),
        button("Delete account", { kind: "quiet-danger", onclick: deleteAccount }))));
}

/** Explains the first keys to somebody who has none. */
export function firstKeys(settings) {
  const fields = new Map(settings.groups.flatMap((group) => group.fields).map((entry) => [entry.key, entry]));
  const hasKey = (key) => Boolean(fields.get(key)?.is_set);
  const writer = { groq: "groq_api_key", openai: "openai_api_key", openrouter: "openrouter_api_key" }[fields.get("llm_provider")?.value];
  const painter = { pexels: "pexels_api_key", gemini: "nanobanana2_api_key", openai: "openai_image_api_key" }[fields.get("image_provider")?.value];
  return {
    canWrite: hasKey(writer),
    canDraw: hasKey(painter) || (painter === "openai_image_api_key" && hasKey("openai_api_key")),
  };
}
