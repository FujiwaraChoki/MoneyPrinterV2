// Home: the drafts, what is running and what runs next.

import { activeJobs, api, onFinished, onJobs, state } from "../api.js";
import { chatgptPanel, loadChatGPT } from "../chatgpt.js";
import { fill, h, icon, link, update } from "../dom.js";
import { PLATFORMS, plural, until, when } from "../format.js";
import { firstKeys, priceText, wantsStart } from "../hosted.js";
import { cancelButton, describeJob, jobKind, jobProgress } from "../jobs.js";

const FILTERS = [
  { value: "open", label: "To review", matches: (draft) => draft.status !== "published" },
  { value: "published", label: "Published", matches: (draft) => draft.status === "published" },
];
const STATUS_LABELS = { publishing: "Publishing", failed: "Look at this", published: "Published" };

let filter = "open";

export function thumbnail(draft) {
  const image = h("img", { src: `/media/${draft.id}/thumbnail`, alt: "", loading: "lazy", width: 270, height: 480 });
  // A draft also works without a thumbnail
  image.addEventListener("error", () => image.remove());
  return image;
}

/** Plays the video without sound while the pointer rests on it. */
function addPreview(card, draft) {
  if (!matchMedia("(hover: hover) and (prefers-reduced-motion: no-preference)").matches) return;
  let timer = 0;
  card.addEventListener("pointerenter", () => {
    timer = setTimeout(() => {
      const video = h("video", { src: `/media/${draft.id}/video`, loop: true, playsinline: true, "aria-hidden": "true" });
      video.muted = true;
      card.querySelector(".frame").append(video);
      // Not every browser may play it, the picture stays then
      video.play().catch(() => video.remove());
    }, 350);
  });
  card.addEventListener("pointerleave", () => {
    clearTimeout(timer);
    card.querySelector("video")?.remove();
  });
}

function draftCard(draft) {
  const status = STATUS_LABELS[draft.is_busy ? "publishing" : draft.status];
  const card = h("a", { class: "draft-card", href: `#/drafts/${draft.id}` },
    h("div", { class: "frame" }, thumbnail(draft),
      status && draft.status !== "published" && h("span", { class: `tag tag-${draft.is_busy ? "publishing" : draft.status}` }, status)),
    h("h3", {}, draft.title || draft.topic || "Untitled"),
    h("p", { class: "meta" }, [draft.account_nickname, when(draft.created)].filter(Boolean).join(" · ")));
  addPreview(card, draft);
  return h("li", {}, card);
}

function firstSteps(accounts, chatgpt, settings, signal, onChange) {
  const hasAccount = accounts.some((account) => account.platform === "youtube");
  const step = (isDone, title, text, action) => h("li", { class: isDone ? "is-done" : "" },
    h("span", { class: "step-mark" }, isDone && icon("check")),
    h("div", {}, h("h3", {}, title), h("p", {}, text), !isDone && action));

  const { price, usage } = state.hosted || {};
  if (state.hosted?.is_included) {
    return h("section", { class: "first-steps" },
      h("h1", {}, "Make your first Short"),
      h("p", { class: "lead" }, "Say what your channel is about and pick a topic. A preview with the real script, pictures and voice plays a minute later."),
      h("div", { class: "actions" }, h("a", { class: "button button-primary", href: "/start" }, h("span", {}, "Start the press")),
        hasAccount && link("New Short", "#/new", "quiet")));
  }
  return h("section", { class: "first-steps" },
    h("h1", {}, "Make your first Short"),
    h("p", { class: "lead" }, `MoneyPrinter writes, illustrates and narrates vertical videos. ${state.hosted ? "You download them when they are finished." : "Nothing goes online before you have watched it."}`),
    h("ol", {}, state.hosted ? firstServices(step, firstKeys(settings)) : [
      step(chatgpt.is_used, "Choose who writes", chatgpt.is_used
        ? "Your ChatGPT plan writes the texts."
        : "Use your ChatGPT plan, or a free model on this computer.",
      h("div", { class: "actions" }, chatgptPanel(chatgpt, { signal, onChange, isCompact: true, others: [link("Other services", "#/settings", "quiet")] }))),
      step(false, "Choose who draws", "Images come from Gemini, OpenAI or free Pexels photos. Each needs its own key.",
        h("div", { class: "actions" }, link("Open settings", "#/settings")))],
      step(hasAccount, state.hosted ? "Describe your channel" : "Add a YouTube account", state.hosted
        ? "What it is about, in which language, and how it sounds."
        : "It says what your channel is about. The Firefox profile to publish with can wait.",
      h("div", { class: "actions" }, link(state.hosted ? "Add a channel" : "Add an account", "#/accounts"))),
      price && step(usage.plan.is_active, "Subscribe", `${priceText(price)}. Cancel anytime.`,
        h("div", { class: "actions" }, link("See what you get", "#/plan"))),
      step(false, "Write a topic", "Or let it pick one. A few minutes later, the Short waits here for your review.",
        h("div", { class: "actions" }, link("New Short", "#/new", hasAccount ? "primary" : "plain")))));
}

/** The first two steps in the hosted version, which cannot use a ChatGPT plan or a local model. */
function firstServices(step, { canWrite, canDraw }) {
  const open = (group) => h("div", { class: "actions" }, link("Enter a key", `#/settings/${group}`, "plain"));
  return [
    step(canWrite, "Connect a service for texts", "It writes the script. Groq is selected and has free keys, OpenAI and OpenRouter work too.", open("writing")),
    step(canDraw, "Connect a service for images", "Pexels is selected, its stock photos are free. Gemini and OpenAI draw new images and cost money.", open("images")),
  ];
}

function runningPanel(jobs, status) {
  if (jobs.length === 0) {
    return status.is_other_work_running && h("p", { class: "quiet" }, "A schedule or another MoneyPrinter window is working right now. New work waits for it.");
  }

  return h("ul", { class: "job-list" }, jobs.map((job) => h("li", { class: `card job job-${job.status}` },
    h("p", { class: "job-label" }, job.label),
    h("p", { class: "meta" }, [jobKind(job), describeJob(job)].join(" · ")),
    h("div", { class: "job-actions" },
      job.kind === "create_short" && link("Watch", "#/new", "quiet"),
      cancelButton(job, "quiet")),
    job.status !== "queued" && h("div", { class: "bar", style: { "--fraction": String(jobProgress(job)) } }))));
}

function schedulePanel(schedules, status) {
  const next = schedules.filter((schedule) => schedule.next_run && !schedule.is_orphan)
    .sort((one, other) => one.next_run.localeCompare(other.next_run)).slice(0, 4);
  if (next.length === 0) return null;
  if (!status.is_scheduler_open) {
    return h("p", { class: "quiet" }, "The scheduler is not running, so the next runs will not start.");
  }

  return h("ul", { class: "upcoming", "aria-label": "Next runs" }, h("li", { "aria-hidden": "true" }, "Next up"), next.map((schedule) => h("li", {
    title: `${schedule.platform === "twitter" ? "Post on X" : schedule.mode === "draft" ? "Short, kept as draft" : `Short, published on ${PLATFORMS.youtube}`}, ${until(schedule.next_run)}`,
  }, h("time", { datetime: schedule.next_run }, schedule.next_run.slice(11, 16)), h("span", {}, schedule.account_name))));
}

function headline(drafts) {
  const open = drafts.filter(FILTERS[0].matches).length;
  if (state.hosted) return "Your Shorts";
  if (open > 0) return `${plural(open, "Short", "Shorts")} to review`;
  return "Everything is reviewed";
}

const load = () => Promise.all([
  api("/api/drafts"), state.hosted ? [] : api("/api/schedules"), api("/api/accounts"), state.hosted ? {} : api("/api/status"),
]);

export async function renderHome(root, { signal, setTitle }) {
  let [[drafts, schedules, accounts, status], chatgpt, settings] = await Promise.all([
    load(), loadChatGPT(), state.hosted && api("/api/settings"),
  ]);

  if (state.hosted?.is_included && accounts.length === 0 && drafts.length === 0 && wantsStart()) {
    location.replace("/start");
    return;
  }

  const list = h("div");
  const activity = h("div", { class: "activity", role: "region", "aria-label": "Activity" });

  function tabs() {
    return h("div", { class: "tabs", role: "group", "aria-label": "Show" }, FILTERS.map((entry) =>
      h("button", {
        type: "button", "aria-pressed": String(entry.value === filter),
        onclick: () => {
          filter = entry.value;
          showDrafts();
          root.querySelector("[aria-pressed=true]").focus();
        },
      }, entry.label, h("span", { class: "count" }, drafts.filter(entry.matches).length))));
  }

  function showDrafts() {
    if (drafts.length === 0) {
      fill(root, activity, firstSteps(accounts, chatgpt, settings, signal, (next) => { chatgpt = next; showDrafts(); }));
      return;
    }
    const shown = state.hosted ? drafts : drafts.filter(FILTERS.find((entry) => entry.value === filter).matches);
    fill(list, shown.length > 0
      ? h("ul", { class: "draft-grid" }, shown.map(draftCard))
      : h("div", { class: "empty" }, h("p", {}, filter === "open"
        ? "You have looked at everything. Make another Short, or let a schedule do it."
        : "Nothing is published yet. Open a draft, watch it and press Publish.")));
    fill(root, h("header", { class: "page-head" }, h("h1", {}, headline(drafts)), !state.hosted && tabs()), activity, list);
  }

  function showSide() {
    update(activity, runningPanel(activeJobs(), status), schedulePanel(schedules, status));
  }

  async function refresh() {
    try {
      [drafts, schedules, accounts, status] = await load();
    } catch {
      // The frame already shows that the server is gone
      return;
    }
    if (signal.aborted) return;
    showDrafts();
    showSide();
  }

  setTitle("Home");
  showDrafts();
  onJobs(showSide, signal);
  onFinished(refresh, signal);
  showSide();

  // Schedules and other windows also create drafts
  const timer = setInterval(() => { if (!document.hidden) refreshIfChanged(); }, 15000);
  signal.addEventListener("abort", () => clearInterval(timer));
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshIfChanged(); }, { signal });

  async function refreshIfChanged() {
    const isUsed = () => root.contains(document.activeElement);
    let next;
    try {
      next = await load();
    } catch {
      return;
    }
    if (signal.aborted) return;
    const hasNewDrafts = JSON.stringify(next[0]) !== JSON.stringify(drafts);
    [drafts, schedules, accounts, status] = next;
    // Replacing the grid would take the focus away from somebody who uses the keyboard
    if (hasNewDrafts && !isUsed()) showDrafts();
    showSide();
  }
}
