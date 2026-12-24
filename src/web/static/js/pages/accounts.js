// Accounts: add, edit and remove the accounts of both platforms.

import { api, state } from "../api.js";
import { busy, button, choices, confirm, field, fill, h, icon, openDialog, toast } from "../dom.js";
import { plural } from "../format.js";

const LANGUAGES = ["English", "German", "Spanish", "French", "Italian", "Portuguese", "Dutch", "Polish", "Turkish", "Hindi", "Arabic", "Japanese", "Korean", "Chinese"];

function profileField(profiles, value, isRequired) {
  const none = profiles.length > 0 ? "Choose a profile" : "No Firefox profile found";
  const select = h("select", { value, required: isRequired },
    h("option", { value: "" }, isRequired ? none : "None, only make drafts"),
    profiles.map((profile) => h("option", { value: profile.id }, profile.name)));
  const path = h("span", { class: "path" });
  const show = () => { path.textContent = profiles.find((profile) => profile.id === select.value)?.path || ""; };
  select.addEventListener("change", show);
  show();
  return [select, h("span", {}, path,
    !isRequired && " Only needed to publish.",
    " Log in to the account in this profile once, then close Firefox. To create one, open about:profiles in Firefox. Not in the list? Enter its folder as firefox_profile in config.json.")];
}

function accountForm({ account, platform, profiles, defaultProfile, onSaved, close }) {
  const isYoutube = platform === "youtube";
  const nickname = h("input", { type: "text", value: account?.nickname || "", maxlength: 60, required: true, autocomplete: "off" });
  const subject = h("textarea", { rows: 2, value: account?.subject || "", maxlength: 500, required: true, placeholder: isYoutube ? "Strange but true stories from history" : "News and opinions about home espresso" });
  const persona = h("textarea", { rows: 3, value: account?.persona || "", maxlength: 2000, placeholder: "Dry humour, short sentences, speaks to the viewer directly. Never uses the word \"amazing\"." });
  const language = h("input", { type: "text", value: account?.language || "English", maxlength: 60, required: true, list: "languages" });
  const channel = h("input", { type: "text", value: account?.channel_id || "", maxlength: 300, placeholder: "UC...", autocomplete: "off", spellcheck: "false" });
  // A profile on a drive that is not connected right now is not in the list
  const isProfileGone = Boolean(account?.profile_id) && !profiles.some((entry) => entry.id === account.profile_id);
  const [profile, profileHelp] = profileField(profiles, account ? (isProfileGone ? "" : account.profile_id) : defaultProfile, !isYoutube && !state.hosted);
  const problem = h("p", { class: "form-error", role: "alert" });
  const submit = button(account ? "Save" : state.hosted ? "Add the channel" : "Add the account", { kind: "primary", type: "submit" });

  return h("form", {
    onsubmit: (event) => {
      event.preventDefault();
      problem.textContent = "";
      const values = { nickname: nickname.value, subject: subject.value, persona: persona.value };
      if (profile.value || !isProfileGone) values.profile_id = profile.value;
      if (isYoutube) Object.assign(values, { language: language.value, channel_id: channel.value });
      busy(submit, async () => {
        try {
          await api(`/api/accounts/${platform}${account ? `/${encodeURIComponent(account.id)}` : ""}`, { method: account ? "PATCH" : "POST", body: { values } });
        } catch (error) {
          problem.textContent = error.message;
          return;
        }
        close();
        toast(account ? "Saved." : `${values.nickname} was added.`);
        onSaved();
      });
    },
  },
  h("div", { class: "dialog-body" },
    field("Name", nickname, { help: "Only for you, nobody else sees it." }),
    field(isYoutube ? "What is the channel about?" : "What does it post about?", subject),
    field("Voice and style", persona, { optional: true, help: "How texts should sound. Used for every script and title." }),
    isYoutube && field("Language", language),
    isYoutube && h("datalist", { id: "languages" }, LANGUAGES.map((name) => h("option", { value: name }))),
    !state.hosted && field("Firefox profile", profile, { help: profileHelp }),
    isYoutube && !state.hosted && field("Channel ID", channel, { optional: true, help: "Only if the Google account has several channels. A link to the channel works too." }),
    problem),
  h("footer", { class: "dialog-actions" }, button("Cancel", { onclick: close }), submit));
}

export async function renderAccounts(root, { signal }) {
  let accounts = [];
  let profiles = [];
  let defaultProfile = "";

  const list = h("div");
  const addLabel = state.hosted ? "Add a channel" : "Add an account";

  async function load() {
    [accounts, profiles] = await Promise.all([api("/api/accounts"), api("/api/profiles")]);
    defaultProfile = profiles[0]?.id || "";
    if (!signal.aborted) show();
  }

  function edit(account, platform) {
    openDialog(account ? `Edit ${account.nickname}` : state.hosted ? "Add a channel" : platform === "youtube" ? "Add a YouTube account" : "Add an X account",
      (close) => accountForm({ account, platform, profiles, defaultProfile, close, onSaved: () => load().catch((error) => toast(error.message, "error")) }));
  }

  function add() {
    if (state.hosted) {
      edit(null, "youtube");
      return;
    }
    let platform = "youtube";
    openDialog("Add an account", (close) => [
      h("div", { class: "dialog-body" },
        choices("Where does it publish?", "platform", [{ value: "youtube", label: "YouTube Shorts" }, { value: "twitter", label: "X" }], platform, (value) => { platform = value; })),
      h("footer", { class: "dialog-actions" }, button("Cancel", { onclick: close }),
        button("Continue", { kind: "primary", onclick: () => { close(); edit(null, platform); } })),
    ]);
  }

  async function remove(account, element) {
    const isSure = await confirm({
      title: `Remove ${account.nickname}?`,
      body: h("p", {}, state.hosted
        ? "This removes the description of the channel. Your Shorts stay."
        : "This removes the account and its schedules from MoneyPrinter. The account itself, its videos and your drafts stay."),
      action: "Remove",
    });
    if (!isSure) return;
    await busy(element, async () => {
      await api(`/api/accounts/${account.platform}/${encodeURIComponent(account.id)}`, { method: "DELETE" });
      toast(`${account.nickname} was removed.`);
      await load();
    });
  }

  function row(account) {
    const removeButton = button("Remove", { kind: "quiet-danger", onclick: () => remove(account, removeButton) });
    const count = account.platform === "youtube" ? plural(account.published, "Short", "Shorts") : plural(account.published, "post", "posts");
    return h("li", {},
      h("div", { class: "row-main" },
        h("h3", {}, account.nickname),
        h("p", {}, account.subject),
        account.persona && h("p", { class: "persona" }, account.persona),
        account.problem && h("p", { class: "row-problem" }, icon("warning"), account.problem),
        account.publish_problem && h("p", { class: "row-note" }, account.publish_problem),
        h("p", { class: "meta" }, [!state.hosted && `${count} published`, account.language, account.profile_name && `Firefox profile ${account.profile_name}`, account.channel_id]
          .filter(Boolean).map((fact) => h("span", {}, fact)))),
      h("div", { class: "row-actions" }, button("Edit", { kind: "quiet", onclick: () => edit(account, account.platform) }), removeButton));
  }

  function show() {
    if (accounts.length === 0) {
      fill(list, h("div", { class: "empty" },
        h("h2", {}, state.hosted ? "No channels yet" : "No accounts yet"),
        h("p", {}, state.hosted
          ? "A channel says what your Shorts are about, in which language they are, and how they sound."
          : "An account describes a YouTube channel or an X profile: what it is about, how it sounds, and which Firefox profile is logged in to it. To make drafts for YouTube, you do not need a Firefox profile."),
        button(addLabel, { kind: "primary", onclick: add })));
      return;
    }
    fill(list, [["youtube", "YouTube"], ["twitter", "X"]].map(([platform, name]) => {
      const own = accounts.filter((account) => account.platform === platform);
      return own.length > 0 && h("section", { class: "rows" }, !state.hosted && h("h2", {}, name), h("ul", { class: "card" }, own.map(row)));
    }));
  }

  await load();
  fill(root, h("header", { class: "page-head" }, h("h1", {}, state.hosted ? "Channels" : "Accounts"),
    accounts.length > 0 && button(addLabel, { onclick: add }, "create")), list);
}
