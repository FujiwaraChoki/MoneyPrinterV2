// Plays a Short that is not a video yet: its photos, its voice and the time of every word.

import { h } from "../../js/dom.js";

const FADE = 0.35;
const DENSE = /[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff]/;
const PAUSE = 0.45;

/** Groups the words like src/video/captions.py does: a few at a time, new ones after a pause. */
export function findPhrases(words, most = 4) {
  const phrases = [];
  for (const [start, end, text] of words) {
    const last = phrases[phrases.length - 1];
    const before = last?.words[last.words.length - 1];
    const isDense = DENSE.test(text);
    const isFull = last && (last.words.length >= (isDense ? 8 : most)
      || (!isDense && last.words.reduce((sum, word) => sum + word.text.length, text.length) > 24));
    if (!last || isFull || start - before.end > PAUSE || /[.!?…。！？؟।]$/.test(before.text)) {
      phrases.push({ start, isDense, words: [{ start, end, text }] });
    } else last.words.push({ start, end, text });
  }
  phrases.forEach((phrase, index) => {
    const spoken = phrase.words[phrase.words.length - 1].end;
    phrase.end = Math.min(spoken + 0.35, phrases[index + 1]?.start ?? Infinity);
  });
  return phrases;
}

export class Player {
  /** url turns the name of a file into its address. */
  constructor(preview, url, { isStill = false, onEnd = () => {} } = {}) {
    this.isStill = isStill;
    this.onEnd = onEnd;
    this.scenes = preview.scenes;
    this.phrases = findPhrases(preview.words);
    this.length = Math.max(...preview.scenes.map((scene) => scene.end), 1);
    this.images = preview.scenes.map((scene) => h("img", { src: url(scene.image), alt: "" }));
    this.caption = h("p", { "aria-hidden": "true" });
    this.again = h("button", { type: "button", class: "again", "aria-label": "Play the Short", onclick: () => this.play() });
    this.element = h("div", { class: "player" }, this.images, this.caption, this.again);
    this.sound = preview.voice ? new Audio(url(preview.voice)) : null;
    this.isPlaying = false;
    this.clock = 0;
    this.shown = null;
    this.draw(0);
  }

  /** The browser only allows sound after a click on this page. Without one, there is a button. */
  async play() {
    this.clock = 0;
    if (this.sound) {
      this.sound.currentTime = 0;
      try {
        await this.sound.play();
      } catch {
        this.again.hidden = false;
        return;
      }
      this.listen();
    }
    this.again.hidden = true;
    this.isPlaying = true;
    this.before = performance.now();
    const step = (now) => {
      if (!this.isPlaying) return;
      this.clock = this.sound ? this.sound.currentTime : this.clock + Math.min(0.1, (now - this.before) / 1000);
      this.before = now;
      if (this.sound?.ended || this.clock >= this.length) {
        this.stop();
        this.onEnd();
        return;
      }
      this.draw(this.clock);
      requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }

  stop() {
    this.isPlaying = false;
    this.sound?.pause();
    this.again.hidden = false;
    this.caption.replaceChildren();
    this.shown = null;
  }

  /** How loud it is right now, for the band on the notes behind. */
  listen() {
    if (this.analyser) return;
    try {
      const context = new AudioContext();
      this.analyser = context.createAnalyser();
      this.analyser.fftSize = 512;
      context.createMediaElementSource(this.sound).connect(this.analyser).connect(context.destination);
      this.samples = new Uint8Array(this.analyser.fftSize);
    } catch {
      this.analyser = null;
    }
  }

  get loudness() {
    if (!this.isPlaying || !this.analyser) return 0;
    this.analyser.getByteTimeDomainData(this.samples);
    return Math.min(1, this.samples.reduce((most, value) => Math.max(most, Math.abs(value - 128)), 0) / 90);
  }

  draw(time) {
    this.scenes.forEach((scene, index) => {
      const image = this.images[index];
      const isLast = index === this.scenes.length - 1;
      const isSeen = time >= scene.start - 0.01 && (isLast || time < scene.end + FADE);
      image.style.opacity = isSeen ? (index === 0 ? 1 : Math.min(1, (time - scene.start) / FADE)) : 0;
      if (!isSeen || this.isStill) return;
      // Like the camera of the finished video: slowly in, then slowly out
      const way = Math.min(1, Math.max(0, (time - scene.start) / Math.max(0.1, scene.end - scene.start + FADE)));
      const zoom = index % 2 ? 1.16 - 0.12 * way : 1.04 + 0.12 * way;
      const side = (index % 3 - 1) * 1.6 * (way - 0.5);
      image.style.transform = `scale(${zoom}) translateX(${side}%)`;
    });

    const phrase = this.isPlaying ? this.phrases.find((entry) => time >= entry.start - 0.05 && time < entry.end) : null;
    if (phrase !== this.shown) {
      this.shown = phrase;
      this.caption.classList.toggle("is-dense", Boolean(phrase?.isDense));
      this.caption.replaceChildren(...(phrase?.words || []).map((word) => h("span", {}, word.text.replace(/[.,;:。、]+$/, ""))));
    }
    phrase?.words.forEach((word, index) => {
      const next = phrase.words[index + 1];
      this.caption.children[index].classList.toggle("is-said", time >= word.start - 0.03 && time < (next ? next.start - 0.03 : phrase.end));
    });
  }
}
