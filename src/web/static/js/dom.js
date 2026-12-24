// Builds the page. Texts always end up as text nodes: a script or title written by a
// language model can contain anything, and none of it is ever parsed as HTML.

const SVG_NAMESPACE = "http://www.w3.org/2000/svg";

const ICONS = {
  brand: "M4 7h16M7 11h10v8a2 2 0 0 1-2 2H9a2 2 0 0 1-2-2z",
  home: "M4 11l8-6.500 8 6.500V18a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2z",
  create: "M12 5v14M5 12h14",
  posts: "M20 12a7.500 7.500 0 0 1-11 6.600L4 20l1.400-4.500A7.500 7.500 0 1 1 20 12z",
  accounts: "M12 11.500a3.500 3.500 0 1 0 0-7 3.500 3.500 0 0 0 0 7zM5 20c.6-3.300 3.400-5 7-5s6.400 1.700 7 5",
  schedules: "M12 20a8 8 0 1 0 0-16 8 8 0 0 0 0 16zM12 8v4.300l2.800 1.600",
  settings: "M4 8h8M17 8h3M4 16h3M12 16h8M14.500 10.500a2.500 2.500 0 1 0 0-5 2.500 2.500 0 0 0 0 5zM9.500 18.500a2.500 2.500 0 1 0 0-5 2.500 2.500 0 0 0 0 5z",
  back: "M14 6l-6 6 6 6",
  external: "M8 16L17 7M9.500 7H17v7.500",
  close: "M7 7l10 10M17 7L7 17",
  logout: "M10 5H7a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h3M15 8l4 4-4 4M19 12h-9",
  check: "M5.500 12.500l4.200 4.200L18.500 8",
  warning: "M12 8v4.800M12 16v.1M12 20.500a8.500 8.500 0 1 0 0-17 8.500 8.500 0 0 0 0 17z",
  sun: "M12 15.500a3.500 3.500 0 1 0 0-7 3.500 3.500 0 0 0 0 7zM12 3.500v2M12 18.500v2M3.500 12h2M18.500 12h2M6 6l1.400 1.400M16.600 16.600L18 18M18 6l-1.400 1.400M7.400 16.600L6 18",
  moon: "M19 14.500A7.500 7.500 0 0 1 9.500 5a7.500 7.500 0 1 0 9.500 9.500z",
  system: "M12 20a8 8 0 1 0 0-16 8 8 0 0 0 0 16zM12 4v16M12 8h6.500M12 12h8M12 16h6.500",
};
// Drawn as a shape and not as a line
const SOLID_ICONS = {
  chatgpt: "M22.2819 9.8211a5.9847 5.9847 0 0 0-.5157-4.9108 6.0462 6.0462 0 0 0-6.5098-2.9A6.0651 6.0651 0 0 0 4.9807 4.1818a5.9847 5.9847 0 0 0-3.9977 2.9 6.0462 6.0462 0 0 0 .7427 7.0966 5.98 5.98 0 0 0 .511 4.9107 6.051 6.051 0 0 0 6.5146 2.9001A5.9847 5.9847 0 0 0 13.2599 24a6.0557 6.0557 0 0 0 5.7718-4.2058 5.9894 5.9894 0 0 0 3.9977-2.9001 6.0557 6.0557 0 0 0-.7475-7.0729zm-9.022 12.6081a4.4755 4.4755 0 0 1-2.8764-1.0408l.1419-.0804 4.7783-2.7582a.7948.7948 0 0 0 .3927-.6813v-6.7369l2.02 1.1686a.071.071 0 0 1 .038.052v5.5826a4.504 4.504 0 0 1-4.4945 4.4944zm-9.6607-4.1254a4.4708 4.4708 0 0 1-.5346-3.0137l.142.0852 4.783 2.7582a.7712.7712 0 0 0 .7806 0l5.8428-3.3685v2.3324a.0804.0804 0 0 1-.0332.0615L9.74 19.9502a4.4992 4.4992 0 0 1-6.1408-1.6464zM2.3408 7.8956a4.485 4.485 0 0 1 2.3655-1.9728V11.6a.7664.7664 0 0 0 .3879.6765l5.8144 3.3543-2.0201 1.1685a.0757.0757 0 0 1-.071 0l-4.8303-2.7865A4.504 4.504 0 0 1 2.3408 7.872zm16.5963 3.8558L13.1038 8.364 15.1192 7.2a.0757.0757 0 0 1 .071 0l4.8303 2.7913a4.4944 4.4944 0 0 1-.6765 8.1042v-5.6772a.79.79 0 0 0-.407-.667zm2.0107-3.0231l-.142-.0852-4.7735-2.7818a.7759.7759 0 0 0-.7854 0L9.409 9.2297V6.8974a.0662.0662 0 0 1 .0284-.0615l4.8303-2.7866a4.4992 4.4992 0 0 1 6.6802 4.66zM8.3065 12.863l-2.02-1.1638a.0804.0804 0 0 1-.038-.0567V6.0742a4.4992 4.4992 0 0 1 7.3757-3.4537l-.142.0805L8.704 5.459a.7948.7948 0 0 0-.3927.6813zm1.0976-2.3654l2.602-1.4998 2.6069 1.4998v2.9994l-2.5974 1.4997-2.6067-1.4997Z",
};

/**
 * Creates an element.
 * @param {string} tag The tag name
 * @param {object} props Attributes. Functions named on* become listeners, style takes an object.
 * @param {...any} children Elements, texts, arrays of them, or null and false for nothing
 */
export function h(tag, props = {}, ...children) {
  const element = document.createElement(tag);

  for (const [name, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (name.startsWith("on") && typeof value === "function") {
      element.addEventListener(name.slice(2).toLowerCase(), value);
    } else if (name === "style") {
      for (const [property, setting] of Object.entries(value)) element.style.setProperty(property, setting);
    } else if (name === "dataset") {
      Object.assign(element.dataset, value);
    } else if (["value", "checked", "disabled", "readOnly", "indeterminate"].includes(name)) {
      element[name] = value;
    } else {
      element.setAttribute(name === "class" ? "class" : name, value === true ? "" : String(value));
    }
  }

  append(element, children);
  // Options have to exist before one of them can be selected
  if (tag === "select" && props && props.value !== undefined && props.value !== null) element.value = props.value;
  return element;
}

function append(element, children) {
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false || child === true) continue;
    element.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
}

/** Replaces everything inside an element. */
export function fill(element, ...children) {
  element.replaceChildren();
  append(element, children);
  return element;
}

/**
 * Shows new content, but keeps the elements that did not change. Progress arrives several
 * times per second, and a button that is replaced meanwhile loses the click and the focus.
 * Elements with different data-key are never reused for each other, because their
 * listeners belong to something else.
 */
export function update(element, ...children) {
  const next = document.createElement(element.tagName);
  append(next, children);
  morphChildren(element, next);
}

function morphChildren(element, next) {
  const before = [...element.childNodes];
  const after = [...next.childNodes];
  after.forEach((node, index) => {
    if (index < before.length) morph(before[index], node);
    else element.append(node);
  });
  before.slice(after.length).forEach((node) => node.remove());
}

function morph(node, next) {
  if (node.nodeName !== next.nodeName || node.dataset?.key !== next.dataset?.key) {
    node.replaceWith(next);
    return;
  }
  if (node.nodeType === Node.TEXT_NODE) {
    if (node.data !== next.data) node.data = next.data;
    return;
  }
  for (const { name } of [...node.attributes]) if (!next.hasAttribute(name)) node.removeAttribute(name);
  for (const { name, value } of next.attributes) {
    if (node.getAttribute(name) === value) continue;
    // The content security policy forbids style attributes, but not setting properties
    if (name === "style") node.style.cssText = next.style.cssText;
    else node.setAttribute(name, value);
  }
  morphChildren(node, next);
}

export function icon(name) {
  const svg = document.createElementNS(SVG_NAMESPACE, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("class", SOLID_ICONS[name] ? "icon icon-solid" : "icon");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(SVG_NAMESPACE, "path");
  path.setAttribute("d", SOLID_ICONS[name] || ICONS[name]);
  svg.append(path);
  return svg;
}

export function button(label, props = {}, iconName = "") {
  const { kind = "plain", ...rest } = props;
  return h("button", { type: "button", ...rest, class: `button button-${kind} ${rest.class || ""}`.trim() },
    iconName && icon(iconName), h("span", {}, label));
}

export function link(label, href, kind = "plain", iconName = "") {
  return h("a", { href, class: `button button-${kind}` }, iconName && icon(iconName), h("span", {}, label));
}

/** A link to another website, which opens in a new tab. */
export function externalLink(label, href, kind = "plain", iconName = "external") {
  return h("a", { href, class: `button button-${kind}`, target: "_blank", rel: "noopener noreferrer" }, iconName && icon(iconName), h("span", {}, label));
}

let fieldCount = 0;

/**
 * Connects a control with its label and help text.
 * @param {string} label The label
 * @param {HTMLElement} control The input, select or textarea
 * @param {object} options help: a text or element below, counter: an element next to the label
 */
export function field(label, control, { help = "", counter = null, optional = false, isLabelHidden = false } = {}) {
  fieldCount += 1;
  control.id ||= `field-${fieldCount}`;
  const helpId = `${control.id}-help`;
  if (help) control.setAttribute("aria-describedby", helpId);

  return h("div", { class: "field" },
    h("div", { class: isLabelHidden ? "visually-hidden" : "field-head" },
      h("label", { for: control.id }, label, optional && h("span", { class: "optional" }, " optional")),
      counter),
    control,
    help && h("p", { class: "help", id: helpId }, help));
}

/** A row of choices of which exactly one is active. */
export function choices(legend, name, options, value, onChange, { isLegendHidden = false } = {}) {
  return h("fieldset", { class: "choices" },
    h("legend", { class: isLegendHidden ? "visually-hidden" : "" }, legend),
    h("div", { class: "choices-row" }, options.map((option) =>
      h("label", { class: "choice" },
        h("input", {
          type: "radio", name, value: option.value, checked: option.value === value,
          onchange: () => onChange(option.value),
        }),
        h("span", {}, option.label)))));
}

/** Shows a short message that disappears by itself. */
export function toast(message, kind = "info") {
  const element = h("div", { class: `toast toast-${kind}` },
    icon(kind === "error" ? "warning" : "check"), h("p", {}, message),
    h("button", { type: "button", class: "icon-button", "aria-label": "Dismiss", onclick: () => element.remove() }, icon("close")));
  const area = document.getElementById("toasts");
  // A dialog covers everything else, so messages have to move into it
  (document.querySelector("dialog[open]") || document.body).append(area);
  area.append(element);
  setTimeout(() => element.remove(), kind === "error" ? 12000 : 5000);
}

/**
 * Opens a dialog. The browser keeps the focus inside, Escape closes it, and the focus
 * returns to where it was.
 * @param {string} title The heading
 * @param {(close: Function) => any} build Creates the content
 */
export function openDialog(title, build, { isWide = false } = {}) {
  const dialog = h("dialog", { class: isWide ? "dialog dialog-wide" : "dialog", "aria-labelledby": "dialog-title" });
  const close = () => dialog.close();
  append(dialog, [
    h("header", { class: "dialog-head" },
      h("h2", { id: "dialog-title" }, title),
      h("button", { type: "button", class: "icon-button", "aria-label": "Close", onclick: close }, icon("close"))),
    build(close),
  ]);
  dialog.addEventListener("close", () => {
    document.body.append(document.getElementById("toasts"));
    dialog.remove();
  });
  document.body.append(dialog);
  dialog.showModal();
  // The first field, or else the first button below the text, which never does any harm
  dialog.querySelector(".dialog-body :is(input, select, textarea), .dialog-actions button")?.focus();
  return dialog;
}

/**
 * Asks before something that cannot be undone.
 * @returns {Promise<boolean>} Whether the user agreed
 */
export function confirm({ title, body, action, kind = "danger", cancel = "Cancel" }) {
  return new Promise((resolve) => {
    let answer = false;
    const dialog = openDialog(title, (close) => [
      h("div", { class: "dialog-body" }, body),
      h("footer", { class: "dialog-actions" },
        button(cancel, { onclick: close }),
        button(action, { kind, onclick: () => { answer = true; close(); } })),
    ]);
    dialog.addEventListener("close", () => resolve(answer));
  });
}

/** Disables a button while its action runs, and shows what went wrong. */
export async function busy(element, action) {
  if (element.getAttribute("aria-busy") === "true") return;
  element.setAttribute("aria-busy", "true");
  element.disabled = true;
  try {
    await action();
  } catch (error) {
    if (!error.isHandled) toast(error.message, "error");
  } finally {
    element.removeAttribute("aria-busy");
    element.disabled = false;
  }
}
