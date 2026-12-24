// Schedules: what is made and published every day, without anybody watching.

import { api, onFinished } from "../api.js";
import { busy, button, choices, confirm, field, fill, h, icon, link, openDialog, toast } from "../dom.js";
import { PLATFORMS, until, when } from "../format.js";

const minutes = (time) => Number(time.slice(0, 2)) * 60 + Number(time.slice(3, 5));

function describeWork(schedule) {
  if (schedule.platform === "twitter") return "Writes a post and publishes it on X";
  return schedule.mode === "draft" ? "Makes a Short and keeps it as a draft" : "Makes a Short and publishes it on YouTube";
}

function describeLastRun(schedule) {
  if (!schedule.last_run) return "Has not run yet.";
  const time = when(schedule.last_run);
  if (schedule.last_status === "running") return `Running since ${time}.`;
  if (schedule.last_status === "success") return `Last run: ${time}, worked.`;
  return `Last run: ${time}, did not work.`;
}

function timesEditor(initial) {
  const list = h("div", { class: "times" });
  const add = (value) => {
    const input = h("input", { type: "time", value, required: true, "aria-label": "Time of day" });
    const item = h("span", { class: "time" }, input,
      h("button", { type: "button", class: "icon-button", "aria-label": "Remove this time", onclick: () => { if (list.children.length > 1) item.remove(); } }, icon("close")));
    list.append(item);
    return input;
  };
  initial.forEach(add);
  return {
    element: h("fieldset", { class: "field" }, h("legend", {}, "Every day at"), list,
      button("Add a time", { kind: "quiet", onclick: () => add("18:00").focus() }, "create")),
    read: () => [...list.querySelectorAll("input")].map((input) => input.value).filter(Boolean),
  };
}

function scheduleForm({ schedule, accounts, close, onSaved }) {
  const account = h("select", { value: schedule ? `${schedule.platform}/${schedule.account_id}` : null, disabled: Boolean(schedule), onchange: () => showMode() },
    accounts.map((entry) => h("option", { value: `${entry.platform}/${entry.id}` }, `${entry.nickname} (${PLATFORMS[entry.platform]})`)));
  const times = timesEditor(schedule?.times || ["10:00"]);
  let mode = schedule?.mode || "draft";
  const modeField = choices("What happens with the Short?", "mode",
    [{ value: "draft", label: "Keep it as a draft" }, { value: "publish", label: "Publish it" }], mode, (value) => { mode = value; showMode(); });
  const note = h("p", { class: "help" });
  const problem = h("p", { class: "form-error", role: "alert" });
  const submit = button(schedule ? "Save" : "Add the schedule", { kind: "primary", type: "submit" });

  const isYoutube = () => account.value.startsWith("youtube/");
  function showMode() {
    modeField.hidden = !isYoutube();
    if (!isYoutube()) note.textContent = "Posts are published without a review.";
    else note.textContent = mode === "draft" ? "You review it on Home and publish it yourself." : "It goes online without a review, with the visibility from Settings.";
  }
  showMode();

  return h("form", {
    onsubmit: (event) => {
      event.preventDefault();
      problem.textContent = "";
      const [platform, accountId] = account.value.split(/\/(.*)/);
      const body = { times: times.read(), mode: isYoutube() ? mode : "publish" };
      busy(submit, async () => {
        try {
          await (schedule
            ? api(`/api/schedules/${schedule.id}`, { method: "PATCH", body })
            : api("/api/schedules", { method: "POST", body: { ...body, platform, account_id: accountId } }));
        } catch (error) {
          problem.textContent = error.message;
          return;
        }
        close();
        toast("Saved.");
        onSaved();
      });
    },
  },
  h("div", { class: "dialog-body" }, field("Account", account), times.element, modeField, note, problem),
  h("footer", { class: "dialog-actions" }, button("Cancel", { onclick: close }), submit));
}

/** One day as a line, with a mark for every run and for the current time. */
function dayLine(schedules) {
  const now = new Date();
  const place = (value) => ({ "--at": String(value / 1440) });
  const runs = schedules.filter((schedule) => schedule.enabled)
    .flatMap((schedule) => schedule.times.map((time) => ({ time, name: schedule.account_name })));

  return h("div", { class: "day", role: "img", "aria-label": `Runs per day: ${runs.map((run) => run.time).sort().join(", ") || "none"}` },
    h("div", { class: "day-line" },
      runs.map((run) => h("span", { class: "day-run", style: place(minutes(run.time)), title: `${run.time} ${run.name}` })),
      h("span", { class: "day-now", style: place(now.getHours() * 60 + now.getMinutes()) })),
    h("div", { class: "day-hours" }, ["00", "06", "12", "18", "24"].map((hour) => h("span", {}, hour))));
}

export async function renderSchedules(root, { signal }) {
  let schedules = [];
  let accounts = [];
  let status = {};
  const content = h("div");

  async function load() {
    [schedules, accounts, status] = await Promise.all([api("/api/schedules"), api("/api/accounts"), api("/api/status")]);
    if (!signal.aborted) show();
  }
  const reload = () => load().catch((error) => { if (!error.isHandled) toast(error.message, "error"); });

  function edit(schedule) {
    openDialog(schedule ? "Edit the schedule" : "Add a schedule", (close) => scheduleForm({ schedule, accounts, close, onSaved: reload }));
  }

  function row(schedule) {
    const toggle = h("input", {
      type: "checkbox", role: "switch", checked: schedule.enabled, "aria-label": `Run ${schedule.account_name || "this schedule"}`,
      onchange: async () => {
        try {
          await api(`/api/schedules/${schedule.id}`, { method: "PATCH", body: { enabled: toggle.checked } });
        } catch (error) {
          toast(error.message, "error");
        }
        reload();
      },
    });
    const removeButton = button("Remove", {
      kind: "quiet-danger", onclick: async () => {
        if (!(await confirm({ title: "Remove this schedule?", body: h("p", {}, `${describeWork(schedule)}: this will no longer happen. Drafts and videos stay.`), action: "Remove" }))) return;
        await busy(removeButton, () => api(`/api/schedules/${schedule.id}`, { method: "DELETE" }));
        reload();
      },
    });
    const failure = schedule.last_status?.startsWith("failed") ? schedule.last_status.replace(/^failed:?\s*/, "") : "";

    return h("li", { class: schedule.enabled ? "" : "is-off" },
      h("div", { class: "schedule-times" }, schedule.times.map((time) => h("span", {}, time))),
      h("div", { class: "row-main" },
        h("h3", {}, schedule.account_name || "Removed account"),
        h("p", {}, describeWork(schedule)),
        h("p", { class: "meta" }, schedule.next_run ? `Next run ${until(schedule.next_run)}. ` : "Paused. ", describeLastRun(schedule)),
        failure && h("p", { class: "row-problem" }, icon("warning"), failure),
        schedule.is_orphan && h("p", { class: "row-problem" }, icon("warning"), "The account of this schedule was removed.")),
      h("div", { class: "row-actions" },
        h("label", { class: "switch" }, toggle, h("span", {}, schedule.enabled ? "On" : "Paused")),
        button("Edit", { kind: "quiet", onclick: () => edit(schedule) }), removeButton));
  }

  function show() {
    if (accounts.length === 0) {
      fill(content, h("div", { class: "empty" }, h("h2", {}, "First, add an account"),
        h("p", {}, "A schedule makes something for an account every day. There is no account yet."), link("Add an account", "#/accounts", "primary")));
      return;
    }
    if (schedules.length === 0) {
      fill(content, h("div", { class: "empty" }, h("h2", {}, "No schedules yet"),
        h("p", {}, "Let MoneyPrinter make a Short or a post at the same times every day. To begin with, keep them as drafts and publish the good ones yourself."),
        button("Add a schedule", { kind: "primary", onclick: () => edit(null) })));
      return;
    }
    fill(content,
      dayLine(schedules),
      !status.is_scheduler_open && h("p", { class: "notice" }, "The scheduler is not running. Restart the dashboard to start it."),
      h("section", { class: "rows rows-schedules" }, h("ul", { class: "card" }, schedules.map(row))),
      h("p", { class: "quiet" }, "Schedules only run while the dashboard or the MoneyPrinter menu is open on this computer."));
  }

  await load();
  fill(root, h("header", { class: "page-head" }, h("h1", {}, "Schedules"),
    accounts.length > 0 && button("Add a schedule", { onclick: () => edit(null) }, "create")), content);

  onFinished(reload, signal);
  const timer = setInterval(() => { if (!document.hidden && !document.querySelector("dialog[open]") && !content.contains(document.activeElement)) reload(); }, 30000);
  signal.addEventListener("abort", () => clearInterval(timer));
}
