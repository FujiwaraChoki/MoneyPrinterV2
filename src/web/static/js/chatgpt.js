// Signing in with ChatGPT, to write texts with the plan of the user.
// The button, the first message and the link to the usage follow the guidelines of OpenAI.

import { api, state } from "./api.js";
import { busy, button, externalLink, fill, h, icon, openDialog, toast } from "./dom.js";

const POLL_MILLISECONDS = 1000;

// OpenAI only allows plans in apps that run on the computer of the user
export const loadChatGPT = async () => (state.hosted ? null : api("/api/chatgpt"));

function signInButton(onclick) {
  return h("button", { type: "button", class: "button button-chatgpt", onclick }, icon("chatgpt"), h("span", {}, "Continue with ChatGPT"));
}

function welcome(status) {
  openDialog("You're using your ChatGPT plan", (close) => [
    h("div", { class: "welcome" }, icon("chatgpt"),
      h("p", {}, "Scripts, titles and posts now use the ChatGPT plan of ", h("strong", {}, status.email || "your account"),
        ". You can see and limit the usage in the settings of ChatGPT.")),
    h("footer", { class: "dialog-actions" },
      externalLink("Manage usage", status.usage_url, "plain", ""),
      button("Got it", { kind: "primary", onclick: close })),
  ]);
}

/** Says that the plan is in use, next to where something is written with it. */
export function planNote(status) {
  return status?.is_used && h("span", {}, "Using ChatGPT plan · ",
    h("a", { href: status.usage_url, target: "_blank", rel: "noopener noreferrer" }, "Manage usage"));
}

/** A button for the problem that the limit of the plan is reached, or nothing. */
export function usageButton(message) {
  const address = /https:\/\/chatgpt\.com\/settings\/usage/.exec(message || "");
  return address && externalLink("Manage usage", address[0], "primary");
}

/**
 * Everything about the ChatGPT account.
 * @param {object} status The answer of /api/chatgpt
 * @param {object} options signal, onChange: called after signing in or out,
 *   isCompact: only the button until something happens, others: more buttons next to it
 */
export function chatgptPanel(status, { signal, onChange = () => {}, isCompact = false, others = [] }) {
  const root = h("div", { class: "chatgpt" });
  let address = "";
  let timer = 0;

  async function follow() {
    clearTimeout(timer);
    if (signal.aborted || status.login?.status !== "waiting") return;
    timer = setTimeout(async () => {
      const id = status.login.id;
      const next = await loadChatGPT().catch(() => null);
      if (signal.aborted) return;
      // Another tab may have started a sign-in of its own
      if (next && next.login?.id !== id) next.login = null;
      if (next) take(next);
      else follow();
    }, POLL_MILLISECONDS);
  }

  function take(next) {
    const wasWaiting = status.login?.status === "waiting";
    const isChanged = next.login?.status !== status.login?.status || next.is_signed_in !== status.is_signed_in;
    status = next;
    // The field for the address must not lose what is being typed
    if (isChanged) show();
    if (wasWaiting && status.login?.status === "done") {
      if (status.login.is_first) welcome(status);
      else toast(`Signed in as ${status.email || "your ChatGPT account"}.`);
      onChange(status);
    }
    follow();
  }

  const start = (accountId) => async (event) => busy(event.currentTarget, async () => {
    const { url, ...next } = await api("/api/chatgpt/login", { method: "POST", body: { account_id: accountId } });
    address = url;
    window.open(url, "_blank", "noopener,noreferrer");
    status = next;
    show();
    follow();
  });

  async function signOut(event) {
    await busy(event.currentTarget, async () => {
      const next = await api("/api/chatgpt/logout", { method: "POST" });
      take({ ...next, login: null });
      if (next.is_revoked) toast("Signed out of ChatGPT.");
      else toast("Signed out here, but OpenAI could not be told. Remove MoneyPrinterV2 in the settings of ChatGPT, under Security and login.", "error");
      onChange(status);
    });
  }

  const head = (title, text, extra) => h("div", { class: "chatgpt-head" }, icon("chatgpt"), h("div", {}, h("h3", {}, title), h("p", {}, text)), extra);

  function showWaiting() {
    const input = h("input", { type: "text", "aria-label": "Address of the last page", placeholder: "127.0.0.1:…/auth/callback?code=…", autocomplete: "off", spellcheck: "false" });
    const problem = h("p", { class: "form-error", role: "alert" });
    const submit = button("Continue", { type: "submit" });
    fill(root,
      head("Finish in the other tab", "Sign in there and allow MoneyPrinterV2 to use your plan. This page then continues by itself."),
      h("div", { class: "actions" },
        address && externalLink("Open the page again", address, "plain"),
        button("Cancel", { kind: "quiet", onclick: async (event) => busy(event.currentTarget, async () => take({ ...await api("/api/chatgpt/cancel", { method: "POST" }), login: null })) })),
      h("details", {}, h("summary", {}, "The last page does not load?"),
        h("p", {}, "This happens if MoneyPrinter runs on another computer or in a container. Copy the address of that page and paste it here."),
        h("form", {
          onsubmit: (event) => {
            event.preventDefault();
            problem.textContent = "";
            busy(submit, async () => {
              try {
                take(await api("/api/chatgpt/finish", { method: "POST", body: { address: input.value.trim() } }));
              } catch (error) {
                problem.textContent = error.message;
              }
            });
          },
        }, input, submit), problem));
  }

  function show() {
    const login = status.login;
    if (login?.status === "waiting" && address) {
      showWaiting();
      return;
    }
    const problem = login?.status === "failed" && h("p", { class: "form-error", role: "alert" }, login.message);

    if (status.is_signed_in && status.can_use_plan) {
      fill(root, head(status.is_used ? "Using ChatGPT plan" : "Signed in with ChatGPT", status.email || "Your ChatGPT account"),
        h("div", { class: "actions" }, externalLink("Manage usage", status.usage_url), button("Sign out", { kind: "quiet", onclick: signOut })));
      return;
    }

    const known = status.accounts.at(-1);
    fill(root,
      !isCompact && head("Use your ChatGPT plan", "Write scripts, titles and posts with the usage that your plan includes. No API key needed."),
      h("div", { class: "actions" }, signInButton(start(known?.id || "")),
        known && button("Use another account", { kind: "quiet", onclick: start("") }), others),
      problem);
  }

  // A sign-in that was started before the page was reloaded has no address to open any more
  if (status.login?.status === "waiting") status = { ...status, login: null };
  show();
  signal.addEventListener("abort", () => clearTimeout(timer));
  return root;
}
