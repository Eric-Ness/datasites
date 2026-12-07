// The keys page: shows which ways in are switched on (GET /keys) and sends the email form (POST /keys/email).
// The API answers the form with JSON or problem+json; the key itself only ever arrives by email.

import { el } from "./dom";

interface KeysStatus {
  email?: boolean;
  github?: boolean;
}

interface Answer {
  detail?: string;
  title?: string;
  type?: string;
}

declare global {
  interface Window {
    turnstile?: { reset(widget?: string | HTMLElement): void };
  }
}

const root = document.querySelector<HTMLElement>("[data-keys-root]");
const base = (root?.dataset.apiBase ?? "").replace(/\/+$/, "");
const form = document.querySelector<HTMLFormElement>("[data-email-form]");
const result = document.querySelector<HTMLElement>("[data-email-result]");

function show(kind: "info" | "error", message: string, slug?: string): void {
  if (!result) return;
  const box = el("div", { class: `notice${kind === "error" ? " notice-error" : ""}`, role: kind === "error" ? "alert" : "status" });
  const p = el("p", { text: message });
  if (slug) p.append(" ", el("a", { href: `#${slug}`, text: "What this means" }));
  box.append(p);
  result.replaceChildren(box);
}

async function status(): Promise<void> {
  try {
    const res = await fetch(`${base}/keys`, { headers: { accept: "application/json" } });
    const body = (await res.json()) as KeysStatus;
    if (body.email === false) {
      form?.setAttribute("hidden", "");
      document.querySelector("[data-email-off]")?.removeAttribute("hidden");
    }
    if (body.github === false) {
      document.querySelector("[data-github-link]")?.closest("p")?.setAttribute("hidden", "");
      document.querySelector("[data-github-off]")?.removeAttribute("hidden");
    }
  } catch {
    // Leave both on: the routes explain themselves if they turn out to be off.
  }
}

form?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = form.querySelector<HTMLButtonElement>("button[type=submit]");
  const data = new URLSearchParams();
  for (const [name, value] of new FormData(form)) if (typeof value === "string") data.set(name, value);
  if (!data.get("cf-turnstile-response")) {
    show("error", "The bot check hasn't finished yet. Wait a moment and try again.", "bad-check");
    return;
  }
  if (button) button.disabled = true;
  show("info", "Sending…");
  try {
    // A form-encoded POST is a simple request, so the browser sends it without a preflight.
    const res = await fetch(`${base}/keys/email`, { method: "POST", body: data });
    const body = (await res.json().catch(() => ({}))) as Answer;
    if (res.ok) {
      show("info", body.detail ?? "Check your inbox for your key.");
      form.reset();
    } else {
      const slug = body.type?.split("#")[1];
      show("error", body.detail ?? body.title ?? `The sign-up failed (HTTP ${res.status}).`, slug);
    }
  } catch {
    show("error", "Couldn't reach the API. Check your connection and try again.");
  } finally {
    if (button) button.disabled = false;
    window.turnstile?.reset();
  }
});

void status();
