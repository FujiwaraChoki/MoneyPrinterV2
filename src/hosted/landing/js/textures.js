// Everything on the paper that is written, drawn once into canvases.

import * as THREE from "./vendor.js";
import { SHORTS } from "./shorts.js";

export const FONT = "Instrument";
export const CAPTION_FONT = "Captions";
const SCENES = 5;

export function canvas(width, height) {
  const element = document.createElement("canvas");
  element.width = width;
  element.height = height;
  return element.getContext("2d");
}

export function finish(context, { isColor = false, anisotropy = 8 } = {}) {
  const texture = new THREE.CanvasTexture(context.canvas);
  texture.colorSpace = THREE.NoColorSpace;
  texture.anisotropy = anisotropy;
  texture.generateMipmaps = true;
  texture.minFilter = THREE.LinearMipmapLinearFilter;
  texture.premultiplyAlpha = isColor;
  return texture;
}

/** Breaks a text into the lines that fill a box best, and returns them with their size. */
function fit(context, text, width, height, { weight = 700, leading = 0.92, largest = 400 } = {}) {
  const words = text.split(/\s+/).filter(Boolean);
  const measure = (part, size) => {
    context.font = `condensed ${weight} ${size}px ${FONT}`;
    return context.measureText(part).width;
  };
  let best = { size: 0, lines: [] };
  for (let count = 1; count <= Math.min(words.length, 9); count++) {
    let low = 0, high = measure(text, 100) / 100;
    const wrap = (limit) => {
      const lines = [];
      for (const word of words) {
        const last = lines[lines.length - 1];
        if (last !== undefined && measure(`${last} ${word}`, 100) / 100 <= limit) lines[lines.length - 1] = `${last} ${word}`;
        else lines.push(word);
      }
      return lines;
    };
    for (let i = 0; i < 14; i++) {
      const middle = (low + high) / 2;
      if (wrap(middle).length <= count) high = middle; else low = middle;
    }
    const lines = wrap(high);
    const widest = Math.max(...lines.map((line) => measure(line, 100) / 100));
    const size = Math.min(width / widest, height / (lines.length * leading), largest);
    if (size > best.size) best = { size, lines };
  }
  return best;
}

export function write(context, text, x, y, width, height, options = {}) {
  const { size, lines } = fit(context, text, width, height, options);
  const leading = (options.leading || 0.92) * size;
  context.font = `condensed ${options.weight || 700} ${size}px ${FONT}`;
  context.textAlign = "left";
  context.textBaseline = "alphabetic";
  const top = options.isBottom ? y + height - lines.length * leading : y;
  lines.forEach((line, index) => context.fillText(line, x, top + leading * index + size * 0.76));
}

export const serial = (text) => {
  let value = 2166136261;
  for (const letter of text) value = Math.imul(value ^ letter.codePointAt(0), 16777619) >>> 0;
  return value;
};

/** Titles: what the visitor typed (red), the title of the Short (green), small print (blue). */
export class Titles {
  constructor(size, anisotropy) {
    this.width = size;
    this.height = Math.round(size * 16 / 9);
    this.context = canvas(this.width * 3, this.height);
    this.texture = finish(this.context, { anisotropy });
  }

  draw(topic) {
    const { context, width, height } = this;
    context.globalCompositeOperation = "source-over";
    context.fillStyle = "#000";
    context.fillRect(0, 0, width * 3, height);
    context.globalCompositeOperation = "lighter";
    const number = serial(topic);
    SHORTS.forEach((short, lane) => {
      context.save();
      context.translate(width * lane, 0);
      const box = [width * 0.075, height * 0.725, width * 0.72, height * 0.232];
      context.fillStyle = "#f00";
      write(context, topic, ...box, { isBottom: true });
      context.fillStyle = "#0f0";
      write(context, short.title, ...box, { isBottom: true });
      context.fillStyle = "#00f";
      context.font = `600 ${width * 0.034}px ${FONT}`;
      context.textAlign = "right";
      context.textBaseline = "alphabetic";
      context.fillText("MoneyPrinter", width * 0.80, height * 0.052);
      context.fillText("seconds", width * 0.80, height * 0.074);
      context.translate(width * 0.958, height * 0.955);
      context.rotate(-Math.PI / 2);
      context.textAlign = "left";
      context.font = `600 ${width * 0.036}px ${FONT}`;
      context.fillText(`${"SHB"[lane]} ${String(number + lane).padStart(10, "0").replace(/(\d{3})(?=\d)/g, "$1 ")}`, 0, 0);
      context.restore();
    });
    this.texture.needsUpdate = true;
    return number;
  }
}

/** The script: one sentence per scene (red), the length of the Short (green), its edge (blue). */
export function drawScripts(size, anisotropy) {
  const height = Math.round(size * 16 / 9);
  const context = canvas(size * SCENES, height * 3);
  context.fillStyle = "#000";
  context.fillRect(0, 0, context.canvas.width, context.canvas.height);
  context.globalCompositeOperation = "lighter";
  SHORTS.forEach((short, lane) => short.script.forEach((sentence, scene) => {
    context.save();
    context.translate(size * scene, height * lane);
    context.fillStyle = "#f00";
    write(context, sentence, size * 0.08, height * 0.235, size * 0.72, height * 0.455, { leading: 0.98 });
    context.font = `condensed 700 ${size * 0.29}px ${FONT}`;
    context.textAlign = "left";
    context.textBaseline = "alphabetic";
    context.strokeStyle = "#00f";
    context.lineWidth = size * 0.035;
    context.lineJoin = "round";
    context.strokeText(String(short.seconds), size * 0.068, height * 0.133);
    context.fillStyle = "#0f0";
    context.fillText(String(short.seconds), size * 0.068, height * 0.133);
    context.restore();
  }));
  return finish(context, { anisotropy });
}

export function drawCaptions(size, anisotropy) {
  const height = Math.round(size * 0.4 / 0.88);
  const context = canvas(size * SCENES, height * 3);
  SHORTS.forEach((short, lane) => short.captions.forEach((lines, scene) => {
    context.save();
    context.translate(size * (scene + 0.5), height * lane);
    context.textAlign = "center";
    context.textBaseline = "middle";
    context.lineJoin = "round";
    context.font = `100px ${CAPTION_FONT}`;
    const widest = Math.max(...lines.map((line) => context.measureText(line).width));
    const letters = Math.min(size * 0.90 / widest * 100, height * 0.36);
    context.font = `${letters}px ${CAPTION_FONT}`;
    lines.forEach((line, index) => {
      const y = height * 0.5 + (index - 0.5) * letters * 1.08;
      context.lineWidth = letters * 0.22;
      context.strokeStyle = "#000";
      context.strokeText(line, 0, y);
      context.fillStyle = index ? "#ffe81f" : "#fff";
      context.fillText(line, 0, y);
    });
    context.restore();
  }));
  return finish(context, { isColor: true, anisotropy });
}

export function drawVoices() {
  const length = SHORTS[0].voice.length;
  const data = new Uint8Array(length * 3 * 4);
  SHORTS.forEach((short, lane) => [...short.voice].forEach((letter, index) => {
    data[(lane * length + index) * 4] = (letter.charCodeAt(0) - 48) * 4;
  }));
  const texture = new THREE.DataTexture(data, length, 3);
  texture.wrapS = THREE.RepeatWrapping;
  texture.magFilter = THREE.LinearFilter;
  texture.minFilter = THREE.LinearFilter;
  texture.needsUpdate = true;
  return texture;
}

export const load = (url) => new Promise((resolve, reject) => {
  const image = new Image();
  image.onload = () => resolve(image);
  image.onerror = () => reject(new Error(`Could not load ${url}`));
  image.src = url;
});

/** The pictures of all scenes in one texture, a row for each Short. */
export async function loadPictures(base, scale, anisotropy) {
  const images = await Promise.all(SHORTS.map((short) => load(`${base}${short.name}.webp`)));
  const context = canvas(images[0].width * scale, images[0].height * 3 * scale);
  images.forEach((image, lane) => context.drawImage(image, 0, image.height * lane * scale, image.width * scale, image.height * scale));
  return finish(context, { anisotropy });
}
