// Shows what a job is doing.

import { api } from "./api.js";
import { busy, button, h, icon } from "./dom.js";
import { STAGES, duration } from "./format.js";

export async function cancelJob(job, element) {
  await busy(element, () => api(`/api/jobs/${job.id}/cancel`, { method: "POST" }));
}

export function describeJob(job) {
  if (job.status === "queued") return "Waiting for its turn";
  if (job.status === "cancelling") return "Stopping after the current step...";
  return job.message || "Starting...";
}

const KINDS = {
  create_short: "New Short", publish_draft: "Publishing to YouTube", generate_tweet: "Writing a post", publish_tweet: "Posting on X",
};
export const jobKind = (job) => KINDS[job.kind] || "Working";

export function cancelButton(job, kind = "plain") {
  if (!job.can_cancel) return null;
  return button("Cancel", { kind, "data-key": `cancel-${job.id}`, onclick: (event) => cancelJob(job, event.currentTarget) });
}

/** How much of the whole job is done, from 0 to 1. The server only knows it per stage. */
export function jobProgress(job) {
  const position = Object.keys(STAGES).indexOf(job.stage);
  if (job.kind !== "create_short" || position < 0) return job.fraction;
  return (position + job.fraction) / Object.keys(STAGES).length;
}

/** The stages of a video as a list. */
export function stageList(job) {
  const reached = new Map(job.stages.map((stage) => [stage.name, stage]));
  const names = [...Object.keys(STAGES), ...job.stages.map((stage) => stage.name).filter((name) => !STAGES[name])];
  const isActive = job.status === "running" || job.status === "cancelling";

  return h("ol", { class: "steps", "aria-label": "Steps", "data-key": job.id }, names.map((name) => {
    const stage = reached.get(name);
    const isNow = isActive && name === job.stage;
    let status = "is-later";
    if (isNow) status = "is-now";
    else if (stage?.finished) status = "is-done";
    else if (stage) status = "is-stopped";
    // Skipped, because the user entered a topic
    else if (name === "topic" && job.stages.length > 0) status = "is-done";

    let note = "";
    if (stage?.finished) note = duration(stage.finished - stage.started);
    else if (status === "is-done") note = "Yours";
    else if (isNow) note = `${Math.round(job.fraction * 100)}%`;

    return h("li", { class: status, "aria-current": isNow ? "step" : null },
      status === "is-done" ? icon("check") : h("span", { class: "step-dot" }),
      h("span", { class: "step-name" }, STAGES[name] || name),
      h("span", { class: "step-note" }, note));
  }));
}
