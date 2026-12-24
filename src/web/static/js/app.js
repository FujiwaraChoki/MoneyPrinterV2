// The frame around all pages: navigation, routing, the login and connection problems.

import { activeJobs, api, connect, disconnect, loadSession, login, onConnection, onFinished, onJobs, state } from "./api.js";
import { busy, button, field, fill, h, icon, link, toast, update } from "./dom.js";
import { THEMES, getTheme, setTheme } from "./format.js";
import { isOutside, showOutside } from "./hosted.js";
import { jobProgress } from "./jobs.js";
import { renderAccounts } from "./pages/accounts.js";
import { renderCreate } from "./pages/create.js";
import { renderDraft } from "./pages/draft.js";
import { renderHome } from "./pages/home.js";
import { renderPlan } from "./pages/plan.js";
import { renderPosts } from "./pages/posts.js";
import { renderSchedules } from "./pages/schedules.js";
import { renderSettings } from "./pages/settings.js";

const PAGES = [
  { path: "home", label: "Home", icon: "home", render: renderHome },
  { path: "new", label: "New Short", short: "New", icon: "create", render: renderCreate, class: "nav-new" },
  { path: "posts", label: "Posts", icon: "posts", render: renderPosts, isLocal: true },
  { path: "accounts", label: "Accounts", hostedLabel: "Channels", icon: "accounts", render: renderAccounts },
  { path: "schedules", label: "Schedules", icon: "schedules", render: renderSchedules, isLocal: true },
  { path: "settings", label: "Settings", icon: "settings", render: renderSettings },
  { path: "plan", label: "Subscription", render: renderPlan, isHidden: true },
];

/** Those of this version, with the names they have there. */
const pages = () => (state.hosted
  ? PAGES.filter((entry) => !entry.isLocal).map((entry) => ({ ...entry, label: entry.hostedLabel || entry.label }))
  : PAGES);

const THEME_ICONS = { system: "system", light: "sun", dark: "moon" };

const app = document.getElementById("app");
let main = null;
let running = null;
let page = null;
let currentHash = "";

function themeButton() {
  const element = h("button", { type: "button", class: "nav-foot-button" });
  const show = () => {
    const label = `Theme: ${THEMES[getTheme()].toLowerCase()}`;
    element.title = label;
    fill(element, icon(THEME_ICONS[getTheme()]), h("span", { class: "visually-hidden" }, label));
  };
  element.addEventListener("click", () => {
    const names = Object.keys(THEMES);
    setTheme(names[(names.indexOf(getTheme()) + 1) % names.length]);
  });
  window.addEventListener("mpv2-theme", show);
  show();
  return element;
}

function buildFrame() {
  main = h("main", { id: "main", tabindex: "-1" });
  running = h("div", { class: "nav-running" });
  const offline = h("p", { class: "offline", role: "alert", hidden: state.isOnline },
    icon("warning"),
    h("span", {}, state.hosted
      ? "There is no connection to the server. This page continues by itself."
      : "The dashboard has stopped. Start it again in the terminal, this page then continues by itself."));
  onConnection((isOnline) => { offline.hidden = isOnline; });

  fill(app,
    h("nav", { class: "nav", "aria-label": "Main" },
      h("a", { class: "brand", href: "#/home", "aria-label": "MoneyPrinter, home" },
        icon("brand"), h("span", {}, "MoneyPrinter")),
      h("ul", {}, pages().filter((entry) => !entry.isHidden).map((entry) => h("li", { class: entry.class },
        h("a", { href: `#/${entry.path}`, dataset: { path: entry.path } },
          icon(entry.icon),
          h("span", { class: "nav-label" }, entry.label),
          h("span", { class: "nav-short", "aria-hidden": "true" }, entry.short || entry.label))))),
      running,
      h("div", { class: "nav-foot" },
        themeButton(),
        state.needsLogin && h("button", { type: "button", class: "nav-foot-button", title: "Log out", onclick: logOut }, icon("logout"), h("span", { class: "visually-hidden" }, "Log out")))),
    h("div", { class: "content" }, offline, main));
}

window.addEventListener("mpv2-logout", logOut);

async function logOut() {
  try {
    await api("/api/logout", { method: "POST" });
  } catch {
    // Already logged out
  }
  showLogin();
}

/** Leaves the frame with the navigation. */
function leaveFrame() {
  disconnect();
  page?.controller.abort();
  page = null;
  main = null;
  running = null;
  document.querySelector("dialog[open]")?.close();
}

function showLogin() {
  leaveFrame();
  if (state.hosted) {
    // Never what the last user of this browser did
    state.jobs = [];
    state.hasJobs = false;
    sessionStorage.clear();
    showOutside(app, isOutside(location.hash) ? location.hash : "#/login", start);
    return;
  }
  document.title = "Log in - MoneyPrinter";

  const password = h("input", { type: "password", name: "password", autocomplete: "current-password", required: true });
  const problem = h("p", { class: "form-error", role: "alert" });
  const submit = button("Log in", { kind: "primary", type: "submit" });
  fill(app, h("main", { id: "main", class: "login" },
    h("img", { src: "icon.svg", alt: "", width: 44, height: 44 }),
    h("h1", {}, "MoneyPrinter"),
    h("form", {
      onsubmit: (event) => {
        event.preventDefault();
        problem.textContent = "";
        busy(submit, async () => {
          try {
            await login(password.value);
          } catch (error) {
            problem.textContent = error.message;
            password.select();
            return;
          }
          start();
        });
      },
    },
    field("Password", password, { help: "This is dashboard_password in config.json." }),
    problem, submit)));
  password.focus();
}

function showRunning() {
  if (!running) return;
  const jobs = activeJobs();
  update(running, jobs.length > 0 && h("a", { href: jobs[0].kind === "create_short" ? "#/new" : "#/home", class: "nav-job" },
    h("span", { class: "nav-job-bar", style: { "--fraction": String(jobProgress(jobs[0])) } }),
    h("span", { class: "nav-job-label" }, jobs[0].message || "Working..."),
    jobs.length > 1 && h("span", { class: "nav-job-more" }, `+${jobs.length - 1}`)));
}

async function route() {
  const hash = location.hash || "#/home";
  if (!main) {
    // Between the pages without navigation, or back from one of them
    if (state.hosted) start();
    return;
  }

  if (page?.leave && hash !== currentHash && !(await page.leave())) {
    history.replaceState(null, "", currentHash);
    return;
  }
  if (state.hosted && isOutside(hash)) {
    leaveFrame();
    showOutside(app, hash, start);
    return;
  }
  currentHash = hash;
  // An open dialog belongs to the page that is left
  document.querySelector("dialog[open]")?.close();

  const [name, parameter] = hash.slice(2).split("/");
  const isDraft = name === "drafts" && parameter;
  const entry = pages().find((candidate) => candidate.path === name) || PAGES[0];

  page?.controller.abort();
  const controller = new AbortController();
  page = { controller, leave: null };
  const current = page;

  for (const anchor of document.querySelectorAll(".nav a[data-path]")) {
    if (anchor.dataset.path === (isDraft ? "home" : entry.path)) anchor.setAttribute("aria-current", "page");
    else anchor.removeAttribute("aria-current");
  }

  // Built outside of the page and swapped in when it is ready, so nothing flickers
  const root = h("div", { class: `page page-${isDraft ? "draft" : entry.path}` });
  const context = {
    signal: controller.signal,
    parameter: parameter ? decodeURIComponent(parameter) : "",
    setTitle: (title) => { document.title = `${title} - MoneyPrinter`; },
    // Asked before the page is left, for unsaved changes
    onLeave: (check) => { current.leave = check; },
  };
  context.setTitle(entry.label);

  try {
    await (isDraft ? renderDraft : entry.render)(root, context);
  } catch (error) {
    if (error.isHandled) return;
    fill(root, h("h1", {}, "This page could not be loaded"), h("p", { class: "lead" }, error.message),
      button("Try again", { kind: "primary", onclick: route }), " ", link("Go to Home", "#/home"));
  }
  if (controller.signal.aborted) return;

  main.replaceChildren(root);
  window.scrollTo(0, 0);
  if (document.activeElement === document.body || !document.body.contains(document.activeElement)
      || document.activeElement.closest(".nav")) {
    main.focus({ preventScroll: true });
  }
}

/** Tells the user about jobs that end while they look at something else. */
function announce(job) {
  if (job.status === "failed") {
    toast(job.error || "Something went wrong.", "error");
  } else if (job.status === "cancelled") {
    toast("Cancelled.");
  } else if (job.kind === "create_short") {
    toast(`Ready to review: ${job.result.title || job.label}`);
  } else if (job.kind === "publish_draft") {
    toast(job.result.warning || `Published: ${job.label}`, job.result.warning ? "error" : "info");
  } else if (job.kind === "publish_tweet") {
    toast("Posted on X.");
  }
}

async function start() {
  let session;
  try {
    session = await loadSession();
  } catch (error) {
    fill(app, h("main", { id: "main", class: "login" }, h("h1", {}, "The dashboard does not answer"), h("p", {}, error.message),
      button("Try again", { kind: "primary", onclick: start })));
    return;
  }

  if (state.hosted && isOutside(location.hash)) {
    showOutside(app, location.hash, start);
    return;
  }
  if (!session.is_logged_in) {
    // Somebody who opens the address for the first time wants to know what this is
    if (state.hosted && !location.hash) showOutside(app, "#/signup", start);
    else showLogin();
    return;
  }
  buildFrame();
  connect();
  route();
}

onJobs(showRunning);
onFinished(announce);
window.addEventListener("hashchange", route);
window.addEventListener("mpv2-login", showLogin);
start();
