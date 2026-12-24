// The press: a sheet of paper runs down through six cylinders, and each one prints a layer.

import { INK } from "./ink.js";
import { layPaper } from "./path.js";
import { SHORTS } from "./shorts.js";
import { Titles, drawCaptions, drawScripts, drawVoices, loadPictures } from "./textures.js";
import * as THREE from "./vendor.js";

const NOTE_HEIGHT = 16 / 9;
const LANES = 3;
export const STATIONS = 6;
const SPACING = 4.5;
const RAIN = 90;

// Polished metal shows the colour of the room
const GLOW = /* glsl */ `
  {
    vec3 mirrored = reflect(-normalize(vViewPosition), normal);
    float room = 1.0 - smoothstep(0.05, 0.62, abs(mirrored.y + 0.12)) + 0.45 * smoothstep(0.55, 0.95, -mirrored.y);
    totalEmissiveRadiance += uGround * room * 0.62 * GLOSS;
  }`;

const clamp = (value, low = 0, high = 1) => Math.min(high, Math.max(low, value));
const mix = (from, to, amount) => from + (to - from) * amount;
const smooth = (value) => { const t = clamp(value); return t * t * (3 - 2 * t); };

function gear(radius, teeth, depth) {
  const shape = new THREE.Shape();
  const tooth = Math.PI * 2 / teeth;
  for (let i = 0; i < teeth; i++) {
    for (const [part, height] of [[0, -0.045], [0.22, -0.045], [0.34, 0.05], [0.66, 0.05], [0.78, -0.045]]) {
      const angle = (i + part) * tooth;
      const point = [(radius + height) * Math.cos(angle), (radius + height) * Math.sin(angle)];
      if (i || part) shape.lineTo(...point); else shape.moveTo(...point);
    }
  }
  const holes = 6;
  for (let i = 0; i < holes; i++) {
    const hole = new THREE.Path();
    const angle = i / holes * Math.PI * 2;
    hole.absarc(Math.cos(angle) * radius * 0.56, Math.sin(angle) * radius * 0.56, radius * 0.19, 0, Math.PI * 2, true);
    shape.holes.push(hole);
  }
  const geometry = new THREE.ExtrudeGeometry(shape, { depth, bevelEnabled: true, bevelSize: 0.012, bevelThickness: 0.012, bevelSegments: 1, curveSegments: 20 });
  geometry.rotateY(Math.PI / 2);
  return geometry;
}

/** Soft boxes in a dark studio, which is what makes metal look like metal. */
function createStudio(renderer) {
  const studio = new THREE.Scene();
  const box = (color, strength, size, position) => {
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(...size), new THREE.MeshBasicMaterial({ color: new THREE.Color(color).multiplyScalar(strength) }));
    mesh.position.set(...position);
    studio.add(mesh);
  };
  studio.add(new THREE.Mesh(new THREE.SphereGeometry(30, 32, 16), new THREE.MeshBasicMaterial({ color: 0x5b5e63, side: THREE.BackSide })));
  box(0xffffff, 9, [16, 0.2, 5], [0, 11, 5]);
  box(0xffffff, 5, [0.2, 12, 3], [-12, 2, 4]);
  box(0xffffff, 3.2, [0.2, 14, 1.2], [12, 0, 7]);
  box(0xffffff, 4, [18, 0.9, 0.2], [0, 3.2, 13]);
  box(0x101114, 1, [30, 4.5, 0.2], [0, -1.2, 14]);
  box(0x101114, 1, [30, 0.2, 14], [0, -10, 4]);
  box(0x17181b, 1, [30, 2.2, 0.2], [0, 6.2, 13.5]);
  const generator = new THREE.PMREMGenerator(renderer);
  const texture = generator.fromScene(studio, 0.012).texture;
  generator.dispose();
  return texture;
}

export class Press {
  constructor(canvas, { isSmall, isStill }) {
    this.isStill = isStill;
    this.isSmall = isSmall;
    const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: "high-performance" });
    this.renderer = renderer;
    renderer.toneMapping = THREE.NeutralToneMapping;
    renderer.toneMappingExposure = 1.0;
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFShadowMap;
    renderer.setClearColor(0, 0);
    this.ratio = Math.min(window.devicePixelRatio || 1, isSmall ? 1.75 : 2);
    this.scene = new THREE.Scene();
    this.scene.environment = createStudio(renderer);
    canvas.addEventListener("webglcontextrestored", () => { this.scene.environment = createStudio(renderer); });
    this.scene.environmentIntensity = 0.62;
    this.camera = new THREE.PerspectiveCamera(34, 1, 0.1, 80);
    this.feed = 0;
    this.speed = 0.42;
    this.boost = 0;
    this.morph = 1;
    this.time = 0;
    this.station = 0;
    this.goal = 0;
    this.pointer = new THREE.Vector2();
    this.look = new THREE.Vector2();
    this.spinning = [];
    this.position = new THREE.Vector3();
    this.target = new THREE.Vector3();
  }

  async load(base, topic) {
    const most = this.renderer.capabilities.getMaxAnisotropy();
    const anisotropy = Math.min(most, this.isSmall ? 4 : 12);
    const limit = this.renderer.capabilities.maxTextureSize;
    const text = this.isSmall || limit < 8192 ? 512 : 800;
    this.titles = new Titles(this.isSmall ? 640 : 960, anisotropy);
    this.uniforms = {
      uArt: { value: await loadPictures(base, this.isSmall || limit < 4096 ? 0.75 : 1, anisotropy) },
      uText: { value: this.titles.texture },
      uLines: { value: drawScripts(text, anisotropy) },
      uCaptions: { value: drawCaptions(this.isSmall ? 384 : 640, anisotropy) },
      uVoice: { value: drawVoices() },
      uGround: { value: new THREE.Color() }, uTime: { value: 0 }, uMorph: { value: 1 }, uPlaying: { value: 0 }, uFeed: { value: 0 },
      uSeed: { value: new THREE.Vector4(3, 2, 2, 1) },
      uContacts: { value: new Array(STATIONS).fill(0) },
    };
    this.print(topic, true);
    this.build();

    // Prepare everything now, so that nothing stutters once it appears
    const late = [...this.cards, this.rain];
    for (const mesh of late) mesh.visible = true;
    await this.renderer.compileAsync(this.scene, this.camera);
    for (const mesh of late) mesh.visible = false;
  }

  /** Puts another topic on the plates. */
  print(topic, isFirst = false) {
    const number = this.titles.draw(topic);
    this.nextSeed = [number % 9, (number >>> 5) % 6, (number >>> 9) % 5, (number >>> 13) % 7];
    if (isFirst) {
      this.uniforms.uSeed.value.set(...this.nextSeed);
      this.nextSeed = null;
    }
  }

  build() {
    const { scene } = this;
    const cylinders = [{ y: 3.75, z: -1.15, radius: 1.35, side: 1, kind: "roll" }];
    for (let i = 0; i < STATIONS; i++) {
      cylinders.push({ y: -i * SPACING, z: 0.05, radius: 0.72, side: -1, kind: "print", index: i });
      cylinders.push({ y: -i * SPACING - 2.45, z: 0.12, radius: 0.46, side: 1, kind: "guide" });
    }
    const width = LANES + 0.12;
    const { points, contacts, length } = layPaper(cylinders, 1.2);
    this.points = points;
    this.uniforms.uContacts.value = contacts.filter((_, index) => cylinders[index].kind === "print");
    this.end = points[points.length - 1];
    this.length = length;

    // Paper
    const across = 24;
    const position = [], normal = [], place = [], index = [];
    points.forEach(([z, y, nz, ny, distance]) => {
      for (let i = 0; i <= across; i++) {
        position.push((i / across - 0.5) * width, y, z);
        normal.push(0, ny, nz);
        place.push((i / across - 0.5) * width + LANES / 2, distance);
      }
    });
    for (let j = 0; j < points.length - 1; j++) {
      for (let i = 0; i < across; i++) {
        const a = j * (across + 1) + i, b = a + across + 1;
        index.push(a, b, a + 1, b, b + 1, a + 1);
      }
    }
    const paper = new THREE.BufferGeometry();
    paper.setAttribute("position", new THREE.Float32BufferAttribute(position, 3));
    paper.setAttribute("normal", new THREE.Float32BufferAttribute(normal, 3));
    paper.setAttribute("place", new THREE.Float32BufferAttribute(place, 2));
    paper.setIndex(index);
    const web = new THREE.Mesh(paper, this.createPaper("web"));
    web.castShadow = web.receiveShadow = true;
    web.frustumCulled = false;
    this.web = web;
    scene.add(web);

    // Cylinders
    const steel = new THREE.MeshStandardMaterial({ color: 0xd9dce0, metalness: 1, roughness: 0.24 });
    const dark = new THREE.MeshStandardMaterial({ color: 0x24262b, metalness: 0.7, roughness: 0.38 });
    const rubber = new THREE.MeshStandardMaterial({ color: 0x1b1c20, metalness: 0, roughness: 0.55 });
    const brass = new THREE.MeshStandardMaterial({ color: 0xe0a94a, metalness: 1, roughness: 0.27 });
    for (const [metal, gloss] of [[steel, "0.9"], [brass, "vec3(0.75, 0.5, 0.2)"]]) {
      metal.customProgramCacheKey = () => gloss;
      metal.onBeforeCompile = (shader) => {
        shader.uniforms.uGround = this.uniforms.uGround;
        shader.fragmentShader = shader.fragmentShader
          .replace("#include <common>", "#include <common>\nuniform vec3 uGround;")
          .replace("#include <emissivemap_fragment>", `#include <emissivemap_fragment>\n${GLOW.replace("GLOSS", gloss)}`);
      };
    }
    const bigGear = gear(0.80, 40, 0.12), smallGear = gear(0.54, 27, 0.12);
    const add = (geometry, material, x, y, z, group) => {
      const mesh = new THREE.Mesh(geometry, material);
      mesh.position.set(x, y, z);
      mesh.castShadow = mesh.receiveShadow = true;
      (group || scene).add(mesh);
      return mesh;
    };
    const rod = (radius, long, segments = 72) => new THREE.CylinderGeometry(radius, radius, long, segments, 1).rotateZ(Math.PI / 2);

    for (const { y, z, radius, side, kind, index: station } of cylinders) {
      const group = new THREE.Group();
      group.position.set(0, y, z);
      scene.add(group);
      // How the surface turns when the paper moves down by one
      this.spinning.push([group, side / radius]);
      if (kind === "roll") {
        add(rod(radius - 0.004, width, 128), new THREE.MeshStandardMaterial({ color: 0xf0f0ee, roughness: 0.85 }), 0, 0, 0, group);
        const face = new THREE.CircleGeometry(radius - 0.004, 96).rotateY(-Math.PI / 2);
        add(face, this.createRollEnd(), -width / 2 - 0.004, 0, 0, group);
        add(rod(0.16, width + 1.5), steel, 0, 0, 0, group);
        continue;
      }
      if (kind === "print") {
        add(rod(radius - 0.006, width + 0.18, 128), this.createPlate(station), 0, 0, 0, group);
        add(rod(radius + 0.03, 0.07, 96), steel, -width / 2 - 0.13, 0, 0, group);
        add(rod(radius + 0.03, 0.07, 96), steel, width / 2 + 0.13, 0, 0, group);
        add(bigGear, brass, -width / 2 - 0.42, 0, 0, group);
      } else {
        add(rod(radius - 0.006, width + 0.18, 96), rubber, 0, 0, 0, group);
        add(smallGear, steel, -width / 2 - 0.42, 0, 0, group);
      }
      add(rod(0.13, width + 1.35, 32), steel, 0, 0, 0, group);
    }

    const middle = -(STATIONS - 1) * SPACING / 2;

    // The wall behind takes the shadow
    this.wall = new THREE.Mesh(new THREE.PlaneGeometry(60, 80), new THREE.ShadowMaterial({ opacity: 0.20 }));
    this.wall.position.set(0, middle, -3.4);
    this.wall.receiveShadow = true;
    scene.add(this.wall);

    // Light
    const key = new THREE.DirectionalLight(0xffffff, 2.5);
    key.castShadow = true;
    key.shadow.mapSize.setScalar(this.isSmall ? 1024 : 2048);
    Object.assign(key.shadow.camera, { left: -6, right: 6, top: 6, bottom: -6, near: 1, far: 30 });
    key.shadow.bias = -0.0006;
    key.shadow.normalBias = 0.03;
    key.shadow.radius = 7;
    key.shadow.intensity = 0.62;
    this.key = key;
    scene.add(key, key.target);
    scene.add(new THREE.HemisphereLight(0xffffff, 0xb9bcc4, 0.75));

    // The three notes that become videos
    this.cards = SHORTS.map((_, lane) => {
      const uniforms = { uCurl: { value: 0 }, uLane: { value: lane }, uRow: { value: 0 } };
      const mesh = new THREE.Mesh(new THREE.PlaneGeometry(1, NOTE_HEIGHT, 12, 28), this.createPaper("card", uniforms));
      mesh.castShadow = true;
      mesh.visible = false;
      mesh.frustumCulled = false;
      mesh.userData = uniforms;
      scene.add(mesh);
      return mesh;
    });

    // Notes in the air
    const count = this.isSmall ? 34 : RAIN;
    const note = new THREE.PlaneGeometry(1, NOTE_HEIGHT, 6, 14);
    const seeds = new Float32Array(count * 4);
    for (let i = 0; i < count; i++) seeds.set([(i * 0.754877) % 1, (i * 0.569840) % 1, (i * 0.438579) % 1, i], i * 4);
    note.setAttribute("seed", new THREE.InstancedBufferAttribute(seeds, 4));
    this.rain = new THREE.InstancedMesh(note, this.createPaper("rain", { uFall: { value: 0 }, uAmount: { value: 0 }, uClear: { value: 0.3 } }), count);
    this.rain.frustumCulled = false;
    this.rain.visible = false;
    scene.add(this.rain);
  }

  /** Paper on both sides. "web" is the sheet, "card" one note, "rain" many of them. */
  createPaper(kind, own = {}) {
    const material = new THREE.MeshStandardMaterial({ side: THREE.DoubleSide, roughness: 0.8 });
    material.defines = { [`IS_${kind.toUpperCase()}`]: 1, LANES };
    material.customProgramCacheKey = () => `paper-${kind}`;
    material.userData.own = own;
    material.onBeforeCompile = (shader) => {
      Object.assign(shader.uniforms, this.uniforms, own);
      shader.vertexShader = shader.vertexShader
        .replace("#include <common>", `#include <common>
          varying vec3 vPlace;
          uniform float uTime;
          #ifdef IS_WEB
          attribute vec2 place;
          #endif
          #ifdef IS_CARD
          uniform float uCurl, uLane, uRow;
          #endif
          #ifdef IS_RAIN
          attribute vec4 seed;
          uniform float uFall, uAmount, uClear;
          mat3 turnAround(vec3 axis, float angle) {
            float s = sin(angle), c = cos(angle), o = 1.0 - c;
            return mat3(o*axis.x*axis.x+c, o*axis.x*axis.y+axis.z*s, o*axis.z*axis.x-axis.y*s,
              o*axis.x*axis.y-axis.z*s, o*axis.y*axis.y+c, o*axis.y*axis.z+axis.x*s,
              o*axis.z*axis.x+axis.y*s, o*axis.y*axis.z-axis.x*s, o*axis.z*axis.z+c);
          }
          #endif
          vec3 bend(vec3 p, float amount) {
            p.z += amount * (p.y * p.y * 0.5 - 0.35) + amount * 0.35 * sin(p.x * 2.4 + p.y * 1.5);
            return p;
          }`)
        .replace("#include <beginnormal_vertex>", `#include <beginnormal_vertex>
          #ifdef IS_CARD
          objectNormal = normalize(vec3(-uCurl * 0.84 * cos(position.x * 2.4 + position.y * 1.5), -uCurl * (position.y + 0.52 * cos(position.x * 2.4 + position.y * 1.5)), 1.0));
          #endif
          #ifdef IS_RAIN
          float curl = 0.35 * sin(uTime * (1.1 + seed.x) + seed.w);
          vec3 axis = normalize(vec3(seed.x - 0.3, seed.y - 0.5, seed.z - 0.5) + 0.001);
          mat3 tumble = turnAround(axis, uTime * (0.35 + seed.y * 0.6) + seed.w * 2.4);
          objectNormal = tumble * normalize(vec3(0.0, -curl * position.y, 1.0));
          #endif`)
        .replace("#include <begin_vertex>", `#include <begin_vertex>
          #ifdef IS_WEB
          vPlace = vec3(place, 0.0);
          #endif
          #ifdef IS_CARD
          transformed = bend(transformed, uCurl);
          vPlace = vec3(position.x + 0.5, 0.5 - position.y / 1.7777778, uLane + uRow * 10.0);
          #endif
          #ifdef IS_RAIN
          transformed = tumble * bend(transformed * mix(0.5, 0.8, seed.z), curl);
          float drop = fract(seed.x + uFall * (0.6 + 0.5 * seed.y));
          // They fall to the left and right of what there is to read
          float far = 1.0 + seed.z * 9.0;
          float aside = mix(uClear, uClear + 0.42, fract(seed.y * 7.13)) * (seed.y < 0.5 ? -1.0 : 1.0);
          transformed += vec3(aside * (far + 8.4) + 0.5 * sin(uTime * 0.7 + seed.w), (0.5 - drop) * (far + 9.0) * 0.95, -far);
          transformed *= step(seed.w, uAmount);
          vPlace = vec3(position.x + 0.5, 0.5 - position.y / 1.7777778, mod(seed.w, 3.0) + mod(floor(seed.w / 3.0), 5.0) * 10.0);
          #endif`);
      shader.fragmentShader = shader.fragmentShader
        .replace("#include <common>", `#include <common>
          varying vec3 vPlace;
          uniform float uFeed;
          uniform float uContacts[${STATIONS}];
          ${INK}
          Note note;`)
        .replace("#include <color_fragment>", `#include <color_fragment>
          #ifdef IS_WEB
            stepX = dFdx(vPlace.xy) / vec2(1.0, NOTE_HEIGHT); stepY = dFdy(vPlace.xy) / vec2(1.0, NOTE_HEIGHT);
            float x = clamp(vPlace.x, 0.0, float(LANES) - 0.0001);
            float lane = floor(x);
            float at = (vPlace.y - uFeed) / NOTE_HEIGHT;
            vec2 uv = vec2(x - lane, fract(at));
            // Texture coordinates jump between two notes, so the scene is chosen per note
            float row = floor(at) + 5000.0 + lane * 2.0;
            #define REACHED(i) smoothstep(uContacts[i] - 0.03, uContacts[i] + 0.03, vPlace.y)
            note = drawNote(uv, lane, row, REACHED(0), vec4(REACHED(1), REACHED(2), REACHED(3), REACHED(4)), REACHED(5));
          #else
            stepX = dFdx(vPlace.xy); stepY = dFdy(vPlace.xy);
            float lane = mod(vPlace.z, 10.0);
            lane = floor(lane + 0.5);
            note = drawNote(vPlace.xy, lane, floor(vPlace.z / 10.0 + 0.01), 1.0, vec4(1.0), 1.0);
          #endif
          if (!gl_FrontFacing) {
            #ifdef IS_WEB
            vec2 back = vPlace.xy; float seen = 1.0;
            back.y -= uFeed;
            #else
            vec2 back = vec2(vPlace.x, vPlace.y * NOTE_HEIGHT) + lane; float seen = 1.0;
            #endif
            #ifdef IS_WEB
            float ink = 0.0;
            #else
            float ink = weave(back.y * 40.0 + 3.0 * sin(back.x * 9.0), 0.28);
            #endif
            note.color = mix(vec3(0.88), mix(inkA(lane), vec3(0.88), 0.25), ink);
            note.metal = 0.0; note.rough = 0.85; note.foil = 0.0;
          }
          diffuseColor.rgb = note.color;`)
        .replace("#include <roughnessmap_fragment>", "float roughnessFactor = note.rough;")
        .replace("#include <metalnessmap_fragment>", "float metalnessFactor = note.metal;")
        .replace("#include <emissivemap_fragment>", `#include <emissivemap_fragment>
          if (note.foil > 0.0) {
            vec3 eye = normalize(vViewPosition);
            float turn = dot(eye, normalize(vec3(0.35, 0.9, 0.1))) * 2.6 + dot(normal, vec3(0.6, 1.0, 0.2)) * 1.5;
            float cellTurn = note.foil > 0.8 ? 0.45 : 0.0;
            vec3 rainbow = spectrum(turn + vPlace.y * 0.9 + cellTurn);
            diffuseColor.rgb = mix(vec3(0.92), rainbow, 0.55);
            totalEmissiveRadiance += (rainbow * 0.5 + 0.12) * note.foil * 0.62;
          }`);
    };
    return material;
  }

  /** A printing plate: steel with the lines engraved into it, and ink in the lines. */
  createPlate(station) {
    const colors = [0x0072ee, 0x141519, 0x7a1fd0, 0xff3d2e, 0xffc400, 0x00a48c];
    const material = new THREE.MeshStandardMaterial({ color: 0xe6e8eb, metalness: 1, roughness: 0.16 });
    material.customProgramCacheKey = () => "plate";
    const own = { uInk: { value: new THREE.Color(colors[station]) }, uKind: { value: station } };
    material.onBeforeCompile = (shader) => {
      Object.assign(shader.uniforms, this.uniforms, own);
      shader.vertexShader = shader.vertexShader
        .replace("#include <common>", "#include <common>\nvarying vec3 vAt;")
        .replace("#include <begin_vertex>", "#include <begin_vertex>\nvAt = position;");
      shader.fragmentShader = shader.fragmentShader
        .replace("#include <common>", `#include <common>
          varying vec3 vAt; uniform vec3 uInk, uGround; uniform float uKind;
          ${INK}
          float engraved;`)
        .replace("#include <color_fragment>", `#include <color_fragment>
          {
            float around = atan(vAt.y, vAt.z) / (2.0 * PI);
            vec2 p = vec2(fract(vAt.x + 0.5) - 0.5, (fract(around * 3.0) - 0.5) * 1.5);
            float radius = length(p), angle = atan(p.y, p.x);
            float side = step(abs(vAt.x), 1.56);
            float pixel = 0.6 * (length(dFdx(vAt)) + length(dFdy(vAt)));
            engraved = band(radius, angle, 0.36, 0.09, 12.0 + uKind, 8.0, 0.0, 0.34, pixel);
            engraved = max(engraved, band(radius, angle, 0.17, 0.12, 5.0 + uKind, 12.0, 0.0, 0.36, pixel));
            engraved = max(engraved, draw(around * 90.0 + 1.6 * sin(vAt.x * 9.0), 0.22, pixel * 23.0) * smoothstep(0.44, 0.47, radius));
            engraved *= side;
            diffuseColor.rgb = mix(diffuseColor.rgb, uInk, engraved);
          }`)
        .replace("#include <roughnessmap_fragment>", "float roughnessFactor = mix(roughness, 0.34, engraved);")
        .replace("#include <metalnessmap_fragment>", "float metalnessFactor = mix(metalness, 0.25, engraved);")
        .replace("#include <emissivemap_fragment>", `#include <emissivemap_fragment>\n${GLOW.replace("GLOSS", "(1.0 - engraved * 0.8)")}`);
    };
    return material;
  }

  createRollEnd() {
    const material = new THREE.MeshStandardMaterial({ color: 0xe9e9e6, roughness: 0.9, side: THREE.DoubleSide });
    material.onBeforeCompile = (shader) => {
      shader.vertexShader = shader.vertexShader
        .replace("#include <common>", "#include <common>\nvarying vec3 vAt;")
        .replace("#include <begin_vertex>", "#include <begin_vertex>\nvAt = position;");
      shader.fragmentShader = shader.fragmentShader
        .replace("#include <common>", "#include <common>\nvarying vec3 vAt;")
        .replace("#include <color_fragment>", `#include <color_fragment>
          float turns = length(vAt.yz) * 46.0 + atan(vAt.y, vAt.z) / 6.28318;
          diffuseColor.rgb *= 0.80 + 0.20 * smoothstep(0.05, 0.35, abs(fract(turns) - 0.5));`);
    };
    return material;
  }

  resize(width, height) {
    this.width = width;
    this.height = height;
    this.renderer.setPixelRatio(this.ratio);
    this.renderer.setSize(width, height, false);
    this.camera.aspect = width / height;
    this.isTall = width / height < 0.9;
  }

  /** Where the camera is for each part of the page. */
  shot(index) {
    const y = -clamp(index, 0, STATIONS - 1) * SPACING;
    const tall = this.isTall;
    // position, what it looks at, how far the picture is moved to the right and down, lens
    const shots = [
      { from: [-2.7, y - 2.75, 5.0], to: [0.2, y - 0.75, -0.2], roll: -0.15, x: 0.235, lens: 36 },
      { from: [-0.8, y - 1.0, 5.3], to: [0.0, y - 1.42, 0], roll: 0.03, x: 0.235, lens: 34 },
      { from: [1.5, y - 2.1, 5.1], to: [0.05, y - 1.35, 0], roll: 0.07, x: 0.235, lens: 34 },
      { from: [-2.3, y - 0.6, 4.9], to: [-0.05, y - 1.45, 0], roll: 0.10, x: 0.235, lens: 34 },
      { from: [0.6, y - 2.7, 5.0], to: [0.0, y - 1.35, 0], roll: -0.06, x: 0.235, lens: 34 },
      { from: [-1.5, y - 2.4, 5.2], to: [0, y - 1.4, 0], roll: -0.05, x: 0.235, lens: 34 },
      { from: [0.0, y - 9.2, 8.4], to: [0, y - 9.4, 0], roll: 0, x: 0, lens: 34 },
    ];
    const shot = shots[clamp(index, 0, shots.length - 1)];
    if (!tall) {
      // Go back in narrower windows, or the gears would cover the text
      const back = clamp(1.86 / this.camera.aspect, 1, 1.5);
      return { ...shot, from: shot.from.map((value, axis) => mix(shot.to[axis], value, back)), y: 0 };
    }
    // There is less room, and the text is below the press
    if (index <= 0) return { from: [-1.7, y - 3.2, 6.0], to: [0.1, y - 1.02, -0.1], roll: -0.13, x: 0, y: 0.27, lens: 40 };
    const [x, up, z] = shot.from;
    return { from: [x * 0.55, up, z * 1.22], to: shot.to, roll: shot.roll, x: 0, y: index < 6 ? 0.19 : 0, lens: 40 };
  }

  place(station) {
    const first = Math.floor(station);
    // Stay a while at each cylinder, then move on
    const amount = smooth(first < STATIONS - 1 ? (station - first - 0.12) / 0.76 : (station - first - 0.3) / 0.7);
    const a = this.shot(first), b = this.shot(first + 1);
    const blend = (name) => a[name].map((value, index) => mix(value, b[name][index], amount));
    this.position.set(...blend("from"));
    this.target.set(...blend("to"));
    const between = Math.sin(amount * Math.PI);
    if (first < STATIONS - 1) this.position.z += between * 0.9;
    this.look.lerp(this.pointer, 0.06);
    this.position.x += this.look.x * 0.42;
    this.position.y -= this.look.y * 0.30;
    this.camera.position.copy(this.position);
    this.camera.up.set(0, 1, 0);
    this.camera.lookAt(this.target);
    this.camera.rotateZ(mix(a.roll, b.roll, amount));
    this.camera.fov = mix(a.lens, b.lens, amount);
    const x = mix(a.x, b.x, amount) * this.width, y = mix(a.y, b.y, amount) * this.height;
    this.camera.setViewOffset(this.width, this.height, -x, y, this.width, this.height);
    this.camera.updateMatrixWorld();

    this.key.target.position.set(0, this.target.y - 0.3, 0);
    this.key.position.set(-5.5, this.target.y + 4.6, 10.5);
    this.key.target.updateMatrixWorld();
  }

  /** Turns a rectangle of the page into a place in front of the camera. */
  spot(rectangle, distance) {
    const x = (rectangle.left + rectangle.width / 2) / this.width * 2 - 1;
    const y = 1 - (rectangle.top + rectangle.height / 2) / this.height * 2;
    const ray = new THREE.Vector3(x, y, 0.5).unproject(this.camera).sub(this.camera.position);
    const ahead = new THREE.Vector3();
    this.camera.getWorldDirection(ahead);
    ray.multiplyScalar(distance / ray.dot(ahead));
    const tall = 2 * distance * Math.tan(this.camera.fov * Math.PI / 360);
    return { at: ray.add(this.camera.position), scale: rectangle.width / this.height * tall };
  }

  /** The notes leave the press and land where the page shows the videos. */
  fly(progress, rectangles) {
    const start = new THREE.Vector3();
    this.cards.forEach((card, lane) => {
      const local = clamp(progress * 1.25 - lane * 0.10);
      // Once they have landed, the page shows the videos in their place
      const isFlying = local > 0.001 && progress < 0.995;
      card.visible = isFlying && rectangles[lane] !== undefined;
      if (!card.visible) return;
      const { at, scale } = this.spot(rectangles[lane], 5.2);
      const amount = smooth(local);
      start.set(lane - 1, this.end[1] + NOTE_HEIGHT / 2 - 0.2, this.end[0] + 0.05);
      card.position.lerpVectors(start, at, amount);
      const air = Math.sin(amount * Math.PI);
      card.position.z += air * 1.3;
      card.position.x += air * (lane - 1) * 0.6;
      card.scale.setScalar(mix(1, scale, amount));
      card.rotation.set(air * (0.7 - lane * 0.35), amount * Math.PI * 2 * (lane === 1 ? -1 : 1), air * (lane - 1) * -0.5);
      card.userData.uCurl.value = air * 0.5;
    });
  }

  frame(delta, { station, flight, rectangles, rain, isPlaying }) {
    const step = this.isStill ? 0 : delta;
    this.goal = station;
    const follow = this.isStill ? 1 : 1 - Math.exp(-delta * 7);
    const before = this.station;
    this.station += (this.goal - this.station) * follow;
    this.boost *= Math.exp(-delta * 1.6);
    this.time += step;
    this.feed += step * (this.speed + this.boost) + Math.max(0, this.station - before) * 1.4;
    if (this.nextSeed) {
      this.morph -= delta * 5;
      if (this.morph <= 0 || this.isStill) {
        this.uniforms.uSeed.value.set(...this.nextSeed);
        this.nextSeed = null;
      }
    } else {
      this.morph += (1 - this.morph) * (1 - Math.exp(-delta * 6));
    }
    const { uniforms } = this;
    uniforms.uTime.value = this.time;
    uniforms.uFeed.value = this.feed % (NOTE_HEIGHT * 5 * 600);
    uniforms.uMorph.value = clamp(this.morph, 0.02, 1);
    uniforms.uPlaying.value += ((isPlaying || 0) - uniforms.uPlaying.value) * (1 - Math.exp(-delta * 14));
    for (const [group, turns] of this.spinning) group.rotation.x = turns * this.feed;

    this.place(clamp(this.station, 0, STATIONS + 0.999));
    this.fly(flight, rectangles);
    this.rain.visible = rain > 0.01;
    if (this.rain.visible) {
      const own = this.rain.material.userData.own;
      own.uAmount.value = rain * this.rain.count;
      own.uFall.value = this.time * 0.075;
      own.uClear.value = this.isTall ? 0.02 : 0.19 * this.camera.aspect;
      this.rain.position.set(0, this.camera.position.y, 0);
    }
    this.renderer.render(this.scene, this.camera);
  }
}
