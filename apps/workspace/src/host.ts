// The desktop app's start screen while it brings up the Cosmo backend and web UI (src-tauri/src/host.rs calls
// window.cosmoHost with progress). Same look as the web UI.
import "./styles.css";
import { applyTheme, savedTheme } from "./lib/theme";

applyTheme(savedTheme());

type Step = [label: string, state: "waiting" | "working" | "done" | "reused" | "failed"];
const WORDS: Record<Step[1], string> = { waiting: "Waiting", working: "Starting…", done: "Started", reused: "Already running", failed: "Didn't start" };

declare global {
  interface Window {
    cosmoHost?: (s: { steps: Step[]; error: string | null }) => void;
  }
}

window.cosmoHost = ({ steps, error }) => {
  const list = document.getElementById("steps")!;
  list.replaceChildren(
    ...steps.map(([label, state]) => {
      const li = document.createElement("li");
      li.className = `host-step st-${state}`;
      const name = document.createElement("span");
      name.textContent = label;
      const status = document.createElement("span");
      status.className = "host-state";
      status.textContent = WORDS[state];
      li.append(name, status);
      return li;
    }),
  );
  const box = document.getElementById("error")!;
  box.hidden = !error;
  box.textContent = error ?? "";
};
