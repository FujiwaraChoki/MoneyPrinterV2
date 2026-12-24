// Draws a note the way banknotes are printed: woven lines, engraved pictures and foil. All of
// it is calculated per pixel, so the lines stay sharp at every distance.

export const INK = /* glsl */ `
#define NOTE_HEIGHT 1.7777778
uniform sampler2D uArt, uText, uLines, uCaptions, uVoice;
uniform float uTime, uMorph, uPlaying;
uniform vec4 uSeed;
// How fast the place on the note changes from pixel to pixel. Textures need it, because the
// place itself jumps between two notes.
vec2 stepX, stepY;

vec3 toLinear(vec3 c) { return pow(c, vec3(2.2)); }

float hash(vec2 p) { p = fract(p * vec2(123.34, 456.21)); p += dot(p, p + 45.32); return fract(p.x * p.y); }

// Lines at every whole number of "phase". "width" is how much of the paper they cover.
// Fades to an even tone when they get finer than the pixels.
float weave(float phase, float width) {
  float size = min(fwidth(fract(phase)), fwidth(fract(phase + 0.5)));
  float distance = 0.5 - abs(fract(phase) - 0.5);
  float line = 1.0 - smoothstep(width * 0.5 - size * 0.7, width * 0.5 + size * 0.7, distance);
  return mix(line, width, smoothstep(0.4, 0.9, size));
}

// The same if it is known how much of a line fits into one pixel
float draw(float phase, float width, float size) {
  float distance = 0.5 - abs(fract(phase) - 0.5);
  float line = 1.0 - smoothstep(width * 0.5 - size * 0.6, width * 0.5 + size * 0.6, distance);
  return mix(line, width, smoothstep(0.35, 0.8, size));
}

// A band of a rosette: curves around the middle that cross each other
float band(float radius, float angle, float middle, float height, float petals, float curves, float shift, float width, float pixel) {
  float t = (radius - middle) / height;
  if (abs(t) > 1.2) return 0.0;
  float inside = 1.0 - smoothstep(0.96, 1.0, abs(t));
  float wave = acos(clamp(t, -0.999, 0.999));
  float around = petals * angle + shift;
  float often = curves / (2.0 * PI);
  float size = pixel * often * length(vec2(petals / max(radius, 0.01), 1.0 / (height * sqrt(max(1.0 - t * t, 0.03)))));
  float a = draw((around + wave) * often, width, size);
  float b = draw((around - wave) * often, width, size);
  return max(a, b) * inside;
}

vec3 inkA(float lane) { return lane < 0.5 ? toLinear(vec3(0.00, 0.45, 0.95)) : lane < 1.5 ? toLinear(vec3(0.98, 0.56, 0.00)) : toLinear(vec3(0.55, 0.20, 0.95)); }
vec3 inkB(float lane) { return lane < 0.5 ? toLinear(vec3(0.00, 0.72, 0.62)) : lane < 1.5 ? toLinear(vec3(0.93, 0.18, 0.12)) : toLinear(vec3(0.98, 0.22, 0.52)); }
vec3 inkC(float lane) { return lane < 0.5 ? toLinear(vec3(0.03, 0.10, 0.33)) : lane < 1.5 ? toLinear(vec3(0.27, 0.07, 0.02)) : toLinear(vec3(0.13, 0.04, 0.29)); }

vec3 picture(vec2 uv, float lane, float scene, float zoom) {
  vec2 p = (uv - 0.5) * zoom + 0.5;
  vec2 cell = vec2((scene + clamp(p.x, 0.004, 0.996)) / 5.0, (2.0 - lane + 1.0 - clamp(p.y, 0.003, 0.997)) / 3.0);
  return textureGrad(uArt, cell, stepX / vec2(5.0, 3.0), stepY / vec2(5.0, 3.0)).rgb;
}

struct Note { vec3 color; float metal; float rough; float foil; };

// uv goes from the top left to the bottom right of one note. "printed" says how far the
// layers are: x words, y pictures, z voice, w captions. "alive" turns the engraving to colour.
Note drawNote(vec2 uv, float lane, float row, float topic, vec4 printed, float alive) {
  Note note;
  vec2 p = vec2(uv.x, uv.y * NOTE_HEIGHT);
  vec3 a = inkA(lane), b = inkB(lane), c = inkC(lane);
  float scene = mod(row, 5.0);
  float pixel = 0.6 * (length(stepX * vec2(1.0, NOTE_HEIGHT)) + length(stepY * vec2(1.0, NOTE_HEIGHT)));
  vec3 paper = vec3(0.93, 0.935, 0.935) * (0.985 + 0.03 * hash(floor(p * 420.0)));
  vec3 color = paper;

  // Inside the white edge
  vec2 edge = min(p - 0.035, vec2(0.965, NOTE_HEIGHT - 0.035) - p);
  float rim = min(edge.x, edge.y);
  float inner = smoothstep(0.0, 0.003, rim);

  // The colours of the ink run into each other over the sheet
  vec3 rainbow = mix(a, b, smoothstep(0.15, 0.85, uv.y + 0.18 * sin(uv.x * 5.0)));
  vec3 rainbow2 = mix(b, a, smoothstep(0.1, 0.9, uv.x + 0.2 * sin(uv.y * 4.0)));

  // Waves all over the note
  float phase = p.y * 46.0 + 2.6 * sin(p.x * 7.0 + lane * 2.0) + 1.1 * sin(p.x * 19.0 + p.y * 5.0);
  float waves = draw(phase, 0.20, pixel * 52.0);
  float phase2 = (p.x + p.y * 0.35) * 40.0 + 2.8 * sin(p.y * 6.0 + 1.0) + 1.3 * sin(p.y * 15.0 - p.x * 6.0);
  float waves2 = draw(phase2, 0.13, pixel * 48.0);
  color = mix(color, mix(paper, rainbow, 0.80), waves * inner * topic);
  color = mix(color, mix(paper, rainbow2, 0.80), waves2 * inner * topic);

  // The rosette. Its numbers come from the topic
  vec2 q = p - vec2(0.5, 0.82);
  float radius = length(q), angle = atan(q.y, q.x);
  float spin = uTime * 0.05;
  float swell = uMorph;
  float r1 = band(radius, angle, 0.375, 0.058 * swell + 0.001, 10.0 + uSeed.x, 8.0, spin * 3.0, 0.32, pixel);
  float r2 = band(radius, angle, 0.265, 0.085 * swell + 0.001, 5.0 + uSeed.y, 14.0, -spin * 4.0, 0.36, pixel);
  float r3 = band(radius, angle, 0.150, 0.085 * swell + 0.001, 3.0 + uSeed.z, 16.0, spin * 5.0, 0.38, pixel);
  float r4 = band(radius, angle, 0.055, 0.048 * swell + 0.001, 6.0 + uSeed.w, 6.0, -spin * 6.0, 0.36, pixel);
  float disc = 1.0 - smoothstep(0.425, 0.44, radius);
  color = mix(color, paper, disc * 0.82 * topic);
  color = mix(color, mix(a, b, smoothstep(0.30, 0.44, radius)), r1 * topic);
  color = mix(color, mix(b, c, 0.25), r2 * topic);
  color = mix(color, mix(a, c, 0.15), r3 * topic);
  color = mix(color, c, r4 * topic);

  // Words
  vec4 text = textureGrad(uText, vec2((lane + uv.x) / 3.0, 1.0 - uv.y), stepX / vec2(3.0, 1.0), stepY / vec2(3.0, 1.0));
  float title = mix(text.r, text.g, printed.x);
  float fill = 0.90 + 0.10 * weave((p.y + p.x * 0.4) * 85.0, 0.5);
  color = mix(color, c, max(title * fill, text.b) * topic);
  vec3 line = textureGrad(uLines, vec2((scene + uv.x) / 5.0, (2.0 - lane + 1.0 - uv.y) / 3.0), stepX / vec2(5.0, 3.0), stepY / vec2(5.0, 3.0)).rgb;
  float words = line.r;
  float behind = (1.0 - smoothstep(0.42, 0.62, abs(p.y - 0.82))) * inner * printed.x * (1.0 - printed.y);
  color = mix(color, mix(paper, a, 0.05), behind * 0.80);
  color = mix(color, c, words * printed.x * (1.0 - printed.y));

  // The picture, engraved: lines that follow the shapes and swell in the shadows
  if (printed.y > 0.001) {
    float zoom = 0.97 - 0.05 * sin(uTime * 0.35 + row * 1.7 + lane) * alive;
    vec3 photo = picture(uv, lane, scene, zoom);
    float light = dot(photo, vec3(0.30, 0.55, 0.15));
    light = clamp((light - 0.07) * 1.34, 0.0, 1.0);
    float dark = 1.0 - pow(light, 0.80);
    float follow = p.y * 74.0 + p.x * 16.0 + light * 3.4 + 1.2 * sin(p.x * 8.0 + p.y * 3.0);
    float cross = p.x * 66.0 - p.y * 40.0 - light * 2.6;
    float etched = weave(follow, clamp(dark * 1.02, 0.04, 0.97));
    etched = max(etched, weave(cross, clamp((dark - 0.52) * 1.15, 0.0, 0.85)) * step(0.52, dark));
    vec3 tone = mix(c, mix(c, rainbow, 0.55), smoothstep(0.15, 0.8, light));
    vec3 engraved = mix(mix(paper, a, 0.10), tone, etched);
    float window = smoothstep(0.0, 0.003, rim);
    vec3 full = toLinear(photo) * 1.04;
    // Colour arrives along the engraved lines first
    float arrive = smoothstep(0.0, 1.0, alive * 1.6 - (1.0 - etched) * 0.6);
    color = mix(color, mix(engraved, full, arrive), window * printed.y);
  }

  // The voice: the loudness of the spoken words, as a woven band
  float shown = printed.z * (1.0 - alive);
  if (shown > 0.001) {
    float loud = texture2D(uVoice, vec2(fract(clamp(uv.x, 0.06, 0.94) * 0.2 + scene * 0.2), (lane + 0.5) / 3.0)).r;
    float height = 0.018 + 0.21 * loud * (1.0 + 0.35 * uPlaying);
    float t = (p.y - 0.82) / height;
    float inside = (1.0 - smoothstep(0.96, 1.0, abs(t))) * smoothstep(0.0, 0.003, rim);
    float plate = (1.0 - smoothstep(0.285, 0.30, abs(p.y - 0.82))) * smoothstep(0.0, 0.003, rim);
    color = mix(color, mix(paper, a, 0.16), plate * 0.95 * shown);
    float strings = max(weave(t * 4.0 + sin(p.x * 60.0 + uTime * 2.0) * 0.18, 0.40), weave(p.x * 52.0, 0.34));
    vec3 voice = mix(b, a, smoothstep(0.0, 1.0, abs(t)));
    color = mix(color, voice, inside * strings * shown);
    color = mix(color, c, (1.0 - smoothstep(0.0, 0.006, abs(p.y - 0.82))) * shown * plate);
  }

  // A strip of foil
  float strip = smoothstep(0.0, 0.002, 0.034 - abs(p.x - 0.868)) * inner * topic * (1.0 - alive);
  vec2 cell = vec2((p.x - 0.868) / 0.068, fract(p.y / 0.068) - 0.5);
  float play = step(-0.17, cell.x) * step(abs(cell.y), (0.22 - cell.x) * 0.62);
  color = mix(color, vec3(0.80), strip);

  // The caption of the scene
  if (printed.w > 0.001) {
    vec2 box = vec2((uv.x - 0.06) / 0.88, (p.y - 1.02) / 0.40);
    if (box.x > 0.0 && box.x < 1.0 && box.y > 0.0 && box.y < 1.0) {
      vec4 caption = textureGrad(uCaptions, vec2((scene + box.x) / 5.0, (2.0 - lane + 1.0 - box.y) / 3.0), stepX * vec2(0.227, 1.48), stepY * vec2(0.227, 1.48));
      color = mix(color, toLinear(caption.rgb / max(caption.a, 0.001)), caption.a * printed.w);
      strip *= 1.0 - caption.a * printed.w;
    }
  }

  // The number is on every layer
  color = mix(color, paper, line.b * topic * printed.y * (1.0 - alive));
  color = mix(color, c, line.g * topic * (1.0 - alive));

  note.color = color;
  note.foil = strip * (0.55 + 0.45 * play);
  note.metal = strip;
  note.rough = mix(0.82 - 0.22 * alive * printed.y, 0.16, strip);
  return note;
}

vec3 spectrum(float t) { return clamp(0.5 + 0.5 * cos(6.28318 * (t + vec3(0.0, 0.33, 0.67))), 0.0, 1.0); }
`;
