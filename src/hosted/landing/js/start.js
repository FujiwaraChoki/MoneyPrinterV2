// The first steps: four questions, then the press makes a Short out of the answers. It plays
// here before anybody pays, and becomes a video afterwards. See src/hosted/start.py.

import { api, connect, loadSession, onFinished, onJobs, state } from "../../js/api.js";
import { fill, h } from "../../js/dom.js";
import { forgetWaitingTopic, getWaitingTopic, priceText } from "../../js/hosted.js";
import { Player } from "./player.js";

const GROUNDS = { subject: "#ffc61a", language: "#ffb0cf", tone: "#c3b2ff", topic: "#6fe0b7", script: "#ff8a66", images: "#8fd0ff", voice: "#ffb0cf", dark: "#141416" };
const STEPS = [["subject", "What it is about"], ["language", "Language"], ["tone", "Tone"], ["topic", "First topic"]];
const SKIP_KEY = "mpv2-skipped-start";
const SCENES_ON_NOTE = 5;

const SUBJECTS = ["Strange history", "Deep sea creatures", "Space, but unsettling", "Psychology tricks", "How money works", "Food science", "Unsolved mysteries", "Why buildings fall down"];
const LANGUAGES = [
  ["English", "Hello", "en"], ["German", "Hallo", "de"], ["Spanish", "Hola", "es"], ["French", "Bonjour", "fr"], ["Italian", "Ciao", "it"],
  ["Portuguese", "Olá", "pt"], ["Dutch", "Hoi", "nl"], ["Polish", "Cześć", "pl"], ["Turkish", "Merhaba", "tr"], ["Hindi", "नमस्ते", "hi"],
  ["Arabic", "مرحبا", "ar"], ["Japanese", "こんにちは", "ja"], ["Korean", "안녕하세요", "ko"], ["Chinese", "你好", "zh"],
];
const TONES = [
  ["Calm narrator", "Honey never spoils. Not even after three thousand years.", "A calm documentary narrator. Precise and quietly amazed. Short, clear sentences, no exaggeration."],
  ["Excited friend", "Okay, so honey? It literally never goes bad!", "An excited friend who just found out about this and has to tell you. Casual, fast, talks to the viewer directly."],
  ["Dry wit", "Honey never spoils. Unlike most of my plans.", "Deadpan and dry. States absurd facts with a straight face, with one understated joke per video."],
  ["Storyteller", "They opened the tomb. Inside was a jar of honey. Still good.", "A storyteller at a campfire. Builds suspense, starts in the middle of the scene and saves the answer for the end."],
];

const root = document.documentElement;
const main = document.getElementById("main");
const status = document.querySelector(".spoken-status");
const isStill = matchMedia("(prefers-reduced-motion: reduce)");

const answers = { subject: "", language: "", persona: TONES[0][2], name: "", topic: "", accountId: "" };
let start = { preview: null, account: null, previews_left: 0 };
let ideas = null;
let mint = null;
let player = null;
let sample = null;
// Goes up with every step, so that what is still running for an old one can stop
let turn = 0;
// What the mint has to know if it is ready later than the page
let scene = { ground: "subject", place: null };

const fileUrl = (name) => `/api/start/files/${name}`;
const short = (text, most) => (text.length > most ? `${text.slice(0, most - 1).trimEnd()}…` : text);
const isTall = () => matchMedia("(max-width: 900px), (max-aspect-ratio: 9 / 10)").matches;
const wait = (seconds) => new Promise((resolve) => { setTimeout(resolve, seconds * 1000); });
const code = () => LANGUAGES.find(([name]) => name === answers.language)?.[2].toUpperCase() || "";

// The page

function setGround(name) {
  scene.ground = name;
  root.style.setProperty("--ground", GROUNDS[name]);
  root.classList.toggle("is-dark", name === "dark");
  document.querySelector("meta[name=theme-color]").content = GROUNDS[name];
  mint?.setGround(GROUNDS[name]);
}

function showStep(name) {
  const at = STEPS.findIndex(([step]) => step === name);
  fill(document.querySelector(".inks"), STEPS.map(([step, label], index) => h("li", {
    class: at < 0 || index < at ? "is-done" : "", "aria-current": step === name ? "step" : null,
  }, h("span", { class: "hidden-text" }, label))));
}

/** Shows a scene. The slots in it are where the notes go. */
function show(kind, ...children) {
  turn += 1;
  sample?.pause();
  mint?.stop();
  fill(main, h("div", { class: `scene ${kind}` }, children));
  window.scrollTo(0, 0);
  return turn;
}

const slot = (...children) => h("div", { class: "slot" }, children);

function back(to) {
  return h("button", { type: "button", class: "plain", onclick: to }, "Back");
}

function follow(element, options) {
  drawMain();
  scene.place = () => { follow(element, options); drawMain(); mint.setDesign(1, answers.subject ? 1 : 0); };
  if (!mint) return;
  mint.main = 1;
  mint.place(0, null);
  mint.place(2, null);
  mint.place(1, element, options);
}

function drawMain(unit = "") {
  // Without WebGL, the paper is an element with the same words
  const paper = main.querySelector(".scene > .slot");
  if (paper) paper.dataset.text = answers.topic || answers.subject;
  if (!mint) return;
  mint.engrave(1, { topic: short(answers.topic || answers.subject, 90), issuer: short(answers.name, 26), unit });
  mint.setInk(1, mint.mixInk(answers.subject || "money"));
}

// 1. What is it about?

function askSubject() {
  setGround("subject");
  showStep("subject");
  const input = h("textarea", {
    class: "big", rows: 1, maxlength: 200, value: answers.subject, placeholder: "Strange history",
    "aria-label": "What is your channel about?", enterkeyhint: "next", spellcheck: "false",
    oninput: () => change(input.value),
    onkeydown: (event) => { if (event.key === "Enter") { event.preventDefault(); form.requestSubmit(); } },
  });
  const go = h("button", { class: "go", type: "submit" }, "Next");
  let typing = 0;

  function change(text) {
    answers.subject = text.replace(/\s+/g, " ").trimStart();
    answers.topic = "";
    ideas = null;
    go.disabled = !answers.subject.trim();
    // Every letter prints a bit more of the note
    mint?.setDesign(1, Math.min(1, answers.subject.trim().length / 16));
    clearTimeout(typing);
    typing = setTimeout(drawMain, 60);
  }

  async function type(text) {
    const mine = turn;
    input.value = "";
    for (let at = 1; at <= text.length; at++) {
      if (mine !== turn || !text.startsWith(input.value)) return;
      input.value = text.slice(0, at);
      change(input.value);
      if (!isStill.matches) await wait(0.028);
    }
    go.focus();
  }

  const form = h("form", {
    class: "ask",
    onsubmit: (event) => {
      event.preventDefault();
      answers.subject = answers.subject.trim();
      if (answers.subject) askLanguage(); else input.focus();
    },
  }, input,
  h("div", { class: "chips", role: "group", "aria-label": "Ideas" }, SUBJECTS.map((subject) => h("button", { type: "button", onclick: () => type(subject) }, subject))),
  go);
  const paper = slot();
  show("asks-subject", h("div", { class: "copy" }, h("h1", {}, "What is your channel about?"), form), paper);
  follow(paper, { lean: 0.07 });
  go.disabled = !answers.subject;
  if (answers.subject) drawMain();
  if (!isTall()) input.focus({ preventScroll: true });
}

// 2. In which language?

function speak(language) {
  if (!sample) {
    sample = new Audio();
    let analyser = null, samples = null;
    try {
      const context = new AudioContext();
      analyser = context.createAnalyser();
      analyser.fftSize = 512;
      context.createMediaElementSource(sample).connect(analyser).connect(context.destination);
      samples = new Uint8Array(analyser.fftSize);
      sample.addEventListener("play", () => context.resume());
    } catch {
      analyser = null;
    }
    if (mint) {
      mint.loudness = () => {
        if (player?.isPlaying) return player.loudness;
        if (!analyser || sample.paused) return 0;
        analyser.getByteTimeDomainData(samples);
        return Math.min(1, samples.reduce((most, value) => Math.max(most, Math.abs(value - 128)), 0) / 80);
      };
    }
  }
  sample.src = `/landing/media/voices/${language.toLowerCase()}.mp3`;
  sample.play().catch(() => {});
}

function askLanguage() {
  setGround("language");
  showStep("language");
  if (!answers.language) {
    const wanted = navigator.languages.map((entry) => entry.slice(0, 2));
    answers.language = LANGUAGES.find(([, , short]) => short === wanted.find((entry) => LANGUAGES.some(([, , other]) => other === entry)))?.[0] || "English";
  }
  const go = h("button", { class: "go", type: "submit" });
  const choose = (language, isChosen = true) => {
    if (isChosen) ideas = null;
    answers.language = language;
    go.textContent = `Speak ${language}`;
    mint?.setWords([], code());
    if (isChosen) {
      speak(language);
      mint?.clear(1, "w");
      mint?.roll("w", { seconds: 0.55 });
    }
  };
  const paper = slot();
  show("asks-language", h("div", { class: "copy" },
    h("h1", {}, "Which language does it speak?"),
    h("form", { class: "ask", onsubmit: (event) => { event.preventDefault(); askTone(); } },
      h("fieldset", { class: "greetings" }, h("legend", { class: "hidden-text" }, "Language. You hear the voice when you choose one."),
        LANGUAGES.map(([name, hello, short]) => h("label", {},
          h("input", { type: "radio", name: "language", value: name, "aria-label": name, checked: name === answers.language, onchange: () => choose(name), onclick: (event) => { if (event.detail) speak(name); } }),
          h("span", { lang: short }, hello)))),
      h("div", { class: "actions" }, go, back(askSubject)))), paper);
  follow(paper, { lean: -0.05 });
  choose(answers.language, false);
  mint?.roll("w", { seconds: 0.7 });
  main.querySelector(":checked").focus({ preventScroll: true });
}

// 3. How does it sound?

function askTone() {
  setGround("tone");
  showStep("tone");
  // They are ready when the next question comes
  findIdeas();
  const paper = slot();
  show("asks-tone", h("div", { class: "copy" },
    h("h1", {}, "How should it sound?"),
    h("form", { class: "ask", onsubmit: (event) => { event.preventDefault(); askTopic(); } },
      h("fieldset", { class: "tones" }, h("legend", { class: "hidden-text" }, "Tone"),
        TONES.map(([name, example, persona]) => h("label", {},
          h("input", { type: "radio", name: "tone", value: name, checked: persona === answers.persona, onchange: () => { answers.persona = persona; if (mint) mint.notes[1].kick = 1; } }),
          h("b", {}, name), h("span", {}, example)))),
      h("div", { class: "actions" }, h("button", { class: "go", type: "submit" }, "Next"), back(askLanguage)))), paper);
  follow(paper, { lean: 0.06 });
  main.querySelector(":checked").focus({ preventScroll: true });
}

// 4. The first topic

/** Resolves with the finished job. */
function finished(id) {
  return new Promise((resolve) => {
    const look = () => {
      const job = state.jobs.find((entry) => entry.id === id);
      if (!job?.finished) return;
      controller.abort();
      resolve(job);
    };
    const controller = new AbortController();
    onJobs(look, controller.signal);
    onFinished(look, controller.signal);
  });
}

function findIdeas() {
  const { subject, language } = answers;
  ideas ||= api("/api/start/ideas", { method: "POST", body: { subject, language } })
    .then((job) => finished(job.id))
    .then((job) => (job.status === "done" ? job.result : null))
    // Then they type their own
    .catch(() => null);
  return ideas;
}

const nameOf = (subject) => short(subject.replace(/(^|\s)\S/g, (letter) => letter.toUpperCase()), 30);

async function askTopic() {
  setGround("topic");
  showStep("topic");
  const waitingTopic = getWaitingTopic();
  const problem = h("p", { class: "problem", role: "alert" });
  const list = h("div", { class: "ideas" });
  const papers = [0, 1, 2].map(() => slot());
  fill(list, papers.map((paper) => h("div", { class: "idea" }, paper)));
  const mine = show("choose", h("div", { class: "copy" }, h("h1", {}, "Thinking of a name and three topics")), list);
  // Without the mint, everything is there again once it comes
  scene.place = askTopic;
  mint?.clear(1, "w");
  papers.forEach((paper, index) => {
    if (!mint) return;
    if (index !== 1) mint.blank(index);
    mint.setInk(index, mint.mixInk(answers.subject, index - 1 + 6));
    mint.setWords([], "");
    mint.place(index, paper, { lean: (index - 1) * -0.06 });
    if (index === 1) { mint.setDesign(1, 0); mint.engrave(1, {}); }
  });

  const found = await findIdeas();
  if (mine !== turn) return;
  answers.name ||= found?.name || nameOf(answers.subject);
  const topics = [...new Set([waitingTopic, ...(found?.topics || [])].filter(Boolean))].slice(0, 3);

  const choose = (topic, index = 1) => {
    answers.topic = topic.replace(/\s+/g, " ").trim();
    answers.name = name.value.trim() || nameOf(answers.subject);
    if (answers.topic) press(index); else own.focus();
  };
  const engrave = () => topics.forEach((topic, index) => mint?.engrave(index, { topic, issuer: short(name.value.trim(), 26) }));
  const name = h("input", { class: "name", type: "text", value: answers.name, maxlength: 40, size: answers.name.length || 10, "aria-label": "Name of the channel", autocomplete: "off", spellcheck: "false",
    oninput: () => { answers.name = name.value.trim(); name.size = Math.max(6, name.value.length); engrave(); } });
  const own = h("input", { type: "text", maxlength: 150, placeholder: "Or type your own topic", "aria-label": "Your own topic", autocomplete: "off", enterkeyhint: "go" });

  fill(list, topics.map((topic, index) => h("button", { type: "button", class: "idea", onclick: () => choose(topic, index) },
    papers[index], h("span", { class: "idea-text" }, topic))));
  fill(main.querySelector(".copy"), h("h1", {}, "What will ", name, " print first?"), problem);
  main.querySelector(".scene").append(h("form", { class: "own", onsubmit: (event) => { event.preventDefault(); choose(own.value); } }, own, h("button", { class: "go", type: "submit" }, "Print it")), back(askTone));
  engrave();
  papers.forEach((paper, index) => {
    if (!mint) return;
    if (topics[index]) wait(index * 0.16).then(() => mint.setDesign(index, 1));
    else mint.place(index, null);
  });
  status.textContent = "Choose a topic";
}

// The press

function describe(job) {
  if (!job) return "";
  if (job.status === "queued" || /queue|waiting/i.test(job.message)) return job.message || "Waiting for the press";
  return "";
}

/** Prints the chosen topic, or goes on with a job that is running already. */
async function press(index = 1, running = null) {
  setGround("script");
  showStep("");
  const title = h("h1", {}, "Writing the script");
  const sentences = h("ol", { class: "sentences" });
  const note = h("p", { class: "waiting" });
  const paper = slot();
  const mine = show("pressing", h("div", { class: "copy" }, title, sentences, note), paper);
  status.textContent = "Writing the script";

  if (mint) {
    // The chosen note goes to its place, and becomes the one that is printed
    if (index !== 1) mint.swap(index);
    follow(paper);
    drawMain();
    mint.setWords([], code());
    for (const layer of "yzw") mint.clear(1, layer);
  }

  let job = running;
  const controller = new AbortController();
  const shown = { script: false, images: new Set(), voice: false };
  let printing = Promise.resolve();
  let release = () => {};
  const scriptIsThere = new Promise((resolve) => { release = resolve; });
  if (mint) printing = mint.roll("x", { until: scriptIsThere, seconds: 0.8 });
  const end = () => { controller.abort(); release(); };

  /** Prints what is new in the preview. Everything waits for what came before. */
  function print(preview) {
    if (!shown.script) {
      shown.script = true;
      release();
      const narrations = preview.scenes.map((scene) => scene.narration);
      printing = printing.then(async () => {
        if (mine !== turn) return;
        fill(sentences, narrations.map((line) => h("li", {}, line)));
        [...sentences.children].forEach((line, at) => { line.style.animationDelay = `${at * 0.12}s`; });
        mint?.setWords(narrations.slice(0, SCENES_ON_NOTE), code());
        await mint?.roll("y", { seconds: 1.1 });
        if (mine !== turn) return;
        title.textContent = status.textContent = "Finding the pictures";
        setGround("images");
      });
    }
    preview.scenes.forEach((scene, at) => {
      if (!scene.image || shown.images.has(at)) return;
      shown.images.add(at);
      printing = printing.then(async () => {
        const image = new Image();
        image.src = fileUrl(scene.image);
        await image.decode().catch(() => {});
        if (mine !== turn) return;
        sentences.children[at]?.classList.add("is-pictured");
        if (!mint && image.naturalWidth) { image.alt = ""; fill(paper, image); await wait(0.3); }
        if (!mint || at >= SCENES_ON_NOTE || !image.naturalWidth) return;
        mint.setPicture(at, image);
        await mint.roll("z", { scene: at, seconds: 0.62 });
      });
    });
    if (preview.is_ready && !shown.voice) {
      shown.voice = true;
      printing = printing.then(async () => {
        if (mine !== turn || !preview.voice) return;
        title.textContent = status.textContent = "Recording the voice";
        setGround("voice");
        mint?.setVoice(preview.loudness);
        const seconds = Math.round(preview.scenes[preview.scenes.length - 1].end);
        mint?.setWords(preview.scenes.slice(0, SCENES_ON_NOTE).map((scene) => scene.narration), String(seconds));
        drawMain("seconds");
        await mint?.roll("w", { seconds: 1 });
        await wait(isStill.matches ? 0 : 0.7);
      });
    }
  }

  let looking = false, again = false;
  async function look(id) {
    if (looking) { again = true; return; }
    looking = true;
    do {
      again = false;
      const next = await api("/api/start").catch(() => null);
      if (mine !== turn) return;
      // Until the script is there, it is the one of before
      if (next?.preview && next.preview.id !== id) { start = next; print(next.preview); }
    } while (again);
    looking = false;
  }

  const old = running ? "" : start.preview?.id;
  try {
    job ||= await api("/api/start/preview", { method: "POST", body: {
      subject: answers.subject, language: answers.language, persona: answers.persona, name: answers.name, topic: answers.topic, account_id: answers.accountId,
    } });
  } catch (error) {
    if (mine !== turn || error.isHandled) return;
    end();
    noPreview(error.message);
    return;
  }
  forgetWaitingTopic();
  onJobs(() => {
    if (mine !== turn) { end(); return; }
    const now = state.jobs.find((entry) => entry.id === job.id);
    if (!now) return;
    note.textContent = describe(now);
    if (now.stage && now.stage !== "script") look(old);
  }, controller.signal);

  const done = await finished(job.id);
  end();
  if (mine !== turn) return;
  if (done.status !== "done") {
    noPreview(done.error || "The press was stopped.");
    return;
  }
  start = await api("/api/start");
  if (!start.preview) { noPreview("This preview is gone."); return; }
  answers.accountId = start.account.id;
  print(start.preview);
  await printing;
  if (mine === turn) premiere(true);
}

/** They can still go on without having seen anything. */
function noPreview(message) {
  setGround("topic");
  const paper = slot();
  show("", h("div", { class: "copy" },
    h("h1", {}, "The press got stuck"),
    h("p", { class: "lead", role: "alert" }, message),
    h("div", { class: "actions" }, h("button", { class: "go", type: "button", onclick: askTopic }, "Choose a topic"),
      h("a", { class: "plain", href: "/app" }, "Go to the app"))), paper);
  follow(paper, { lean: 0.08 });
}

// The premiere

const canPrint = () => !state.hosted.price || state.hosted.usage?.plan?.is_active;

function credits(preview) {
  const names = [...new Set(preview.credits.map((credit) => /^Photo by (.+) on Pexels/.exec(credit)?.[1]).filter(Boolean))];
  return names.length > 0 && h("p", { class: "small" }, "Photos by ", names.join(", "), " on ", h("a", { href: "https://www.pexels.com", target: "_blank", rel: "noopener noreferrer" }, "Pexels"));
}

async function premiere(isNew) {
  const { preview, account } = start;
  Object.assign(answers, { topic: preview.topic, name: account.nickname, subject: account.subject, language: account.language, persona: account.persona, accountId: account.id });
  setGround("dark");
  showStep("");
  player?.stop();
  player = new Player(preview, fileUrl, { isStill: isStill.matches, onEnd: () => paper.classList.remove("is-large") });
  const paper = slot(player.element);
  if (isNew) paper.classList.add("is-large");

  const { price } = state.hosted;
  const problem = h("p", { class: "problem", role: "alert" });
  const left = start.previews_left;
  const buy = h("button", { class: "go", type: "button" }, canPrint() ? "Print the video" : price.text ? `Print it for ${price.text} a ${price.interval}` : "Subscribe and print it");
  buy.addEventListener("click", async () => {
    buy.disabled = true;
    problem.textContent = "";
    player.stop();
    try {
      if (canPrint()) await print();
      else {
        location.href = (await api("/api/billing/checkout", { method: "POST" })).url;
        await wait(8);
      }
    } catch (error) {
      problem.textContent = error.message;
    }
    buy.disabled = false;
  });

  const mine = show("premiere", h("div", { class: "copy" },
    h("h1", {}, preview.topic),
    h("p", { class: "lead" }, canPrint()
      ? "This is a preview. The press makes a video of it with 1080 × 1920 pixels, ready to download."
      : `This is a preview. Subscribe, and the press makes a video of it with 1080 × 1920 pixels. ${priceText(price)}, cancel anytime.`),
    problem,
    h("div", { class: "actions" }, buy,
      left > 0 && h("button", { type: "button", class: "plain", onclick: () => { player.stop(); mint?.rainDown(0); answers.topic = ""; if (mint) mint.setAlive(1, 0); askTopic(); } }, "Try another topic")),
    credits(preview)), paper);
  status.textContent = `The preview of ${preview.topic} is ready`;

  if (mint) {
    follow(paper, { isFlat: true });
    if (!isNew) {
      drawMain();
      mint.setDesign(1, 1);
      preview.scenes.slice(0, SCENES_ON_NOTE).forEach((scene, at) => {
        const image = player.images[at];
        image.decode().then(() => mint.setPicture(at, image)).catch(() => {});
      });
      mint.setVoice(preview.loudness.length > 0 ? preview.loudness : [0, 0]);
      mint.roll("z", { seconds: 0.3 });
    }
    mint.loudness = () => player.loudness;
    mint.setAlive(1, 1);
    if (isNew) await wait(isStill.matches ? 0 : 1.5);
    if (mine !== turn) return;
    mint.rainDown(1);
  }
  player.element.classList.add("is-on");
  if (isNew) player.play();
}

// The video

async function print(running = null) {
  const job = running || await api("/api/jobs/short", { method: "POST", body: { account_id: start.account.id, topic: start.preview.topic } });
  setGround("images");
  showStep("");
  mint?.rainDown(0);
  const percent = h("span", { class: "count" }, "0%");
  const note = h("p", { class: "lead waiting" });
  const problem = h("p", { class: "problem", role: "alert" });
  const title = h("h1", {}, "Printing ", percent);
  const actions = h("div", { class: "actions" }, h("a", { class: "plain", href: "/app" }, "Leave, it goes on without you"));
  const paper = slot();
  const mine = show("premiere", h("div", { class: "copy" }, title, note, problem, actions), paper);
  if (mint) {
    follow(paper);
    drawMain();
    mint.setDesign(1, 1);
    mint.setAlive(1, 0);
  }

  const isAlive = () => mine === turn && !state.jobs.find((entry) => entry.id === job.id)?.finished;
  const turnOver = async () => {
    // The roller goes on for as long as the press works
    for (let at = 1; mint && !isStill.matches && isAlive(); at++) await mint.roll("z", { scene: at % Math.min(SCENES_ON_NOTE, start.preview?.scenes.length || 1), seconds: 1.5 });
  };
  turnOver();

  const controller = new AbortController();
  onJobs(() => {
    const now = state.jobs.find((entry) => entry.id === job.id);
    if (mine !== turn || !now) return;
    percent.textContent = `${Math.round((now.stage === "render" ? now.fraction : 0) * 100)}%`;
    note.textContent = describe(now) || "Title, description and captions are made, and the video is put together.";
  }, controller.signal);
  const done = await finished(job.id);
  controller.abort();
  if (mine !== turn) return;
  if (done.status !== "done") {
    title.textContent = "Not printed";
    note.textContent = "";
    problem.textContent = done.error || "It was cancelled.";
    fill(actions, h("button", { class: "go", type: "button", onclick: () => print().catch((error) => { problem.textContent = error.message; }) }, "Try again"), h("a", { class: "plain", href: "/app" }, "Go to the app"));
    return;
  }

  const { draft_id: draft, title: name } = done.result;
  const video = h("video", { src: `/media/${draft}/video`, controls: true, playsinline: true, "aria-label": name });
  const screen = h("div", { class: "player" }, video);
  paper.append(screen);
  setGround("dark");
  fill(title, name || "Your first Short");
  note.textContent = "This one is yours. Download it, or change the title and description first.";
  fill(actions, h("a", { class: "go", href: `/media/${draft}/video?download=1`, download: "" }, "Download the video"), h("a", { class: "plain", href: `/app#/drafts/${draft}` }, "Open it in the app"));
  status.textContent = "Your Short is finished";
  document.getElementById("skip").textContent = "Close";
  if (mint) {
    mint.place(1, paper, { isFlat: true });
    mint.setAlive(1, 1);
    mint.rainDown(1);
    await wait(isStill.matches ? 0 : 1.4);
  }
  screen.classList.add("is-on");
}

// Start

async function open() {
  const canvas = document.getElementById("mint");
  const { Mint } = await import("./mint.js");
  await Promise.all([document.fonts.load('condensed 700 40px "Instrument"'), document.fonts.load('40px "Captions"')]);
  const machine = new Mint(canvas, { isSmall: Math.min(innerWidth, innerHeight) < 700, isStill: isStill.matches });
  await machine.load();
  isStill.addEventListener("change", () => { machine.isStill = isStill.matches; });

  const stage = document.querySelector(".stage");
  let width = 0, height = 0;
  const resize = () => {
    if (stage.clientWidth === width && stage.clientHeight === height) return;
    ({ clientWidth: width, clientHeight: height } = stage);
    machine.resize(width, height);
  };
  resize();
  addEventListener("resize", resize);
  addEventListener("pointermove", (event) => {
    if (event.pointerType === "mouse") machine.pointer.set(event.clientX / innerWidth * 2 - 1, event.clientY / innerHeight * 2 - 1);
  }, { passive: true });

  let before = performance.now(), slow = 0, frames = -40;
  const draw = (now) => {
    if (canvas.isConnected) requestAnimationFrame(draw);
    const wall = now - before;
    before = now;
    machine.frame(Math.min(0.05, wall / 1000));
    // Fewer pixels if this computer cannot keep up
    if (wall < 200) { slow += frames < 0 ? 0 : wall; frames++; }
    if (frames === 50) {
      if (slow / frames > 24 && machine.ratio > 0.8) {
        machine.ratio = Math.max(0.75, machine.ratio * 0.8);
        machine.resize(width, height);
      }
      slow = frames = 0;
    }
  };
  canvas.addEventListener("webglcontextlost", () => { root.classList.remove("is-minting"); root.classList.add("is-flat"); });
  for (const index of [0, 1, 2]) machine.blank(index);
  requestAnimationFrame(draw);
  root.classList.add("is-minting");
  return machine;
}

function leave() {
  try {
    sessionStorage.setItem(SKIP_KEY, "1");
  } catch {
    // Then the app asks again
  }
  location.href = "/app";
}

async function begin() {
  document.getElementById("skip").addEventListener("click", leave);
  window.addEventListener("mpv2-login", () => { location.href = "/app#/login"; });
  const session = await loadSession();
  if (!session.is_logged_in) { location.replace("/app#/signup"); return; }
  // Without the services of the operator, the first thing they need are keys
  if (!state.hosted?.is_included) { location.replace("/app"); return; }
  start = await api("/api/start");
  const opening = open().then((machine) => {
    mint = machine;
    mint.setGround(GROUNDS[scene.ground], true);
    scene.place?.();
  }).catch((error) => {
    // No WebGL. The questions work without the paper.
    console.warn("The mint does not run here:", error);
    root.classList.add("is-flat");
  });
  connect();
  await new Promise((resolve) => {
    const controller = new AbortController();
    onJobs(() => { controller.abort(); resolve(); }, controller.signal);
    setTimeout(resolve, 3000);
  });

  const isPaid = location.hash === "#print";
  history.replaceState(null, "", location.pathname);
  const active = (kind) => state.jobs.find((job) => job.kind === kind && !job.finished);
  if (start.preview?.is_ready) {
    await opening;
    if (active("create_short")) { await print(active("create_short")); return; }
    await premiere(false);
    if (isPaid && canPrint()) await print().catch((error) => { main.querySelector(".problem").textContent = error.message; });
  } else if (active("preview")) {
    await opening;
    answers.topic = active("preview").label;
    answers.name = active("preview").account_name;
    press(1, active("preview"));
  } else askSubject();
}

begin().catch((error) => {
  fill(main, h("div", { class: "scene" }, h("div", { class: "copy" }, h("h1", {}, "This page could not be loaded"), h("p", { class: "lead" }, error.message),
    h("a", { class: "go", href: "/start" }, "Try again"))));
});
