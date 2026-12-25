// One sheet of paper that becomes a note while somebody answers the questions in start.js.
// Where a note is comes from the page: every note follows an element, see place().

import { INK } from "./ink.js";
import { createPaper, createPlate, createStudio, gear } from "./press.js";
import { FONT, canvas, finish, serial, write } from "./textures.js";
import * as THREE from "./vendor.js";

const NOTE_HEIGHT = 16 / 9;
const NOTES = 3;
const SCENES = 5;
const DISTANCE = 9;
const LENS = 28;
const ROLLER = 0.17;
const RAIN = 60;

// Two bright inks and a dark one, see ink.js
const INKS = [
  ["#0073f2", "#00b89e", "#081a54"],
  ["#fa8f00", "#ed2e1f", "#451205"],
  ["#8c33f2", "#fa3885", "#210a4a"],
  ["#00a46a", "#7ac70c", "#06301f"],
  ["#e8207c", "#ff7a1a", "#470a2c"],
  ["#1f4bff", "#c02bf0", "#0c1050"],
];

const clamp = (value, low = 0, high = 1) => Math.min(high, Math.max(low, value));
const mix = (from, to, amount) => from + (to - from) * amount;
const linear = (color) => [1, 3, 5].map((at) => (parseInt(color.slice(at, at + 2), 16) / 255) ** 2.2);

const OWN_INK = INK.replace(/vec3 ink([ABC])\(float lane\).*\n/g, "uniform vec3 uInk$1;\nvec3 ink$1(float lane) { return uInk$1; }\n");

// How far down the roller has printed each layer
const PRINTED = /* glsl */ `
  float down = 0.02 + 0.96 * vPlace.y;
  #define PASSED(edge) (1.0 - smoothstep((edge) - 0.02, (edge) + 0.02, down))
  float fresh = PASSED(uLayers.z);
  note = drawNote(vPlace.xy, lane, fresh > 0.5 ? uRows.x : uRows.y, PASSED(uLayers.x),
    vec4(PASSED(uLayers.y), max(fresh, uRows.z), PASSED(uLayers.w), 0.0), uAlive);`;

function createNote(shared, lane) {
  const own = {
    uCurl: { value: 0 }, uLane: { value: lane }, uRow: { value: 0 },
    // Design, words, picture, voice
    uLayers: { value: new THREE.Vector4() },
    // The scene below and above the roller, and whether there was one before
    uRows: { value: new THREE.Vector3() },
    uAlive: { value: 0 }, uMorph: { value: 1 }, uSeed: { value: new THREE.Vector4(3, 2, 2, 1) },
    uInkA: { value: new THREE.Vector3() }, uInkB: { value: new THREE.Vector3() }, uInkC: { value: new THREE.Vector3() },
  };
  const material = createPaper(shared, "card", own, `uniform vec4 uLayers;\nuniform vec3 uRows;\nuniform float uAlive;\n${OWN_INK}`);
  const compile = material.onBeforeCompile;
  material.onBeforeCompile = (shader) => {
    compile(shader);
    shader.fragmentShader = shader.fragmentShader.replace(/note = drawNote\(vPlace\.xy.*;/, PRINTED);
  };
  const mesh = new THREE.Mesh(new THREE.PlaneGeometry(1, NOTE_HEIGHT, 12, 28), material);
  mesh.castShadow = true;
  mesh.frustumCulled = false;
  return { mesh, own, element: null, isThere: false, isFlat: false, lean: 0, kick: 0, design: 0, alive: 0, seed: null };
}

export class Mint {
  constructor(element, { isSmall, isStill }) {
    this.isSmall = isSmall;
    this.isStill = isStill;
    const renderer = new THREE.WebGLRenderer({ canvas: element, antialias: true, alpha: true, powerPreference: "high-performance" });
    this.renderer = renderer;
    renderer.toneMapping = THREE.NeutralToneMapping;
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFShadowMap;
    renderer.setClearColor(0, 0);
    this.ratio = Math.min(window.devicePixelRatio || 1, isSmall ? 1.75 : 2);
    this.scene = new THREE.Scene();
    this.scene.environment = createStudio(renderer);
    this.scene.environmentIntensity = 0.62;
    element.addEventListener("webglcontextrestored", () => { this.scene.environment = createStudio(renderer); });
    this.camera = new THREE.PerspectiveCamera(LENS, 1, 0.1, 60);
    this.camera.position.set(0, 0, DISTANCE);
    this.pointer = new THREE.Vector2();
    this.look = new THREE.Vector2();
    this.time = 0;
    this.main = 1;
    this.passes = [];
    this.pass = null;
    this.rainGoal = 0;
    this.loudness = () => 0;
    this.lines = Array(SCENES).fill("");
    this.corner = "";
  }

  async load() {
    const { capabilities } = this.renderer;
    const anisotropy = Math.min(capabilities.getMaxAnisotropy(), this.isSmall ? 4 : 12);
    const width = this.isSmall ? 560 : 860;
    this.noteWidth = width;
    this.artWidth = this.isSmall || capabilities.maxTextureSize < 4096 ? 380 : 600;
    this.plates = canvas(width * NOTES, Math.round(width * NOTE_HEIGHT));
    this.script = canvas(512 * SCENES, 910 * NOTES);
    this.art = canvas(this.artWidth * SCENES, Math.round(this.artWidth * NOTE_HEIGHT) * NOTES);
    for (const context of [this.plates, this.script, this.art]) {
      context.fillStyle = "#000";
      context.fillRect(0, 0, context.canvas.width, context.canvas.height);
    }
    this.shared = {
      uText: { value: finish(this.plates, { anisotropy }) },
      uLines: { value: finish(this.script, { anisotropy }) },
      uArt: { value: finish(this.art, { anisotropy }) },
      uCaptions: { value: finish(canvas(2, 2), { isColor: true }) },
      uVoice: { value: null },
      uGround: { value: new THREE.Color() }, uTime: { value: 0 }, uMorph: { value: 1 }, uPlaying: { value: 0 },
      uSeed: { value: new THREE.Vector4(3, 2, 2, 1) }, uFeed: { value: 0 }, uContacts: { value: Array(6).fill(0) },
    };
    // Something to look at before there is a voice
    this.setVoice(Array.from({ length: 240 }, (_, at) => 30 + 45 * Math.abs(Math.sin(at * 0.41) * Math.sin(at * 0.13 + 1))));

    this.notes = Array.from({ length: NOTES }, (_, lane) => createNote(this.shared, lane));
    for (const { mesh } of this.notes) this.scene.add(mesh);
    this.buildRoller();
    this.buildRain();

    const wall = new THREE.Mesh(new THREE.PlaneGeometry(40, 30), new THREE.ShadowMaterial({ opacity: 0.2 }));
    wall.position.z = -1.6;
    wall.receiveShadow = true;
    this.wall = wall;
    const key = new THREE.DirectionalLight(0xffffff, 2.5);
    key.position.set(-4, 5.5, 9);
    key.castShadow = true;
    key.shadow.mapSize.setScalar(this.isSmall ? 1024 : 2048);
    Object.assign(key.shadow.camera, { left: -6, right: 6, top: 4, bottom: -4, near: 1, far: 24 });
    key.shadow.bias = -0.0006;
    key.shadow.normalBias = 0.03;
    key.shadow.radius = 9;
    this.scene.add(wall, key, new THREE.HemisphereLight(0xffffff, 0xb9bcc4, 0.75));

    this.rain.visible = true;
    await this.renderer.compileAsync(this.scene, this.camera);
    this.rain.visible = false;
  }

  buildRoller() {
    const steel = new THREE.MeshStandardMaterial({ color: 0xd9dce0, metalness: 1, roughness: 0.24 });
    const brass = new THREE.MeshStandardMaterial({ color: 0xe0a94a, metalness: 1, roughness: 0.27 });
    const rod = (radius, length) => new THREE.CylinderGeometry(radius, radius, length, 72, 1).rotateZ(Math.PI / 2);
    this.turning = new THREE.Group();
    const plate = createPlate(this.shared, 0);
    const wheel = gear(0.80, 40, 0.12);
    for (const [geometry, material, x, scale] of [
      [rod(ROLLER, 1.14), plate, 0, 1], [rod(ROLLER + 0.012, 0.03), steel, -0.60, 1], [rod(ROLLER + 0.012, 0.03), steel, 0.60, 1],
      [rod(0.05, 1.7), steel, 0, 1], [wheel, brass, -0.72, ROLLER / 0.80], [wheel, brass, 0.70, ROLLER / 0.80],
    ]) {
      const mesh = new THREE.Mesh(geometry, material);
      mesh.position.x = x;
      mesh.scale.setScalar(scale);
      mesh.castShadow = true;
      this.turning.add(mesh);
    }
    this.roller = new THREE.Group();
    this.roller.add(this.turning);
    this.roller.visible = false;
    this.scene.add(this.roller);
  }

  buildRain() {
    const count = this.isSmall ? 26 : RAIN;
    const geometry = new THREE.PlaneGeometry(1, NOTE_HEIGHT, 6, 14);
    // The second number is above 0.5, so they fall on the right half. The text is on the left.
    const seeds = new Float32Array(count * 4);
    for (let i = 0; i < count; i++) seeds.set([(i * 0.754877) % 1, 0.5 + ((i * 0.569840) % 1) / 2, (i * 0.438579) % 1, i], i * 4);
    geometry.setAttribute("seed", new THREE.InstancedBufferAttribute(seeds, 4));
    const ink = () => ({ value: new THREE.Vector3() });
    this.rainOwn = { uFall: { value: 0 }, uAmount: { value: 0 }, uClear: { value: 0.3 }, uInkA: ink(), uInkB: ink(), uInkC: ink() };
    this.rain = new THREE.InstancedMesh(geometry, createPaper(this.shared, "rain", this.rainOwn, OWN_INK), count);
    this.rain.frustumCulled = false;
    this.rain.visible = false;
    this.scene.add(this.rain);
  }

  // What is on the notes

  /** Writes on the plate of a note. The lines around it get their numbers from the text. */
  engrave(index, { topic = "", issuer = "", unit = "" }) {
    const note = this.notes[index];
    const { plates: context, noteWidth: width } = this;
    const { height } = context.canvas;
    const number = serial(`${topic}${issuer}`);
    context.save();
    context.translate(width * index, 0);
    context.beginPath();
    context.rect(0, 0, width, height);
    context.clip();
    context.globalCompositeOperation = "source-over";
    context.fillStyle = "#000";
    context.fillRect(0, 0, width, height);
    context.globalCompositeOperation = "lighter";
    // The same before and after the words are printed
    context.fillStyle = "#ff0";
    if (topic) write(context, topic, width * 0.075, height * 0.725, width * 0.72, height * 0.232, { isBottom: true, largest: width * 0.24 });
    context.fillStyle = "#00f";
    context.font = `600 ${width * 0.034}px ${FONT}`;
    context.textAlign = "right";
    context.textBaseline = "alphabetic";
    context.fillText(issuer || "MoneyPrinter", width * 0.80, height * 0.052, width * 0.44);
    context.fillText(unit, width * 0.80, height * 0.074);
    context.translate(width * 0.958, height * 0.955);
    context.rotate(-Math.PI / 2);
    context.textAlign = "left";
    context.font = `600 ${width * 0.036}px ${FONT}`;
    context.fillText(`MP ${String(number).padStart(10, "0").replace(/(\d{3})(?=\d)/g, "$1 ")}`, 0, 0);
    context.restore();
    this.shared.uText.value.needsUpdate = true;
    note.seed = [number % 9, (number >>> 5) % 6, (number >>> 9) % 5, (number >>> 13) % 7];
    note.kick = 1;
  }

  /** Every subject has its own colours. */
  mixInk(text, offset = 0) {
    return linearInks((serial(text.toLowerCase()) + offset) % INKS.length);
  }

  setInk(index, inks) {
    const { own } = this.notes[index];
    ["uInkA", "uInkB", "uInkC"].forEach((name, at) => own[name].value.set(...inks[at]));
  }

  /** The sentences, and what is in the upper left corner. */
  setWords(lines, corner) {
    this.lines = lines;
    this.corner = corner;
    const size = 512, height = 910;
    const { script: context } = this;
    context.globalCompositeOperation = "source-over";
    context.fillStyle = "#000";
    context.fillRect(0, 0, context.canvas.width, context.canvas.height);
    context.globalCompositeOperation = "lighter";
    for (let lane = 0; lane < NOTES; lane++) {
      for (let scene = 0; scene < SCENES; scene++) {
        context.save();
        context.translate(size * scene, height * lane);
        context.fillStyle = "#f00";
        if (lines[scene]) write(context, lines[scene], size * 0.08, height * 0.235, size * 0.72, height * 0.455, { leading: 0.98, largest: size * 0.17 });
        context.font = `condensed 700 ${size * 0.29}px ${FONT}`;
        context.lineJoin = "round";
        context.lineWidth = size * 0.035;
        context.strokeStyle = "#00f";
        context.strokeText(corner, size * 0.068, height * 0.14);
        context.fillStyle = "#0f0";
        context.fillText(corner, size * 0.068, height * 0.14);
        context.restore();
      }
    }
    this.shared.uLines.value.needsUpdate = true;
  }

  setPicture(scene, image) {
    const { art: context, artWidth: width } = this;
    const height = context.canvas.height / NOTES;
    const scale = Math.max(width / image.naturalWidth, height / image.naturalHeight);
    const [w, h] = [width / scale, height / scale];
    for (let lane = 0; lane < NOTES; lane++) {
      context.drawImage(image, (image.naturalWidth - w) / 2, (image.naturalHeight - h) / 2, w, h, width * scene, height * lane, width, height);
    }
    this.shared.uArt.value.needsUpdate = true;
  }

  setVoice(loudness) {
    const data = new Uint8Array(loudness.length * NOTES * 4);
    for (let lane = 0; lane < NOTES; lane++) loudness.forEach((value, at) => { data[(lane * loudness.length + at) * 4] = value * 2.55; });
    this.shared.uVoice.value?.dispose();
    const texture = new THREE.DataTexture(data, loudness.length, NOTES);
    texture.wrapS = THREE.RepeatWrapping;
    texture.magFilter = texture.minFilter = THREE.LinearFilter;
    texture.needsUpdate = true;
    this.shared.uVoice.value = texture;
  }

  // Where the notes are

  /** Lets a note follow an element of the page. Without one, it falls out of the picture. */
  place(index, element, { lean = 0, isFlat = false } = {}) {
    Object.assign(this.notes[index], { element, lean, isFlat });
  }

  /** Makes another note the main one. They keep where they are and what is on them. */
  swap(index) {
    const { notes, main } = this;
    [notes[index], notes[main]] = [notes[main], notes[index]];
    // Each place has its own part of the plates
    [index, main].forEach((at) => { notes[at].own.uLane.value = at; });
  }

  /** A new sheet without anything on it, which comes from above. */
  blank(index) {
    const note = this.notes[index];
    note.isThere = false;
    note.design = note.alive = 0;
    note.own.uAlive.value = 0;
    note.own.uLayers.value.set(0, 0, 0, 0);
    note.own.uRows.value.set(0, 0, 0);
  }

  /** How much of the design is there, from 0 to 1. The ink follows. */
  setDesign(index, amount) { this.notes[index].design = amount; }

  /** Turns the engraving into colour. */
  setAlive(index, amount) { this.notes[index].alive = amount; }

  /** Ends what the roller is doing. */
  stop() {
    const { pass } = this;
    if (pass) this.finishPass();
    for (const { resolve } of this.passes.splice(0)) resolve();
  }

  /** Takes a layer away at once. */
  clear(index, layer) {
    const note = this.notes[index];
    note.own.uLayers.value[layer] = 0;
    if (layer === "z") note.own.uRows.value.set(0, 0, 0);
  }

  /**
   * The roller prints a layer on the main note: x design, y words, z picture, w voice.
   * Passes wait for each other. "until" is a promise: the roller gets slower and slower
   * and only arrives once it is settled.
   */
  roll(layer, { seconds = 0.9, scene = 0, until = null } = {}) {
    return new Promise((resolve) => {
      const pass = { layer, seconds, scene, resolve, at: 0, isFree: !until };
      // Do not wait in front of the first line
      if (until) pass.at = 0.1;
      until?.then(() => { pass.isFree = true; });
      this.passes.push(pass);
    });
  }

  rainDown(amount) { this.rainGoal = amount; }

  setGround(color, isNow) {
    this.ground = linear(color);
    if (isNow) this.shared.uGround.value.setRGB(...this.ground);
    this.wall.visible = color !== "#141416";
  }

  resize(width, height) {
    this.width = width;
    this.height = height;
    this.renderer.setPixelRatio(this.ratio);
    this.renderer.setSize(width, height, false);
    this.camera.aspect = width / height;
    this.camera.updateProjectionMatrix();
    this.tall = 2 * DISTANCE * Math.tan(LENS * Math.PI / 360);
  }

  // Drawing

  moveNote(note, index, delta) {
    const { mesh, own } = note;
    const ease = (speed) => (this.isStill ? 1 : 1 - Math.exp(-delta * speed));
    if (note.element) {
      const { left, top, width, height } = note.element.getBoundingClientRect();
      const x = ((left + width / 2) / this.width - 0.5) * this.tall * this.camera.aspect;
      const y = (0.5 - (top + height / 2) / this.height) * this.tall;
      const scale = width / this.height * this.tall;
      if (!note.isThere) {
        note.isThere = true;
        mesh.position.set(x + note.lean * 2, this.isStill ? y : this.tall * 0.95, 0.6);
        mesh.rotation.set(-0.9, 0.5, note.lean + 0.3);
        mesh.scale.setScalar(scale);
      }
      mesh.visible = true;
      const before = mesh.position.y;
      const t = ease(note.isFlat ? 7 : 4.6);
      mesh.position.x += (x - mesh.position.x) * t;
      mesh.position.y += (y - mesh.position.y) * t;
      mesh.position.z += ((note.isFlat ? 0 : 0.12 * note.kick) - mesh.position.z) * t;
      mesh.scale.setScalar(mix(mesh.scale.x, scale, t));
      const away = Math.min(1, Math.abs(before - mesh.position.y) * 8 + Math.abs(x - mesh.position.x) * 0.4);
      const calm = note.isFlat || this.isStill ? 0 : 1;
      const sway = Math.sin(this.time * 0.9 + index * 2);
      const turn = ease(6);
      const goal = [
        calm * (this.look.y * 0.16 + 0.03 * sway) - away * 0.35,
        calm * (this.look.x * 0.26 + 0.05 * Math.sin(this.time * 0.7 + index)),
        note.lean * (note.isFlat ? 0 : 1) + calm * 0.012 * sway,
      ];
      ["x", "y", "z"].forEach((axis, at) => { mesh.rotation[axis] += (goal[at] - mesh.rotation[axis]) * turn; });
      own.uCurl.value += (calm * (0.05 + 0.03 * sway) + away * 0.4 + note.kick * 0.04 - own.uCurl.value) * turn;
    } else if (mesh.visible) {
      mesh.position.y -= delta * (3 + (this.tall - mesh.position.y) * 1.4);
      mesh.position.x += delta * (index - 1) * 2;
      mesh.rotation.x += delta * 2.4;
      mesh.rotation.z += delta * (index - 1.2);
      if (mesh.position.y < -this.tall || this.isStill) { mesh.visible = false; note.isThere = false; }
    }

    note.kick *= Math.exp(-delta * 7);
    if (note.seed) {
      own.uMorph.value -= delta * 6;
      if (own.uMorph.value <= 0.03 || this.isStill) { own.uSeed.value.set(...note.seed); note.seed = null; }
    } else {
      own.uMorph.value += (1 - own.uMorph.value) * ease(7);
    }
    own.uMorph.value = clamp(own.uMorph.value, 0.02, 1);
    // Unless the roller prints it right now
    const isRolled = index === this.main && this.pass?.layer === "x";
    if (!isRolled) own.uLayers.value.x += (note.design - own.uLayers.value.x) * ease(5);
    own.uAlive.value += (note.alive - own.uAlive.value) * ease(1.7);
  }

  moveRoller(delta) {
    const note = this.notes[this.main];
    if (!this.pass && this.passes.length > 0) {
      this.pass = this.passes.shift();
      const { layer, scene } = this.pass;
      const { uRows, uLayers } = note.own;
      if (layer === "z") {
        // The picture that is there stays until the roller has passed it
        uRows.value.set(scene, uRows.value.x, uLayers.value.z > 0.99 ? 1 : 0);
      }
      uLayers.value[layer] = 0;
    }
    const { pass } = this;
    this.roller.visible = Boolean(pass) && !this.isStill;
    if (!pass) return;

    if (this.isStill) pass.at = pass.isFree ? 1 : 0;
    else if (pass.isFree) pass.at += delta / pass.seconds;
    else pass.at += (0.86 - pass.at) * (1 - Math.exp(-delta * 0.13));
    const at = clamp(pass.at);
    // It starts above the note and ends below
        const edge = mix(-0.16, 1.16, at);
    note.own.uLayers.value[pass.layer] = clamp(edge);
    const { mesh } = note;
    this.roller.position.set(0, (0.5 - edge) * NOTE_HEIGHT, ROLLER + 0.02 + Math.max(0, Math.abs(edge - 0.5) - 0.5) * 1.6).multiplyScalar(mesh.scale.x)
      .applyEuler(mesh.rotation).add(mesh.position);
    this.roller.rotation.copy(mesh.rotation);
    this.roller.scale.setScalar(mesh.scale.x);
    this.turning.rotation.x = edge * NOTE_HEIGHT / ROLLER;
    if (at >= 1) this.finishPass();
  }

  finishPass() {
    const { pass } = this;
    const note = this.notes[this.main];
    note.own.uLayers.value[pass.layer] = 1;
    if (pass.layer === "x") note.design = 1;
    if (pass.layer === "z") note.own.uRows.value.set(pass.scene, pass.scene, 1);
    this.pass = null;
    pass.resolve();
  }

  frame(delta) {
    this.time += this.isStill ? 0 : delta;
    this.look.lerp(this.pointer, 1 - Math.exp(-delta * 4));
    const { shared } = this;
    shared.uTime.value = this.time;
    shared.uPlaying.value += (this.loudness() - shared.uPlaying.value) * (1 - Math.exp(-delta * 16));
    if (this.ground) {
      const now = shared.uGround.value;
      const t = 1 - Math.exp(-delta * 5);
      now.setRGB(mix(now.r, this.ground[0], t), mix(now.g, this.ground[1], t), mix(now.b, this.ground[2], t));
    }
    this.moveRoller(delta);
    this.notes.forEach((note, index) => this.moveNote(note, index, delta));

    const { uAmount, uFall, uClear } = this.rainOwn;
    for (const name of ["uInkA", "uInkB", "uInkC"]) this.rainOwn[name].value.copy(this.notes[this.main].own[name].value);
    uAmount.value += (this.rainGoal * this.rain.count - uAmount.value) * (1 - Math.exp(-delta * 1.2));
    this.rain.visible = uAmount.value > 0.5 && !this.isStill;
    uFall.value = this.time * 0.075;
    uClear.value = this.camera.aspect < 0.9 ? -0.21 : 0.02;
    this.renderer.render(this.scene, this.camera);
  }
}

const linearInks = (index) => INKS[index].map(linear);
