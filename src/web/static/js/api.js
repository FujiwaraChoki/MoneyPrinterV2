// Talks to the server: requests, the login and the live list of jobs.

let token = "";
const jobListeners = new Set();
const finishListeners = new Set();
const connectionListeners = new Set();
let source = null;
let offlineTimer = 0;

// hosted: what the server tells about itself if it is the hosted version, otherwise null
export const state = { jobs: [], hasJobs: false, isOnline: true, needsLogin: false, hosted: null };

class ApiError extends Error {
  constructor(message, status, code) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

export async function loadSession() {
  const session = await request("/api/session", {});
  token = session.token;
  state.needsLogin = session.needs_login;
  state.hosted = session.hosted;
  return session;
}

async function request(path, { method = "GET", body } = {}) {
  let response;
  try {
    response = await fetch(path, {
      method,
      headers: method === "GET" ? {} : { "Content-Type": "application/json", "X-MPV2-Token": token },
      body: method === "GET" ? undefined : JSON.stringify(body ?? {}),
    });
  } catch {
    throw new ApiError(state.hosted
      ? "The server does not answer. Are you online?"
      : "The dashboard does not answer. Is it still running in the terminal?", 0, "offline");
  }

  let data = null;
  try {
    data = await response.json();
  } catch {
    // Explained below by the status
  }
  if (!response.ok) {
    throw new ApiError(data?.error || `The server answered with an error (${response.status}).`, response.status, data?.code || "");
  }
  return data;
}

export async function api(path, options = {}) {
  try {
    return await request(path, options);
  } catch (error) {
    if (error.code === "login") {
      error.isHandled = true;
      window.dispatchEvent(new CustomEvent("mpv2-login"));
    }
    if (error.code === "token") {
      // The server was restarted while this page stayed open
      const session = await loadSession();
      if (session.is_logged_in) return request(path, options);
      error.isHandled = true;
      window.dispatchEvent(new CustomEvent("mpv2-login"));
    }
    throw error;
  }
}

/** For signing up and logging in to the hosted version, where nobody has a token yet. */
export const publicRequest = (path, body) => request(path, { method: "POST", body });

export async function login(password) {
  token = (await request("/api/login", { method: "POST", body: { password } })).token;
}

const isActive = (job) => ["queued", "running", "cancelling"].includes(job.status);
export const activeJobs = () => state.jobs.filter(isActive).reverse();

/** Calls a function with every change of the jobs, until the signal is aborted. */
export function onJobs(listener, signal) {
  jobListeners.add(listener);
  signal?.addEventListener("abort", () => jobListeners.delete(listener));
  if (state.hasJobs) listener(state.jobs);
}

/** Calls a function once for every job that ends while the page is open. */
export function onFinished(listener, signal) {
  finishListeners.add(listener);
  signal?.addEventListener("abort", () => finishListeners.delete(listener));
}

export function onConnection(listener) {
  connectionListeners.add(listener);
}

function setOnline(isOnline) {
  if (state.isOnline === isOnline) return;
  state.isOnline = isOnline;
  for (const listener of connectionListeners) listener(isOnline);
}

export function connect() {
  disconnect();
  source = new EventSource("/api/events");
  source.addEventListener("open", () => {
    clearTimeout(offlineTimer);
    offlineTimer = 0;
    setOnline(true);
  });
  source.addEventListener("jobs", (event) => {
    const before = new Map(state.jobs.map((job) => [job.id, job]));
    state.jobs = JSON.parse(event.data);
    // Short jobs can start and end between two updates. The first update is history.
    const finished = state.jobs.filter((job) => !isActive(job)
      && (before.has(job.id) ? isActive(before.get(job.id)) : state.hasJobs));
    state.hasJobs = true;
    for (const listener of [...jobListeners]) listener(state.jobs);
    for (const job of finished) for (const listener of [...finishListeners]) listener(job);
  });
  source.addEventListener("error", () => {
    offlineTimer ||= setTimeout(() => setOnline(false), 2500);
    // Browsers give up after some errors, for example when the server was not reachable
    if (source?.readyState === EventSource.CLOSED) setTimeout(() => { if (!document.hidden && source) connect(); }, 3000);
  });
}

export function disconnect() {
  source?.close();
  source = null;
}

// Browsers only allow six connections to one server, so hidden tabs give theirs back.
document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    disconnect();
  } else if (state.hasJobs) {
    connect();
  }
});
