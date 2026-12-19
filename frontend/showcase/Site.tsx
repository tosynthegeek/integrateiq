import "../src/style.css";
import "./style.css";
import { LayoutGrid, X } from "lucide-react";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";

export const repository = "https://github.com/tosynthegeek/integrateiq";
export const files = `${repository}/blob/main`;
export const guideUrl = (name: string) => `${files}/docs/${name}.md`;

const pages = {
  index: "Home",
  platform: "Platform",
  demo: "Demo",
  dashboard: "Dashboard",
  architecture: "Architecture",
  benchmarks: "Benchmarks",
  docs: "Docs",
};
const entries = Object.entries(pages);
type Page = keyof typeof pages;

function Key({ number }: { number: number }) {
  return (
    <span className="shortcut" aria-hidden="true">
      [{number}]
    </span>
  );
}

function Site({ current, children }: { current: Page; children: ReactNode }) {
  const [open, toggle] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const [light, setLight] = useState(() => {
    try {
      return localStorage.getItem("integrateiq-theme") === "light";
    } catch {
      return false;
    }
  });

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (
        event.altKey ||
        event.ctrlKey ||
        event.metaKey ||
        event.repeat ||
        event.defaultPrevented ||
        document.querySelector("dialog[open]") ||
        (event.target instanceof HTMLElement &&
          (event.target.isContentEditable || event.target.matches("input, select, textarea")))
      )
        return;
      if (event.key === "Escape" && open) {
        toggle(false);
        trigger.current?.focus();
      }
      if (/^[0-9]$/.test(event.key)) {
        document.querySelector<HTMLElement>(`[aria-keyshortcuts="${event.key}"]`)?.click();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  function switchTheme() {
    setLight(!light);
    try {
      localStorage.setItem("integrateiq-theme", light ? "dark" : "light");
    } catch {
      // The control still works in browsers with storage disabled.
    }
  }

  return (
    <div className="site" data-theme={light ? "light" : "dark"} data-page={current}>
      <a className="skip" href="#content">
        Skip to content
      </a>
      <header className="mast">
        <a className="wordmark" href="./" aria-label="IntegrateIQ home">
          IntegrateIQ
        </a>
        <button
          ref={trigger}
          className="menu"
          type="button"
          aria-expanded={open}
          aria-controls="pages"
          aria-label="Menu"
          onClick={() => toggle(!open)}
        >
          <span>
            <Key number={entries.findIndex(([id]) => id === current) + 1} />
            {pages[current]}
          </span>
          {open ? <X size={18} /> : <LayoutGrid size={18} />}
        </button>
        <nav id="pages" aria-label="Site" className={open ? "expanded" : ""}>
          {entries.map(([id, name], i) => (
            <a
              key={id}
              href={id === "index" ? "./" : `./${id}.html`}
              aria-keyshortcuts={String(i + 1)}
              aria-current={current === id ? "page" : undefined}
            >
              <Key number={i + 1} />
              {name}
            </a>
          ))}
        </nav>
        <a className="source" href={repository} aria-keyshortcuts="8">
          <Key number={8} />
          GitHub
        </a>
      </header>
      <main id="content" className="frame">
        {children}
      </main>
      <footer>
        <a className="utility" href={guideUrl("development")} aria-keyshortcuts="9">
          <Key number={9} />
          Run locally
        </a>
        <button className="utility" type="button" onClick={switchTheme} aria-keyshortcuts="0">
          <Key number={0} />
          {light ? "Dark mode" : "Light mode"}
        </button>
      </footer>
    </div>
  );
}

export function mount(page: Page, content: ReactNode) {
  // Keep links shared before the showcase was split into pages.
  if (page === "index") {
    const redirect = () => {
      const legacy = location.hash.slice(1);
      if (legacy !== "index" && Object.hasOwn(pages, legacy)) location.replace(`./${legacy}.html`);
    };
    window.addEventListener("hashchange", redirect);
    redirect();
  }
  const root = document.getElementById("root");
  if (root) createRoot(root).render(<Site current={page}>{content}</Site>);
}
