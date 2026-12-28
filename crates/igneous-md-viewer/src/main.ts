import type { ClientMsg } from "../../igneous-md-protocol/bindings/ClientMsg";
import type { ServerMsg } from "../../igneous-md-protocol/bindings/ServerMsg";

window.MathJax = {
  options: {
    skipHtmlTags: ["script", "noscript", "style", "textarea"],
  },
  tex: {
    inlineMath: [["$", "$"]],
    displayMath: [["$$", "$$"]],
  },
  startup: {
    ready() {
      // BUG: seems to fail on very large documents, try making this async
      MathJax.startup!.defaultReady!();
      processMathCodeElements();
      MathJax.typeset!();
    },
  },
};

/** Wrap raw `code.language-math` elements in `<span>` with the correct delimiters. */
function processMathCodeElements(): void {
  document.querySelectorAll<HTMLElement>("code.language-math").forEach((el) => {
    const isDisplay = el.classList.contains("math-display");
    const wrapper = document.createElement("span");
    wrapper.textContent = isDisplay
      ? "$$" + el.textContent + "$$"
      : "$" + el.textContent + "$";
    el.replaceWith(wrapper);
  });
}

// State
let lastKey = "";

const styleSheet = document.getElementById("md-style") as HTMLStyleElement;
let helpBox: HTMLDivElement | null = null;

const url = new URL(window.location.href);
const params = new URLSearchParams(url.search);
const exportPath: string | null = params.get("export");

let exportStarted = false;
let contentReady = false;
let cssReady = false;

// WebSocket

const ws = new WebSocket(
  `ws://${window.location.host}/ws/?md_path=${encodeURIComponent(params.get("path") ?? "")}&update_rate=${params.get("update_rate")}`,
);

/** Send a typed client message over the WebSocket. */
function send(msg: ClientMsg): void {
  ws.send(JSON.stringify(msg));
}

// Message handling
function maybeStartExport(): void {
  if (!exportPath || exportStarted || !contentReady || !cssReady) return;

  exportStarted = true;

  // Give MathJax a chance to finish typesetting before printing
  MathJax.typesetPromise!().then(() => {
    window.webkit.messageHandlers.exportPDF.postMessage(exportPath!);
  });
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
      maybeStartExport();
      break;

    case "HtmlUpdate":
      document.querySelector(".markdown-body")!.innerHTML = data.c.html;

      console.log("Markdown updated");
      hljs.configure({
        cssSelector: 'code[class*="language-"]',
      });
      hljs.highlightAll();

      processMathCodeElements();
      MathJax.typeset!();
      contentReady = true;
      maybeStartExport();
      break;

    // case "Exit":
    //     window.webkit.messageHandlers.exit.postMessage("");
    //     break;

    default:
      console.warn("Unknown message type:", (data as { t: string }).t);
      break;
  }
};

ws.onopen = () => {
  send({ t: "ChangeCss", c: { index: 0, relative: true } });
};

type KeyBind = Readonly<{
  description: string;
  action: () => void;
}>;

const key_binds = Object.freeze({
  c: {
    description: "Next theme",
    action: () => send({ t: "ChangeCss", c: { index: 1, relative: true } }),
  },
  C: {
    description: "Previous theme",
    action: () => send({ t: "ChangeCss", c: { index: -1, relative: true } }),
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
    action: () => window.scrollBy({ top: 150, behavior: "smooth" }),
  },
  k: {
    description: "Scroll up",
    action: () => window.scrollBy({ top: -150, behavior: "smooth" }),
  },
  g: {
    description: "Go to top (gg)",
    action: () => {
      if (lastKey === "g") {
        window.scrollTo({ top: 0, behavior: "smooth" });
        lastKey = "";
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

      Object.entries(key_binds)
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

function isKeyBind(key: string): key is keyof typeof key_binds {
  return Object.hasOwn(key_binds, key);
}

document.addEventListener("keydown", (event: KeyboardEvent) => {
  if (helpBox) {
    helpBox.remove();
    helpBox = null;
    return;
  }

  if (isKeyBind(event.key)) key_binds[event.key].action();

  lastKey = event.key;
});

// Internal link handling (called from onclick attributes in rendered HTML)
// eslint-disable-next-line @typescript-eslint/no-unused-vars
function handle_redirect(href: string): boolean {
  send({ t: "Redirect", c: { path: href } });
  window.scrollTo(0, 0);
  return false;
}
