// One draft: watch it, edit the texts, publish or delete it.

import { api, onFinished, onJobs, state } from "../api.js";
import { busy, button, choices, confirm, field, fill, h, icon, link, toast, update as updateIn } from "../dom.js";
import { VISIBILITIES, when } from "../format.js";
import { cancelButton, describeJob } from "../jobs.js";

const LIMITS = { title: 100, description: 5000, tags: 500 };

function counter(limit) {
  const element = h("span", { class: "counter" });
  return {
    element,
    update(length) {
      element.textContent = `${length} / ${limit}`;
      element.classList.toggle("is-over", length > limit);
      element.setAttribute("aria-label", `${length} of ${limit} characters`);
    },
  };
}

const splitTags = (text) => text.split(/[,\n]/).map((tag) => tag.trim().replace(/^#/, "")).filter(Boolean);
// YouTube counts the commas, and quotes around tags with spaces
const tagsLength = (tags) => tags.reduce((sum, tag) => sum + tag.length + (tag.includes(" ") ? 2 : 0), Math.max(0, tags.length - 1));

export async function renderDraft(root, { signal, parameter: id, setTitle, onLeave }) {
  let draft = await api(`/api/drafts/${encodeURIComponent(id)}`);
  const settings = await api("/api/settings");
  const configured = settings.groups.flatMap((group) => group.fields).find((entry) => entry.key === "youtube_visibility");
  let visibility = configured?.value || "unlisted";
  setTitle(draft.title || "Draft");

  const video = h("video", { src: `/media/${draft.id}/video`, poster: `/media/${draft.id}/thumbnail`, controls: true, playsinline: true, preload: "metadata", "aria-label": `Video: ${draft.title}` });
  const texts = h("section", { class: "draft-texts", "aria-label": "Texts" });
  const publishArea = h("section", { class: "card publish", "aria-label": state.hosted ? "Download" : "Publish" });
  const heading = h("h1", {});
  let read = null;
  let save = null;

  const isLocked = () => draft.status === "published" || draft.status === "publishing" || draft.is_busy;
  const isDirty = () => {
    if (!read || isLocked()) return false;
    const values = read();
    return values.title !== draft.title || values.description !== draft.description || values.tags.join("\n") !== draft.tags.join("\n");
  };

  function showTexts() {
    heading.textContent = draft.title || "Untitled";
    const counters = { title: counter(LIMITS.title), description: counter(LIMITS.description), tags: counter(LIMITS.tags) };
    const locked = isLocked();
    const title = h("input", { type: "text", value: draft.title, readOnly: locked });
    const description = h("textarea", { rows: 7, value: draft.description, readOnly: locked });
    const tags = h("textarea", { rows: 2, value: draft.tags.join(", "), readOnly: locked });
    const saveButton = button("Save changes", { onclick: () => busy(saveButton, async () => { await save(); toast("Saved."); }) });

    read = () => ({ title: title.value.trim().replace(/\s+/g, " "), description: description.value, tags: splitTags(tags.value) });
    save = async () => {
      const values = read();
      if (values.title.length > LIMITS.title || values.description.length > LIMITS.description || tagsLength(values.tags) > LIMITS.tags) {
        throw new Error("Some texts are longer than YouTube allows. Shorten them first.");
      }
      draft = await api(`/api/drafts/${draft.id}`, { method: "PATCH", body: values });
      heading.textContent = draft.title;
      update();
    };
    const update = () => {
      const values = read();
      counters.title.update(values.title.length);
      counters.description.update(values.description.length);
      counters.tags.update(tagsLength(values.tags));
      saveButton.disabled = !isDirty();
    };
    for (const element of [title, description, tags]) element.addEventListener("input", update);
    update();

    fill(texts,
      field("Title", title, { counter: counters.title.element }),
      field("Description", description, { counter: counters.description.element }),
      field("Tags", tags, { counter: counters.tags.element, help: "Separate them with commas.", optional: true }),
      !locked && h("p", { class: "actions" }, saveButton));
  }

  async function publish(element) {
    if (isDirty()) await save();
    const choice = VISIBILITIES.find((entry) => entry.value === visibility);
    const isSure = await confirm({
      title: `Publish as ${choice.label.toLowerCase()}?`,
      body: [
        h("p", {}, h("strong", {}, draft.title)),
        h("p", {}, `This uploads the video to the YouTube channel of ${draft.account_nickname}. ${choice.help}`),
      ],
      action: "Publish now",
      kind: "primary",
    });
    if (!isSure) return;
    await busy(element, async () => {
      try {
        await api(`/api/drafts/${draft.id}/publish`, { method: "POST", body: { visibility, confirm: true } });
      } finally {
        // Also if it was refused: the page may not show the latest state
        await reload().catch(() => {});
      }
    });
  }

  async function remove(element) {
    const isSure = await confirm({
      title: "Delete this draft?",
      body: h("p", {}, draft.status === "published"
        ? "This deletes the video from this computer. It stays on YouTube."
        : "The video and its texts are deleted. You cannot get them back."),
      action: "Delete",
    });
    if (!isSure) return;
    await busy(element, async () => {
      await api(`/api/drafts/${draft.id}`, { method: "DELETE" });
      onLeave(null);
      location.hash = "#/home";
      toast("Deleted.");
    });
  }

  function showPublish() {
    const job = state.jobs.find((entry) => entry.draft_id === draft.id && !entry.finished);
    const deleteButton = button("Delete", { kind: "quiet-danger", onclick: () => remove(deleteButton) });
    const download = h("a", { class: `button button-${state.hosted ? "primary" : "plain"}`, href: `/media/${draft.id}/video?download=1`, download: "" }, h("span", {}, state.hosted ? "Download the video" : "Download"));
    const facts = h("p", { class: "meta" }, `${draft.account_nickname} · ${when(draft.created)}`);

    if (state.hosted) {
      const end = new Date(draft.created).getTime() / 1000 + state.hosted.days_kept * 86400;
      const copy = (label, name) => button(`Copy ${label}`, { onclick: async () => {
        if (isDirty()) await save();
        await navigator.clipboard.writeText(draft[name]);
        toast("Copied.");
      } });
      fill(publishArea, h("h2", {}, "Ready to download"),
        h("p", { class: "help" }, "The video is yours. Copy the title and the description if you need them."),
        download,
        h("div", { class: "publish-copy" }, copy("title", "title"), copy("description", "description")),
        h("p", { class: "meta" }, `Deleted here on ${when(end)}`), facts,
        // Pexels asks for a link to it
        state.hosted.is_included && h("p", { class: "meta" }, "Photos provided by ", h("a", { class: "text-link", href: "https://www.pexels.com", target: "_blank", rel: "noopener noreferrer" }, "Pexels")),
        h("p", { class: "actions" }, deleteButton));
      return;
    }

    if (job || draft.status === "publishing" || draft.is_busy) {
      updateIn(publishArea, h("h2", { "data-key": "publishing" }, "Publishing"),
        h("div", { class: "bar", style: { "--fraction": String(job?.fraction || 0) } }),
        h("p", {}, job ? describeJob(job) : "This draft is being uploaded right now."),
        h("p", { class: "help" }, "Firefox opens to upload the video. Leave its window alone until it is done."),
        job && cancelButton(job, "quiet"), facts);
      return;
    }

    if (draft.status === "published") {
      fill(publishArea,
        h("h2", { class: "published" }, icon("check"), "Published"),
        draft.error && h("p", { class: "notice" }, draft.error),
        draft.url
          ? h("a", { class: "button button-primary", href: /^https:\/\//.test(draft.url) ? draft.url : "https://studio.youtube.com", target: "_blank", rel: "noopener noreferrer" }, icon("external"), h("span", {}, "Open on YouTube"))
          : h("p", {}, "YouTube did not tell its address. You find it in YouTube Studio."),
        facts, h("p", { class: "actions" }, download, deleteButton));
      return;
    }

    const help = h("p", { class: "help" });
    const showHelp = () => { help.textContent = VISIBILITIES.find((entry) => entry.value === visibility).help; };
    const publishButton = button("Publish to YouTube", { kind: "primary", onclick: () => publish(publishButton).catch((error) => { if (!error.isHandled) toast(error.message, "error"); }) });
    showHelp();
    fill(publishArea, h("h2", {}, "Publish"),
      draft.status === "failed" && h("div", { class: "problem", role: "alert" }, h("h3", {}, "The last try did not finish"), h("p", {}, draft.error)),
      choices("Who can see it?", "visibility", VISIBILITIES, visibility, (value) => { visibility = value; showHelp(); }),
      help, publishButton, facts, h("p", { class: "actions" }, download, deleteButton));
  }

  async function reload() {
    const wasLocked = isLocked();
    draft = await api(`/api/drafts/${draft.id}`);
    if (signal.aborted) return;
    if (wasLocked !== isLocked()) showTexts();
    showPublish();
  }

  onLeave(async () => !isDirty() || confirm({
    title: "Leave without saving?", body: h("p", {}, "Your changes to the texts are not saved yet."), action: "Discard changes", cancel: "Stay here",
  }));
  window.addEventListener("beforeunload", (event) => { if (isDirty()) event.preventDefault(); }, { signal });

  showTexts();
  showPublish();
  fill(root,
    h("header", { class: "page-head page-head-draft" }, link("Home", "#/home", "quiet", "back"), heading),
    h("div", { class: "draft-columns" }, h("div", { class: "player" }, video), texts, publishArea,
      draft.script && h("section", { class: "script" }, h("h2", {}, "Script"), h("p", {}, draft.script),
        draft.topic && h("p", { class: "meta" }, `Topic: ${draft.topic}`))));

  let hadJob = false;
  onJobs(() => {
    const hasJob = state.jobs.some((job) => job.draft_id === draft.id && !job.finished);
    if (hasJob || hadJob) showPublish();
    hadJob = hasJob;
  }, signal);
  onFinished((job) => { if (job.draft_id === draft.id) reload().catch(() => {}); }, signal);

  // Schedules and other windows publish as well, and may crash while they do
  async function refreshIfChanged() {
    if (document.hidden) return;
    const next = await api(`/api/drafts/${draft.id}`);
    if (!signal.aborted && (next.status !== draft.status || next.error !== draft.error)) await reload();
  }
  const timer = setInterval(() => refreshIfChanged().catch(() => {}), 15000);
  signal.addEventListener("abort", () => clearInterval(timer));
  document.addEventListener("visibilitychange", () => refreshIfChanged().catch(() => {}), { signal });
}
