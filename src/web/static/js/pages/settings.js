// Settings: the keys of config.json as a form. Secrets can be replaced, but never read.

import { api, state } from "../api.js";
import { chatgptPanel, loadChatGPT } from "../chatgpt.js";
import { busy, button, choices, confirm, externalLink, field, fill, h, icon, toast } from "../dom.js";
import { THEMES, getTheme, setTheme } from "../format.js";
import { accountSection } from "../hosted.js";

// Where people get a key they do not have yet
const KEY_PAGES = {
  groq_api_key: "https://console.groq.com/keys",
  openai_api_key: "https://platform.openai.com/api-keys",
  openrouter_api_key: "https://openrouter.ai/settings/keys",
  nanobanana2_api_key: "https://aistudio.google.com/apikey",
  pexels_api_key: "https://www.pexels.com/api/key/",
  assembly_ai_api_key: "https://www.assemblyai.com/dashboard/api-keys",
};

const CHECK_LABELS = { ok: "Works", warn: "Look at this", fail: "Fix this" };

export async function renderSettings(root, { signal, onLeave, parameter }) {
  const [settings, profiles, chatgpt] = await Promise.all([api("/api/settings"), api("/api/profiles"), loadChatGPT()]);
  const saved = new Map();
  const changes = new Map();
  const elements = new Map();
  let models = null;

  const saveButton = button("Save changes", { kind: "primary", onclick: () => busy(saveButton, save) });
  const discardButton = button("Discard", { kind: "quiet", onclick: () => { changes.clear(); show(); } });
  const saveText = h("p", {});
  const saveBar = h("div", { class: "save-bar", role: "region", "aria-label": "Unsaved changes", hidden: true }, saveText, discardButton, saveButton);
  const groupsArea = h("div", { class: "settings-groups" });
  const checkArea = h("section", { class: "check", "aria-live": "polite" });
  const modelList = h("datalist", { id: "models" });

  for (const entry of settings.groups.flatMap((group) => group.fields)) saved.set(entry.key, entry);
  const valueOf = (key) => (changes.has(key) ? changes.get(key) : saved.get(key)?.value);

  function change(key, value) {
    const before = saved.get(key);
    const isSame = before.kind === "secret" ? value === null : JSON.stringify(value) === JSON.stringify(before.value);
    if (isSame) changes.delete(key);
    else changes.set(key, value);
    showVisible();
  }

  function showVisible() {
    for (const [key, element] of elements) {
      const when = saved.get(key).when;
      element.hidden = Boolean(when) && !when.values.includes(valueOf(when.key));
    }
    const hasChanges = changes.size > 0;
    const isNew = hasChanges && saveBar.hidden;
    saveBar.hidden = !hasChanges;
    document.documentElement.classList.toggle("has-save-bar", hasChanges);
    // The bar appears on top of the page, maybe on the field that is being changed
    if (isNew) document.activeElement?.scrollIntoView({ block: "nearest" });
    saveText.textContent = changes.size === 1 ? "1 unsaved change" : `${changes.size} unsaved changes`;
  }

  function secretControl(entry) {
    const input = h("input", { type: "password", autocomplete: "new-password", spellcheck: "false", placeholder: entry.is_set ? "Enter a new one to replace it" : "Not set", oninput: () => change(entry.key, input.value.trim() || null) });
    const remove = entry.is_set && button("Remove", { kind: "quiet-danger", onclick: () => { input.value = ""; input.placeholder = "Will be removed"; change(entry.key, ""); } });
    const page = !entry.is_set && !entry.environment && KEY_PAGES[entry.key];
    let status = "";
    if (entry.is_set) status = "A key is saved. It cannot be shown again.";
    else if (entry.environment) status = `Uses the environment variable ${entry.environment}.`;
    if (entry.key === "dashboard_password" && entry.is_set) status = "A password is set.";
    return { control: input, extra: remove || (page && externalLink("Get a key", page, "quiet")), status };
  }

  function control(entry) {
    const { key, kind } = entry;
    const value = valueOf(key);
    if (kind === "secret") return secretControl(entry);
    if (kind === "select" || kind === "profile") {
      const options = kind === "profile"
        ? [{ value: "", label: "None" }, ...profiles.map((profile) => ({ value: profile.id, label: profile.name }))]
        : entry.options;
      const select = h("select", { value, onchange: () => change(key, select.value) }, options.map((option) => h("option", { value: option.value }, option.label)));
      return { control: select };
    }
    if (kind === "number") {
      const input = h("input", { type: "number", value, min: entry.minimum, max: entry.maximum, step: 1, class: "short", oninput: () => change(key, input.value === "" ? null : Number(input.value)) });
      return { control: input };
    }
    if (kind === "numbers") {
      const input = h("input", { type: "text", inputmode: "numeric", value: value.join(", "), oninput: () => change(key, input.value.split(/[\s,]+/).filter(Boolean).map(Number)) });
      return { control: input };
    }
    const input = h("input", { type: kind === "url" ? "url" : "text", value, list: kind === "model" ? "models" : null, spellcheck: "false", autocomplete: "off", oninput: () => change(key, input.value.trim()) });
    if (kind === "model") input.addEventListener("focus", loadModels, { once: true });
    return { control: input };
  }

  async function loadModels() {
    // The list belongs to the saved service. Others only work after saving.
    models ||= await api("/api/models").catch(() => ({ models: [] }));
    fill(modelList, models.models.map((name) => h("option", { value: name })));
  }

  function settingRow(entry) {
    if (entry.kind === "bool") {
      const input = h("input", { type: "checkbox", role: "switch", checked: valueOf(entry.key), onchange: () => change(entry.key, input.checked) });
      return h("div", { class: "field setting-switch" }, h("label", { class: "switch" }, input, h("span", {}, entry.label)), entry.help && h("p", { class: "help" }, entry.help));
    }
    if (entry.kind === "multi") {
      const read = (option, isOn) => entry.options.map((item) => item.value).filter((item) => (item === option ? isOn : valueOf(entry.key).includes(item)));
      return h("fieldset", { class: "field" }, h("legend", {}, entry.label), h("div", { class: "checks" }, entry.options.map((option) => {
        const input = h("input", { type: "checkbox", checked: valueOf(entry.key).includes(option.value), onchange: () => change(entry.key, read(option.value, input.checked)) });
        return h("label", {}, input, h("span", {}, option.label));
      })));
    }
    const { control: element, extra, status } = control(entry);
    const row = field(entry.label, element, { help: [status, entry.help].filter(Boolean).join(" ") });
    if (extra) {
      const wrap = h("div", { class: "with-extra" });
      element.replaceWith(wrap);
      wrap.append(element, extra);
    }
    return row;
  }

  function show() {
    elements.clear();
    fill(groupsArea, settings.groups.filter((group) => group.fields.length > 0).map((group) => h("section", { class: "settings-group", id: `group-${group.id}`, "aria-labelledby": `title-${group.id}` },
      h("div", { class: "settings-title" }, h("h2", { id: `title-${group.id}`, tabindex: "-1" }, group.title), group.help && h("p", {}, group.help)),
      h("div", { class: "card settings-fields" }, group.id === "writing" && !state.hosted && account, group.fields.map((entry) => {
        const row = settingRow(entry);
        elements.set(entry.key, row);
        return row;
      }),
      group.id === "app" && h("div", { class: "field setting-plain" }, choices("Theme of this browser", "theme",
        Object.entries(THEMES).map(([value, label]) => ({ value, label })), getTheme(), setTheme)),
      group.id === "app" && state.needsLogin && h("p", { class: "field setting-plain" },
        button("Log out", { onclick: () => window.dispatchEvent(new CustomEvent("mpv2-logout")) }))))),
    state.hosted && accountSection());
    showVisible();
  }

  async function save() {
    const values = Object.fromEntries([...changes].filter(([, value]) => value !== undefined));
    const empty = [...changes].find(([, value]) => value === null);
    if (empty) throw new Error(`${saved.get(empty[0]).label}: enter a number.`);
    const next = await api("/api/settings", { method: "PATCH", body: { values } });
    settings.groups = next.groups;
    settings.problem = next.problem;
    for (const entry of next.groups.flatMap((group) => group.fields)) saved.set(entry.key, entry);
    changes.clear();
    models = null;
    show();
    toast(`Saved. New ${state.hosted ? "Shorts" : "videos and posts"} use it right away.`);
  }

  /** Leads from a line of the setup check to the setting it is about. */
  function settingButton(key) {
    const row = elements.get(key);
    if (!row || row.hidden) return null;
    return button("Go to the setting", { kind: "quiet", onclick: () => {
      const current = elements.get(key);
      current.scrollIntoView({ block: "center" });
      current.querySelector("input, select, textarea")?.focus({ preventScroll: true });
    } });
  }

  const checkButton = button("Check setup", { onclick: () => busy(checkButton, runCheck) }, "check");

  async function runCheck() {
    if (changes.size > 0) await save();
    fill(checkArea, h("p", { class: "quiet" }, "Checking Python, Firefox, and the services you chose..."));
    let results;
    try {
      results = await api("/api/settings/check", { method: "POST" });
    } catch (error) {
      fill(checkArea);
      throw error;
    }
    const failures = results.filter((result) => result.level === "fail").length;
    const order = { fail: 0, warn: 1, ok: 2 };
    fill(checkArea,
      h("h2", {}, failures === 0 ? "Everything needed is in place" : failures === 1 ? "One thing needs fixing" : `${failures} things need fixing`),
      h("ul", {}, results.sort((one, other) => order[one.level] - order[other.level]).map((result) => h("li", { class: `check-${result.level}` },
        h("span", { class: "check-label" }, icon(result.level === "ok" ? "check" : "warning"), CHECK_LABELS[result.level]),
        h("div", {}, h("p", {}, result.text), settingButton(result.setting))))));
  }

  const account = !state.hosted && chatgptPanel(chatgpt, { signal, onChange: takeAccount });

  /** Signing in selects ChatGPT as the service. Other changes on the page are kept. */
  async function takeAccount() {
    const next = await api("/api/settings");
    settings.groups = next.groups;
    for (const entry of next.groups.flatMap((group) => group.fields)) saved.set(entry.key, entry);
    changes.delete("llm_provider");
    models = null;
    show();
  }

  show();
  fill(root,
    h("header", { class: "page-head" }, h("h1", {}, "Settings"), !state.hosted && checkButton),
    settings.problem && h("div", { class: "problem", role: "alert" }, h("h2", {}, "config.json cannot be used"), h("p", {}, settings.problem)),
    checkArea,
    h("div", { class: "settings-columns" },
      h("nav", { class: "settings-nav", "aria-label": "Sections" }, h("ul", {}, [...settings.groups.filter((group) => group.fields.length > 0), state.hosted && { id: "account", title: "Account" }].filter(Boolean).map((group) => h("li", {},
        h("button", { type: "button", onclick: () => { const title = document.getElementById(`title-${group.id}`); title.scrollIntoView({ block: "start" }); title.focus({ preventScroll: true }); } }, group.title))))),
      groupsArea),
    modelList, saveBar);

  // A link can lead to a section, once the page is on the screen
  if (parameter) requestAnimationFrame(() => setTimeout(() => {
    document.getElementById(`title-${parameter}`)?.scrollIntoView({ block: "start" });
    document.querySelector(`#group-${CSS.escape(parameter)} input[type=password]:not([hidden] *)`)?.focus({ preventScroll: true });
  }));

  onLeave(async () => changes.size === 0 || confirm({
    title: "Leave without saving?", body: h("p", {}, "Your changes to the settings are not saved yet."), action: "Discard changes", cancel: "Stay here",
  }));
  signal.addEventListener("abort", () => document.documentElement.classList.remove("has-save-bar"));
  window.addEventListener("beforeunload", (event) => { if (changes.size > 0) event.preventDefault(); }, { signal });
}
