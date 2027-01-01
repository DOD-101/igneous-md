import type { ClientMsg } from "../../igneous-md-protocol/bindings/ClientMsg";
import type { ServerMsg } from "../../igneous-md-protocol/bindings/ServerMsg";

// Types
type KeyBind = Readonly<{
  description: string;
  action: () => void;
}>;
type ScrollKey = "j" | "k";

// State
const SPEED = 900; // pixels per second
let lastKey: string | null = "";
let last: DOMHighResTimeStamp | null = null;
const held = new Set<ScrollKey>();

const styleSheet = document.getElementById("md-style") as HTMLStyleElement;
let helpBox: HTMLDivElement | null = null;

const url = new URL(window.location.href);
const params = new URLSearchParams(url.search);
const exportPath: string | null = params.get("export");

let exportStarted = false;
let contentReady = false;
let cssReady = false;
let changed = false;
let lastExportRequest: number | null = null;

const EXPORT_COOLDOWN_MS = 1_000;

window.MathJax = {
  options: {
    skipHtmlTags: ["script", "noscript", "style", "textarea"],
    menuOptions: {
      settings: {
        speech: false,
        braille: false,
      },
    },
  },
  tex: {
    inlineMath: [["$", "$"]],
    displayMath: [["$$", "$$"]],
  },
  startup: {
    ready() {
      MathJax.startup!.defaultReady!();
      processMathCodeElements();
    },
  },
};

/** Wrap raw `code.language-math` elements in `<span>` with the correct delimiters. */
function processMathCodeElements(): void {
  document.querySelectorAll<HTMLElement>("code.language-math").forEach((el) => {
    const isDisplay = el.classList.contains("math-display");
    const wrapper = document.createElement("span");
    wrapper.textContent = isDisplay
      ? `$$${el.textContent}$$`
      : `$${el.textContent}$`;
    el.replaceWith(wrapper);
  });
}

// WebSocket
const ws = new WebSocket(
  `ws://${window.location.host}/ws/?md_path=${encodeURIComponent(params.get("path") ?? "")}&update_rate=${params.get("update_rate")}`,
);

/** Send a typed client message over the WebSocket. */
function send(msg: ClientMsg): void {
  ws.send(JSON.stringify(msg));
}

// Message handling
/** Typeset the current content if a new message arrived since the last pass. */
async function typeset(): Promise<void> {
  if (!changed) return;
  changed = false;

  await Promise.race([
    new Promise((_, reject) => {
      setTimeout(() => reject(new Error("Failed to typset after 5s.")), 5_000);
    }),
    MathJax.typesetPromise!(),
  ]);
  console.log("Typesetting finished.");
}

/** Actually export the current page to PDF at `path`. */
function startExport(path: string): void {
  window.webkit.messageHandlers.exportPDF.postMessage(path);
}

function maybeStartExport(): void {
  if (!exportPath || exportStarted || !contentReady || !cssReady) return;

  exportStarted = true;
  startExport(exportPath);
}

function requestExport(): void {
  if (!contentReady || !cssReady) return;

  const now = performance.now();
  if (lastExportRequest !== null && now - lastExportRequest < EXPORT_COOLDOWN_MS) return;
  lastExportRequest = now;

  window.webkit.messageHandlers.requestExport.postMessage();
}

ws.onmessage = (event: MessageEvent) => {
  let data: ServerMsg;
  try {
    data = JSON.parse(event.data) as ServerMsg;
  } catch (error) {
    console.error("Failed to parse ServerMsg:", error);
    return;
  }

  switch (data.t) {
    case "CssUpdate":
      styleSheet.textContent = data.c.css;
      cssReady = true;
      break;

    case "HtmlUpdate":
      document.querySelector(".markdown-body")!.innerHTML = data.c.html;

      console.log("Markdown updated");
      hljs.configure({
        cssSelector: 'code[class*="language-"]',
      });
      hljs.highlightAll();

      processMathCodeElements();
      contentReady = true;
      break;

    default:
      console.warn("Unknown message type:", data.t);
      return;
  }
  changed = true;
  typeset()
    .catch((error) => console.error(error))
    .finally(maybeStartExport);
};

ws.onopen = () => {
  send({ t: "ChangeCss", c: { index: 0, relative: true } });
};

const keyBinds = Object.freeze({
  c: {
    description: "Next theme",
    action: () => send({ t: "ChangeCss", c: { index: 1, relative: true } }),
  },
  C: {
    description: "Previous theme",
    action: () => send({ t: "ChangeCss", c: { index: -1, relative: true } }),
  },
  e: {
    description: "Export to PDF",
    action: () => requestExport(),
  },
  r: {
    description: "Default page",
    action: () => {
      send({ t: "RedirectDefault" });
      window.scrollTo(0, 0);
    },
  },
  j: {
    description: "Scroll down",
    action: () => startScroll("j"),
  },
  k: {
    description: "Scroll up",
    action: () => startScroll("k"),
  },
  g: {
    description: "Go to top (gg)",
    action: () => {
      if (lastKey === "g") {
        window.scrollTo({ top: 0, behavior: "smooth" });
        lastKey = null;
      }
    },
  },
  G: {
    description: "Go to bottom",
    action: () =>
      window.scrollTo({
        top: document.body.scrollHeight,
        behavior: "smooth",
      }),
  },

  "?": {
    description: "Help",
    action: () => {
      const { background, color } = getComputedStyle(
        document.querySelector(".markdown-body")!,
      );
      helpBox = document.createElement("div");

      Object.entries(keyBinds)
        .map(([key, bind]) => {
          const entry = document.createElement("p");
          entry.innerHTML = `<strong>${key}</strong>: ${bind.description}`;
          Object.assign(entry.style, {
            margin: 0,
          });
          return entry;
        })
        .forEach((elem) => helpBox?.appendChild(elem));

      Object.assign(helpBox.style, {
        position: "fixed",
        right: "1rem",
        bottom: "1rem",
        zIndex: "9999",
        padding: "0.1rem 1rem",
        whiteSpace: "pre",
        fontFamily: "monospace",
        borderRadius: "6px",
        background,
        color,
      });

      document.body.append(helpBox);
    },
  },
}) satisfies Record<string, KeyBind>;

function isKeyBind(key: string): key is keyof typeof keyBinds {
  return Object.hasOwn(keyBinds, key);
}

function startScroll(key: ScrollKey): void {
  const idle = held.size === 0;
  held.add(key);

  if (idle) {
    last = null;
    requestAnimationFrame(step);
  }
}

/** Scroll step, runs once per frame while j or k is held */
function step(now: DOMHighResTimeStamp): void {
  if (held.size === 0) return;

  const dt = last === null ? 1 / 60 : (now - last) / 1000;
  last = now;

  const dir = Number(held.has("j")) - Number(held.has("k"));
  window.scrollBy({ top: dir * SPEED * dt, behavior: "instant" });

  requestAnimationFrame(step);
}

document.addEventListener("keydown", (event: KeyboardEvent) => {
  if (helpBox) {
    helpBox.remove();
    helpBox = null;
    return;
  }
  if (event.ctrlKey || event.metaKey || event.altKey || event.repeat) return;
  if (isKeyBind(event.key)) keyBinds[event.key].action();

  lastKey = event.key;
});

window.addEventListener("keyup", (event) => {
  // lowercase so releasing after pressing Shift still stops the scroll
  const key = event.key.toLowerCase();
  if (key === "j" || key === "k") held.delete(key);
});
window.addEventListener("blur", () => held.clear());

// eslint-disable-next-line @typescript-eslint/no-unused-vars
window.handle_redirect = function (href: string): boolean {
  send({ t: "Redirect", c: { path: href } });
  window.scrollTo(0, 0);
  return false;
};

// eslint-disable-next-line @typescript-eslint/no-unused-vars
window.handle_export = function (path: string): void {
  startExport(path);
};
