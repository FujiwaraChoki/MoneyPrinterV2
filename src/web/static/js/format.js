// Turns data into words. Times use 24 hours everywhere, like the schedules.

export const STAGES = {
  topic: "Topic", script: "Script", images: "Images", voice: "Voice", captions: "Captions", render: "Render",
};

export const VISIBILITIES = [
  { value: "unlisted", label: "Unlisted", help: "Only people with the link can watch it." },
  { value: "private", label: "Private", help: "Only you can watch it." },
  { value: "public", label: "Public", help: "Everybody can find and watch it." },
];

export const PLATFORMS = { youtube: "YouTube", twitter: "X" };

const clock = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const day = new Intl.DateTimeFormat(undefined, { weekday: "short", day: "numeric", month: "short" });

function toDate(value) {
  const date = typeof value === "number" ? new Date(value * 1000) : new Date(value);
  return value && !Number.isNaN(date.getTime()) ? date : null;
}

function dayDistance(date, now) {
  const start = (value) => new Date(value.getFullYear(), value.getMonth(), value.getDate());
  return Math.round((start(date) - start(now)) / 86400000);
}

/** "Today, 14:05", "Yesterday, 09:12" or "Mon, 3 Mar, 18:00" */
export function when(value) {
  const date = toDate(value);
  if (!date) return "";
  const distance = dayDistance(date, new Date());
  const name = { "-1": "Yesterday", 0: "Today", 1: "Tomorrow" }[distance] || day.format(date);
  return `${name}, ${clock.format(date)}`;
}

/** "in 2 h 10 min" */
export function until(value) {
  const date = toDate(value);
  if (!date) return "";
  const minutes = Math.max(0, Math.round((date - Date.now()) / 60000));
  if (minutes < 1) return "now";
  if (minutes < 60) return `in ${minutes} min`;
  const rest = minutes % 60;
  return `in ${Math.floor(minutes / 60)} h${rest ? ` ${rest} min` : ""}`;
}

/** "0:42" */
export function duration(seconds) {
  const total = Math.max(0, Math.round(seconds));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

export function plural(count, one, many) {
  return `${count} ${count === 1 ? one : many}`;
}

const LINK = /https?:\/\/[!-~]+|(?<![\w@.-])(?:[a-z0-9-]+\.)+[a-z]{2,}(?:\/[!-~]*)?/gi;

/** Counts like X does, the same way as get_tweet_length() in classes/Twitter.py. */
export function postLength(text) {
  const weigh = (part) => [...part].reduce((sum, character) => {
    const code = character.codePointAt(0);
    const isLight = code <= 4351 || (code >= 8192 && code <= 8205) || (code >= 8208 && code <= 8223) || (code >= 8242 && code <= 8247);
    return sum + (isLight ? 1 : 2);
  }, 0);

  let length = 0;
  let position = 0;
  for (const match of text.matchAll(LINK)) {
    const url = match[0].replace(/[.,!?;:'")\]}]+$/, "");
    length += weigh(text.slice(position, match.index));
    length += url.toLowerCase().startsWith("http") ? 23 : Math.max(23, weigh(url));
    position = match.index + url.length;
  }
  return length + weigh(text.slice(position));
}

export const THEMES = { system: "System", light: "Light", dark: "Dark" };

export function getTheme() {
  return document.documentElement.dataset.theme || "system";
}

export function setTheme(name) {
  if (name === "system") delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = name;
  try {
    localStorage.setItem("mpv2-theme", name);
  } catch {
    // Only lasts until the page is reloaded then
  }
  window.dispatchEvent(new CustomEvent("mpv2-theme"));
}
