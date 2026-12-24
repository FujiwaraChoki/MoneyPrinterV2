// Posts for X: write one or let the model write it, edit it, publish it.

import { api, onFinished, onJobs, state } from "../api.js";
import { loadChatGPT, planNote } from "../chatgpt.js";
import { busy, button, confirm, field, fill, h, link, toast, update as updateIn } from "../dom.js";
import { postLength, when } from "../format.js";
import { cancelButton, describeJob } from "../jobs.js";

const LIMIT = 280;
const STORAGE_KEY = "mpv2-posts";

// What was written for each account. Kept for the tab, so a reload loses nothing.
function loadTexts() {
  try {
    return JSON.parse(sessionStorage.getItem(STORAGE_KEY)) || {};
  } catch {
    return {};
  }
}

function saveTexts(texts) {
  try {
    sessionStorage.setItem(STORAGE_KEY, JSON.stringify(texts));
  } catch {
    // Then the text only lasts until the page is reloaded
  }
}

const remembered = { accountId: "", seenJobs: new Set() };

export async function renderPosts(root, { signal }) {
  const [everyAccount, chatgpt, firstPosts] = await Promise.all([api("/api/accounts"), loadChatGPT(), api("/api/posts")]);
  const accounts = everyAccount.filter((account) => account.platform === "twitter");
  let posts = firstPosts;

  if (accounts.length === 0) {
    fill(root,
      h("div", { class: "empty" },
        h("h1", {}, "First, add an X account"),
        h("p", {}, state.hosted
          ? "Tell MoneyPrinter what the account posts about, and it suggests posts. You publish them yourself."
          : "Tell MoneyPrinter what the account posts about. It uses a Firefox profile that is already logged in to X."),
        link("Add an account", "#/accounts", "primary")));
    return;
  }

  if (!accounts.some((account) => account.id === remembered.accountId)) remembered.accountId = accounts[0].id;
  const texts = loadTexts();

  const select = h("select", { value: remembered.accountId, onchange: () => { remembered.accountId = select.value; showAccount(); } },
    accounts.map((account) => h("option", { value: account.id }, account.nickname)));
  const about = h("span", {});
  const count = h("span", { class: "counter" });
  const text = h("textarea", { rows: 4, class: "post-text", placeholder: "Write something, or let the model make a suggestion.", oninput: () => { texts[select.value] = text.value; saveTexts(texts); update(); } });
  const write = button("Suggest a post", { onclick: () => busy(write, suggest) });
  const publish = button("Post on X", { kind: "primary", onclick: () => post().catch((error) => { if (!error.isHandled) toast(error.message, "error"); }) });
  const progress = h("div", { class: "post-progress" });
  const history = h("div");

  function currentJob() {
    return state.jobs.filter((job) => job.account_id === select.value && !job.finished).at(-1);
  }

  function update() {
    const length = postLength(text.value.trim());
    count.textContent = `${length} / ${LIMIT}`;
    count.classList.toggle("is-over", length > LIMIT);
    const job = currentJob();
    write.disabled = Boolean(job);
    publish.disabled = Boolean(job) || length === 0 || length > LIMIT;
    updateIn(progress, job && [h("p", {}, describeJob(job)), cancelButton(job, "quiet")]);
  }

  function showAccount() {
    const account = accounts.find((entry) => entry.id === select.value);
    about.textContent = account.problem || `Posts about: ${account.subject}`;
    about.classList.toggle("is-problem", Boolean(account.problem));
    text.value = texts[account.id] || "";
    update();
  }

  async function suggest() {
    if (text.value.trim() && !(await confirm({
      title: "Replace your text?", body: h("p", {}, "The suggestion takes the place of what is written now."), action: "Replace it", kind: "primary",
    }))) return;
    await api("/api/posts/generate", { method: "POST", body: { account_id: select.value } });
  }

  async function post() {
    if (state.hosted) {
      // Opens the form of X with the text, the user is logged in there
      window.open(`https://x.com/intent/post?text=${encodeURIComponent(text.value.trim())}`, "_blank", "noopener,noreferrer");
      return;
    }
    const account = accounts.find((entry) => entry.id === select.value);
    const isSure = await confirm({
      title: `Post as ${account.nickname}?`,
      body: [h("blockquote", { class: "post-preview" }, text.value.trim()), h("p", {}, "Everybody on X can see it right away.")],
      action: "Post on X", kind: "primary",
    });
    if (!isSure) return;
    await busy(publish, () => api("/api/posts/publish", { method: "POST", body: { account_id: account.id, text: text.value.trim(), confirm: true } }));
    update();
  }

  function showHistory() {
    fill(history, posts.length > 0 && h("h2", {}, "Published"), posts.length === 0
      ? null
      : h("ul", { class: "post-list" }, posts.map((entry) => h("li", {},
        h("p", {}, entry.text), h("p", { class: "meta" }, [entry.account_name, when(entry.date)].filter(Boolean).join(" · "))))));
  }

  // Jobs may have ended while another page was open. A text that was published must not
  // stay in the editor, or it is easily published twice.
  function clearPublished() {
    for (const job of state.jobs) {
      const key = `published-${job.id}`;
      if (job.kind !== "publish_tweet" || job.status !== "done" || texts[key]) continue;
      texts[key] = true;
      if (texts[job.account_id]?.trim() !== job.label) continue;
      texts[job.account_id] = "";
      if (job.account_id === select.value) text.value = "";
    }
  }

  function takeResults() {
    clearPublished();
    for (const job of [...state.jobs].reverse()) {
      if (job.kind !== "generate_tweet" || job.status !== "done" || remembered.seenJobs.has(job.id)) continue;
      remembered.seenJobs.add(job.id);
      const seenBefore = texts[`job-${job.account_id}`] === job.id;
      texts[`job-${job.account_id}`] = job.id;
      if (!seenBefore) texts[job.account_id] = job.result.text;
      if (!seenBefore && job.account_id === select.value) text.value = job.result.text;
    }
    saveTexts(texts);
    update();
  }

  showAccount();
  showHistory();
  fill(root,
    h("header", { class: "page-head" }, h("h1", {}, "What's on your mind?")),
    h("section", { class: "card composer", "aria-label": "Write a post" },
      field("Post", text, { isLabelHidden: true }),
      progress,
      h("div", { class: "composer-foot" }, field("Account", select, { isLabelHidden: true }), count, write, publish)),
    h("div", { class: "composer-note" }, about, planNote(chatgpt)),
    h("section", { class: "post-history", "aria-label": "Published" }, history));

  onJobs(takeResults, signal);
  onFinished(async (job) => {
    if (job.kind !== "publish_tweet" || job.status !== "done") return;
    posts = await api("/api/posts").catch(() => posts);
    if (!signal.aborted) showHistory();
  }, signal);
}
