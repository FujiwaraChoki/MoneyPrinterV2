// Connects the page with the press: scrolling moves the camera, typing changes the plates.

import { SHORTS } from "./shorts.js";

const DEFAULT_TOPIC = "Why honey never spoils";
const TOPIC_KEY = "mpv2-topic";
const HONEY = SHORTS.findIndex((short) => short.name === "honey");

const root = document.documentElement;
const all = (selector) => [...document.querySelectorAll(selector)];
const clamp = (value, low = 0, high = 1) => Math.min(high, Math.max(low, value));

const sections = all("[data-ground]");
const steps = all(".step");
const gallery = document.querySelector(".gallery");
const shorts = document.querySelector(".shorts");
const facts = document.querySelector(".facts");
const last = document.querySelector(".last");
const inputs = all(".topic input");
const isStill = matchMedia("(prefers-reduced-motion: reduce)");

let press = null;
let loudness = null;

// The topic

function readTopic() {
  return (document.activeElement?.closest?.(".topic") ? document.activeElement.form.elements.topic : inputs[0]).value.trim();
}

let typing = 0;
for (const input of inputs) {
  input.addEventListener("input", () => {
    for (const other of inputs) if (other !== input) other.value = input.value;
    clearTimeout(typing);
    typing = setTimeout(() => press?.print(input.value.trim() || DEFAULT_TOPIC), 90);
  });
}
for (const form of all(".topic")) {
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const topic = form.elements.topic.value.trim() || readTopic();
    try {
      // The link in the email opens another tab, so this must be there for all of them
      if (topic) localStorage.setItem(TOPIC_KEY, topic);
    } catch {
      // Storage can be blocked. Then they type it again.
    }
    const leave = () => { location.href = "app#/signup"; };
    if (!press || isStill.matches) return leave();
    press.boost = 11;
    setTimeout(leave, 750);
  });
}

// What the operator of this server allows

fetch("api/session").then((response) => response.json()).then(({ hosted }) => {
  if (!hosted) return;
  for (const element of all("[data-limit]")) element.textContent = hosted[element.dataset.limit] ?? element.textContent;
  for (const element of all("[data-source]")) element.href = hosted.source_url || element.href;
  const contact = document.querySelector("[data-contact]");
  if (hosted.contact) { contact.href = `mailto:${hosted.contact}`; contact.hidden = false; }
}).catch(() => {});

// The videos

for (const screen of all(".screen")) {
  const video = screen.querySelector("video");
  screen.querySelector("button").addEventListener("click", () => {
    stopListening();
    for (const other of all(".screen video")) if (other !== video) other.pause();
    video.controls = true;
    screen.classList.add("is-playing");
    video.play().catch(() => {});
    video.focus();
  });
  video.addEventListener("ended", () => { screen.classList.remove("is-playing"); video.controls = false; video.load(); });
}

// The voice

const listen = document.querySelector(".listen");
const spoken = document.querySelector(".spoken");
let sound = null;
const words = SHORTS[HONEY].script.map((sentence) => sentence.split(" "));

function stopListening() {
  if (!sound || sound.paused) return;
  sound.pause();
}

function showSpoken() {
  if (!sound || sound.paused) return;
  const { times } = SHORTS[HONEY];
  let first = 0, sentence = 0;
  while (sentence < words.length - 1 && sound.currentTime >= times[first + words[sentence].length] - 0.15) first += words[sentence++].length;
  if (spoken.dataset.sentence !== String(sentence)) {
    spoken.dataset.sentence = sentence;
    spoken.replaceChildren(...words[sentence].flatMap((word) => {
      const element = document.createElement("span");
      element.textContent = word;
      return [element, " "];
    }));
  }
  [...spoken.children].forEach((element, index) => element.classList.toggle("is-said", sound.currentTime >= times[first + index]));
}

listen.addEventListener("click", () => {
  if (sound && !sound.paused) return stopListening();
  if (!sound) {
    sound = new Audio("landing/media/honey.mp4");
    const show = () => {
      const isPlaying = !sound.paused && !sound.ended;
      listen.setAttribute("aria-pressed", isPlaying);
      listen.querySelector(".listen-label").textContent = isPlaying ? "Pause" : "Listen to it";
    };
    for (const name of ["play", "pause", "ended"]) sound.addEventListener(name, show);
    try {
      const context = new AudioContext();
      const analyser = context.createAnalyser();
      analyser.fftSize = 512;
      const source = context.createMediaElementSource(sound);
      source.connect(analyser).connect(context.destination);
      const samples = new Uint8Array(analyser.fftSize);
      loudness = () => {
        analyser.getByteTimeDomainData(samples);
        return clamp(samples.reduce((sum, value) => Math.max(sum, Math.abs(value - 128)), 0) / 90);
      };
      sound.addEventListener("play", () => context.resume());
    } catch {
      // It still plays without the band moving
    }
  }
  for (const video of all(".screen video")) video.pause();
  sound.play().catch(() => {});
});

// Scrolling

const parse = (color) => [1, 3, 5].map((at) => (parseInt(color.slice(at, at + 2), 16) / 255) ** 2.2);
const grounds = sections.map((section) => parse(section.dataset.ground));

/** Between which two sections the middle of the window is, as one number. */
function progress(elements) {
  const middle = innerHeight / 2;
  const centers = elements.map((element) => {
    const { top, height } = element.getBoundingClientRect();
    return top + height / 2;
  });
  if (centers[0] >= middle) return 0;
  for (let i = 1; i < centers.length; i++) {
    if (centers[i] > middle) return i - 1 + (middle - centers[i - 1]) / (centers[i] - centers[i - 1]);
  }
  return centers.length - 1;
}

function paint() {
  // The colour turns around the border between two sections
  let color = grounds[0];
  for (let i = 1; i < sections.length; i++) {
    const { top } = sections[i].getBoundingClientRect();
    // The gallery waits until the text above it is gone, and white paper hides the last change
    const [from, to] = sections[i] === gallery ? [0.42, 0.05] : sections[i] === last ? [1.2, 1] : [0.80, 0.25];
    const amount = clamp((from - top / innerHeight) / (from - to));
    if (amount > 0) color = grounds[i - 1].map((value, part) => value + (grounds[i][part] - value) * amount);
  }
  press?.uniforms.uGround.value.setRGB(...color);
  root.style.setProperty("--ground", `rgb(${color.map((value) => Math.round(value ** (1 / 2.2) * 255)).join(" ")})`);
}

function measure() {
  const row = shorts.getBoundingClientRect();
  // From when the gallery appears until its videos are in the middle
  const begin = gallery.getBoundingClientRect().top - innerHeight * 1.05;
  const end = row.top - Math.max(innerHeight * 0.14, (innerHeight - row.height) / 2);
  const isFinal = last.getBoundingClientRect().top < innerHeight;
  const flight = clamp(-begin / (end - begin));
  const edge = facts.getBoundingClientRect();
  return {
    station: progress([...steps, gallery]),
    flight: isFinal ? 2 : flight,
    rectangles: all(".screen").map((screen) => screen.getBoundingClientRect()),
    // On a phone there is no room beside the videos
    rain: isFinal ? 1 : innerWidth < 900 ? 0 : clamp((flight - 0.25) * 1.4) * 0.45,
    isHidden: edge.top <= 0 && edge.bottom >= innerHeight,
  };
}

// The press starts after the page is readable

async function start() {
  const { Press } = await import("./press.js");
  await Promise.all([document.fonts.load('condensed 700 40px "Instrument"'), document.fonts.load('40px "Captions"')]);
  const isSmall = Math.min(innerWidth, innerHeight) < 700;
  const machine = new Press(document.getElementById("press"), { isSmall, isStill: isStill.matches });
  await machine.load("landing/media/", inputs[0].value.trim() || DEFAULT_TOPIC);
  press = machine;

  let width = 0, height = 0;
  const stage = document.querySelector(".stage");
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
  isStill.addEventListener("change", () => { machine.isStill = isStill.matches; });

  // The first frames are always slow, they say nothing about this computer
  let before = performance.now(), slow = 0, frames = -40;
  const draw = (now) => {
    requestAnimationFrame(draw);
    const delta = Math.min(0.05, (now - before) / 1000);
    const wall = now - before;
    before = now;
    paint();
    showSpoken();
    const state = measure();
    shorts.classList.toggle("has-landed", state.flight >= 0.995);
    gallery.classList.toggle("is-near", state.flight >= 0.8);
    if (state.isHidden) return;
    machine.frame(delta, { ...state, isPlaying: sound && !sound.paused && loudness ? loudness() : 0 });
    root.classList.add("is-printing");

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
  machine.renderer.domElement.addEventListener("webglcontextlost", () => root.classList.remove("is-printing"));
  requestAnimationFrame(draw);
}

paint();
addEventListener("scroll", () => { if (!press) paint(); }, { passive: true });
start().catch((error) => {
  // No WebGL. Everything that matters is on the page anyway.
  console.warn("The press does not run here:", error);
  root.classList.add("is-flat");
});
