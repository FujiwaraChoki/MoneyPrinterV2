// New Short: choose an account and a topic, then watch it being made.

import { api, onFinished, onJobs, state } from "../api.js";
import { loadChatGPT, planNote, usageButton } from "../chatgpt.js";
import { busy, button, choices, field, fill, h, link, update } from "../dom.js";
import { duration } from "../format.js";
import { forgetWaitingTopic, getWaitingTopic, usageText } from "../hosted.js";
import { planPanel } from "./plan.js";
import { cancelButton, describeJob, jobProgress, stageList } from "../jobs.js";

// What the server calls a Short without a topic, see src/web/server.py
const SURPRISE = "Surprise me";

const remembered = { accountId: "", mode: "topic", topic: "" };

function topicOf(job) {
  return job.label === SURPRISE ? `A surprise for ${job.account_name}` : job.label;
}

/** Makes the same Short again. The topic field is empty by now, or has the next one. */
function retryButton(job) {
  return button("Try again", {
    kind: "primary", "data-key": `retry-${job.id}`,
    onclick: (event) => busy(event.currentTarget, () => api("/api/jobs/short", {
      method: "POST", body: { account_id: job.account_id, topic: job.label === SURPRISE ? "" : job.label },
    })),
  });
}

function resultPanel(job) {
  if (job.status === "done") {
    return h("div", { class: "card result" },
      h("a", { class: "frame", href: `#/drafts/${job.result.draft_id}` },
        h("img", { src: `/media/${job.result.draft_id}/thumbnail`, alt: "" })),
      h("div", {},
        h("h2", { class: "result-title" }, job.result.title || job.label),
        h("p", {}, `Made in ${duration(job.finished - job.started)}. Watch it, change the texts and ${state.hosted ? "download" : "publish"} it when you like it.`),
        link("Review the Short", `#/drafts/${job.result.draft_id}`, "primary")));
  }

  return h("div", { class: "problem", role: "alert" },
    h("h2", {}, job.status === "failed" ? "The Short was not made" : "Cancelled"),
    h("p", { class: "problem-topic" }, topicOf(job)),
    job.error && h("p", {}, job.error),
    h("p", { class: "actions" }, usageButton(job.error), retryButton(job), job.status === "failed" && !state.hosted?.is_included && link("Check settings", "#/settings", "quiet")));
}

export async function renderCreate(root, { signal }) {
  const [everyAccount, chatgpt, used] = await Promise.all([api("/api/accounts"), loadChatGPT(), state.hosted?.price && api("/api/usage")]);
  if (used?.plan && !used.plan.is_active) {
    fill(root, planPanel(used.plan));
    return;
  }
  const accounts = everyAccount.filter((account) => account.platform === "youtube");

  if (accounts.length === 0) {
    fill(root,
      h("div", { class: "empty" },
        h("h1", {}, state.hosted ? "First, describe your channel" : "First, add a YouTube account"),
        h("p", {}, `${state.hosted ? "It" : "The account"} tells MoneyPrinter what your channel is about, in which language and in what tone it writes.`),
        link(state.hosted ? "Add a channel" : "Add an account", "#/accounts", "primary")));
    return;
  }

  if (!accounts.some((account) => account.id === remembered.accountId)) remembered.accountId = accounts[0].id;

  const select = h("select", {
    value: remembered.accountId,
    onchange: () => { remembered.accountId = select.value; showAccount(); },
  }, accounts.map((account) => h("option", { value: account.id }, account.nickname)));
  const about = h("span", {});
  if (state.hosted && !remembered.topic) remembered.topic = getWaitingTopic();
  const topic = h("textarea", {
    rows: 3, maxlength: 2000, value: remembered.topic, placeholder: "Why honey never spoils",
    oninput: () => { remembered.topic = topic.value; problem.textContent = ""; forgetWaitingTopic(); },
  });
  const topicField = field("Topic", topic, { isLabelHidden: true });
  const surprise = h("p", { class: "composer-surprise" });
  const problem = h("p", { class: "form-error", role: "alert" });
  const submit = button("Make the Short", { kind: "primary", type: "submit" });
  const stage = h("section", { class: "stage", "aria-label": "Progress" });

  function showAccount() {
    const account = accounts.find((entry) => entry.id === remembered.accountId);
    about.textContent = account.problem || `${account.subject}. ${account.language}.`;
    about.classList.toggle("is-problem", Boolean(account.problem));
    surprise.textContent = `It picks a topic about: ${account.subject}`;
  }

  function showMode() {
    topicField.hidden = remembered.mode !== "topic";
    surprise.hidden = remembered.mode === "topic";
  }

  const form = h("form", {
    class: "card composer",
    onsubmit: (event) => {
      event.preventDefault();
      if (remembered.mode === "topic" && !topic.value.trim()) {
        problem.textContent = `Enter a topic, or choose "${SURPRISE}".`;
        topic.focus();
        return;
      }
      busy(submit, async () => {
        await api("/api/jobs/short", {
          method: "POST",
          body: { account_id: select.value, topic: remembered.mode === "topic" ? topic.value : "" },
        });
        topic.value = "";
        remembered.topic = "";
        forgetWaitingTopic();
        if (window.innerWidth < 900) stage.scrollIntoView({ block: "start" });
      });
    },
  },
  topicField, surprise,
  h("div", { class: "composer-foot" },
    field(state.hosted ? "Channel" : "Account", select, { isLabelHidden: true }),
    choices("What is it about?", "mode", [{ value: "topic", label: "My topic" }, { value: "surprise", label: SURPRISE }],
      remembered.mode, (mode) => { remembered.mode = mode; showMode(); }, { isLegendHidden: true }),
    submit));

  let shownStage = "";

  function showJobs() {
    const jobs = state.jobs.filter((job) => job.kind === "create_short");
    const waiting = jobs.filter((job) => job.status === "queued").reverse();
    const current = jobs.find((job) => job.status === "running" || job.status === "cancelling")
      || (waiting.length === 0 ? jobs.find((job) => job.finished) : null);

    if (!current && waiting.length === 0) {
      update(stage, h("p", { class: "stage-idle" }, state.hosted
        ? "Usually ready in a few minutes. The server makes one Short after another, so it can take longer if others are waiting. You can close this page meanwhile."
        : "Usually ready in three to ten minutes. You can close this page meanwhile, only the terminal has to stay open."));
      return;
    }

    const isRunning = current && !current.finished;
    update(stage,
      isRunning && h("div", { class: "card stage-live" },
        h("div", { class: "frame stage-frame", style: { "--fraction": String(jobProgress(current)) } },
          h("span", { class: "stage-percent" }, `${Math.round(jobProgress(current) * 100)}%`)),
        h("div", { class: "stage-body" },
        h("p", { class: "stage-topic" }, topicOf(current)),
        stageList(current),
        h("div", { class: "stage-foot" },
          h("p", { class: "stage-message" }, describeJob(current)),
          h("span", { class: "meta elapsed", dataset: { started: String(current.started) } }, duration(Date.now() / 1000 - current.started)),
          cancelButton(current, "quiet")))),
      current && current.finished && resultPanel(current),
      waiting.length > 0 && h("div", { class: "waiting" },
        h("h2", {}, "Next"),
        h("ul", {}, waiting.map((job) => h("li", {}, h("span", {}, job.label), h("span", { class: "meta" }, job.account_name), cancelButton(job, "quiet"))))));

    const spoken = isRunning ? current.stage : "";
    if (spoken !== shownStage) {
      shownStage = spoken;
      live.textContent = spoken ? `Now: ${spoken}` : "";
    }
  }

  const usage = state.hosted && h("span", {});
  async function showUsage() {
    const next = await api("/api/usage").catch(() => null);
    if (next) usage.textContent = usageText(next);
  }
  if (usage) {
    showUsage();
    onFinished(showUsage, signal);
  }

  const live = h("p", { class: "visually-hidden", role: "status" });
  showAccount();
  showMode();
  showJobs();
  fill(root, h("header", { class: "page-head" }, h("h1", {}, "What should it be about?")), form,
    h("div", { class: "composer-note" }, about, planNote(chatgpt), usage), problem, stage, live);

  onJobs(showJobs, signal);
  const timer = setInterval(() => {
    for (const element of stage.querySelectorAll(".elapsed")) {
      element.textContent = duration(Date.now() / 1000 - Number(element.dataset.started));
    }
  }, 1000);
  signal.addEventListener("abort", () => clearInterval(timer));
}
