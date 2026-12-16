"use client";
// Voice input, the correction preview and spoken replies for the chat bar.
// Speech recognition uses the server's private speech model when one is configured, otherwise the browser's
// Web Speech API. Nothing is sent to the agent until the corrected prompt is accepted on screen.
import { useEffect, useRef, useState } from "react";
import { Mic, Square, Volume2, VolumeX } from "lucide-react";
import { apiGet, apiPost } from "@/lib/api";
import type { AskResponse } from "@/lib/types";

export type Correction = {
  original: string;
  corrected: string;
  changed: boolean;
  trivial: boolean;
  changes: { from: string; to: string; kind: string }[];
  protected: string[];
  source: "rules" | "slm";
  input: "typed" | "voice";
};

type VoiceConfig = { stt: "browser" | "faster_whisper" | "openai"; tts: "browser" | "piper" | "openai"; internal_model: boolean };

// ---------------------------------------------------------------- preferences (Settings > Assistant and the chat bar)
const PREFS_EVENT = "cosmo-prefs";
export function readPref(key: "voice-reply" | "autocorrect", fallback: boolean): boolean {
  if (typeof window === "undefined") return fallback;
  const v = window.localStorage.getItem(`cosmo-${key}`);
  return v === null ? fallback : v === "1";
}
export function writePref(key: "voice-reply" | "autocorrect", value: boolean) {
  window.localStorage.setItem(`cosmo-${key}`, value ? "1" : "0");
  window.dispatchEvent(new Event(PREFS_EVENT));
}
export function usePref(key: "voice-reply" | "autocorrect", fallback: boolean): [boolean, (v: boolean) => void] {
  const [v, setV] = useState(fallback);
  useEffect(() => {
    const sync = () => setV(readPref(key, fallback));
    sync();
    window.addEventListener(PREFS_EVENT, sync);
    window.addEventListener("storage", sync);
    return () => {
      window.removeEventListener(PREFS_EVENT, sync);
      window.removeEventListener("storage", sync);
    };
  }, [key, fallback]);
  return [v, (nv: boolean) => writePref(key, nv)];
}

// ---------------------------------------------------------------- speech recognition
type SpeechRec = {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  onresult: ((e: { results: ArrayLike<ArrayLike<{ transcript: string }> & { isFinal: boolean }> }) => void) | null;
  onend: (() => void) | null;
  onerror: ((e: { error: string }) => void) | null;
  start: () => void;
  stop: () => void;
};

function browserRecognizer(): SpeechRec | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as { SpeechRecognition?: new () => SpeechRec; webkitSpeechRecognition?: new () => SpeechRec };
  const Ctor = w.SpeechRecognition || w.webkitSpeechRecognition;
  return Ctor ? new Ctor() : null;
}

/** Push-to-talk: click to start, click again (or pause) to finish. Interim words stream into `onInterim`. */
export function useVoiceInput(userId: string, onInterim: (t: string) => void, onFinal: (c: Correction) => void) {
  const [cfg, setCfg] = useState<VoiceConfig | null>(null);
  const [listening, setListening] = useState(false);
  const [error, setError] = useState("");
  const recRef = useRef<SpeechRec | null>(null);
  const mediaRef = useRef<MediaRecorder | null>(null);
  const finalText = useRef("");

  useEffect(() => {
    apiGet<VoiceConfig>("/api/aios/voice/config", userId).then(setCfg).catch(() => setCfg({ stt: "browser", tts: "browser", internal_model: false }));
  }, [userId]);

  const supported = cfg?.stt !== "browser" ? typeof window !== "undefined" && !!navigator.mediaDevices : !!browserRecognizer();

  async function finish(text: string) {
    const clean = text.trim();
    if (!clean) return;
    try {
      onFinal(await apiPost<Correction>("/api/aios/correct", { user: userId, text: clean, input_mode: "voice" }));
    } catch {
      onFinal({ original: clean, corrected: clean, changed: false, trivial: true, changes: [], protected: [], source: "rules", input: "voice" });
    }
  }

  async function start() {
    setError("");
    if (cfg && cfg.stt !== "browser") {
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        const rec = new MediaRecorder(stream);
        const chunks: Blob[] = [];
        rec.ondataavailable = (e) => chunks.push(e.data);
        rec.onstop = async () => {
          stream.getTracks().forEach((t) => t.stop());
          setListening(false);
          const blob = new Blob(chunks, { type: rec.mimeType || "audio/webm" });
          const b64 = await new Promise<string>((res) => {
            const r = new FileReader();
            r.onload = () => res(String(r.result).split(",")[1] || "");
            r.readAsDataURL(blob);
          });
          try {
            const t = await apiPost<{ available: boolean; reason?: string; text?: string; correction?: Correction }>(
              "/api/aios/voice/transcribe", { user: userId, audio: b64, mime: blob.type });
            if (!t.available) setError(t.reason || "Speech recognition is unavailable.");
            else if (t.correction) onFinal(t.correction);
          } catch (e) {
            setError(e instanceof Error ? e.message : String(e));
          }
        };
        mediaRef.current = rec;
        rec.start();
        setListening(true);
      } catch {
        setError("Microphone access was blocked.");
      }
      return;
    }
    const rec = browserRecognizer();
    if (!rec) {
      setError("Voice input isn't supported in this browser.");
      return;
    }
    finalText.current = "";
    rec.lang = navigator.language || "en-US";
    rec.interimResults = true;
    rec.continuous = false;
    rec.onresult = (e) => {
      let interim = "";
      let fin = "";
      for (let i = 0; i < e.results.length; i++) {
        const r = e.results[i];
        if (r.isFinal) fin += r[0].transcript;
        else interim += r[0].transcript;
      }
      finalText.current = fin || finalText.current;
      onInterim((fin || finalText.current) + (interim ? ` ${interim}` : ""));
    };
    rec.onerror = (e) => setError(e.error === "not-allowed" ? "Microphone access was blocked." : "I didn't catch that.");
    rec.onend = () => {
      setListening(false);
      void finish(finalText.current);
    };
    recRef.current = rec;
    rec.start();
    setListening(true);
  }

  function stop() {
    recRef.current?.stop();
    if (mediaRef.current && mediaRef.current.state !== "inactive") mediaRef.current.stop();
  }

  return { cfg, supported, listening, error, start, stop };
}

// ---------------------------------------------------------------- spoken replies

export async function speakResponse(userId: string, res: AskResponse) {
  const say = res.speech?.say;
  if (!say || typeof window === "undefined") return;
  try {
    const r = await apiPost<{ say: string; audio: { audio_b64: string; mime: string } | null }>("/api/aios/voice/speak", {
      user: userId, text: say });
    if (r.audio) {
      await new Audio(`data:${r.audio.mime};base64,${r.audio.audio_b64}`).play();
      return;
    }
    if ("speechSynthesis" in window) {
      window.speechSynthesis.cancel();
      window.speechSynthesis.speak(new SpeechSynthesisUtterance(r.say));
    }
  } catch {
    /* speaking is optional; the answer is on screen */
  }
}

// ---------------------------------------------------------------- UI pieces

export function MicButton({ listening, disabled, onStart, onStop }: {
  listening: boolean; disabled?: boolean; onStart: () => void; onStop: () => void;
}) {
  return (
    <button type="button" className={`composer-tool-btn ${listening ? "listening" : ""}`} disabled={disabled}
      onClick={listening ? onStop : onStart} aria-label={listening ? "Stop listening" : "Speak"}
      title={listening ? "Stop listening" : "Speak (push to talk)"}>
      {listening ? <Square size={14} /> : <Mic size={15} />}
    </button>
  );
}

export function VoiceReplyToggle({ on, onChange }: { on: boolean; onChange: (v: boolean) => void }) {
  return (
    <button type="button" className={`composer-tool-btn ${on ? "active" : ""}`} onClick={() => onChange(!on)}
      aria-pressed={on} aria-label={on ? "Stop reading answers aloud" : "Read answers aloud"}
      title={on ? "Answers are read aloud (sensitive details stay on screen)" : "Read answers aloud"}>
      {on ? <Volume2 size={15} /> : <VolumeX size={15} />}
    </button>
  );
}

/** "Here's what I'll send": editable, with Accept / Edit / Undo. Nothing is sent until Accept. */
export function CorrectionPreview({ c, onSend, onCancel }: {
  c: Correction; onSend: (final: string, action: "accept" | "edit" | "undo") => void; onCancel: () => void;
}) {
  const [text, setText] = useState(c.corrected);
  const [editing, setEditing] = useState(false);
  const [undone, setUndone] = useState(false);
  const ref = useRef<HTMLTextAreaElement | null>(null);
  useEffect(() => {
    if (editing) ref.current?.focus();
  }, [editing]);
  const action: "accept" | "edit" | "undo" = undone && text === c.original ? "undo" : text === c.corrected ? "accept" : "edit";
  return (
    <div className="correction-preview" role="group" aria-label="Check your message before sending">
      <div className="between" style={{ gap: 8 }}>
        <span className="muted" style={{ fontSize: 11.5 }}>
          {c.input === "voice" ? "I heard:" : "Cleaned up:"} check it before I send it
        </span>
        <button type="button" className="link-btn" onClick={onCancel} aria-label="Discard">Discard</button>
      </div>
      {editing ? (
        <textarea ref={ref} className="claude-input" rows={2} value={text} onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              if (text.trim()) onSend(text.trim(), action);
            }
          }} />
      ) : (
        <div className="correction-text">{text}</div>
      )}
      {!undone && c.changes.length > 0 && !editing && (
        <div className="muted" style={{ fontSize: 11 }}>
          {c.changes.slice(0, 4).map((ch, i) => (
            <span key={i} style={{ marginRight: 10 }}>
              {ch.from ? <s>{ch.from}</s> : null}{ch.from && ch.to ? " → " : ""}{ch.to}
            </span>
          ))}
        </div>
      )}
      <div className="row" style={{ gap: 6 }}>
        <button type="button" className="btn btn-primary" disabled={!text.trim()} onClick={() => onSend(text.trim(), action)}>Send</button>
        <button type="button" className="btn" onClick={() => setEditing(true)} disabled={editing}>Edit</button>
        <button type="button" className="btn" disabled={text === c.original}
          onClick={() => { setText(c.original); setUndone(true); }}>Undo</button>
      </div>
    </div>
  );
}

/** Settings > Assistant: message clean-up and spoken answers. */
export function VoicePrefs() {
  const [auto, setAuto] = usePref("autocorrect", true);
  const [speak, setSpeak] = usePref("voice-reply", false);
  const row = (label: string, hint: string, on: boolean, set: (v: boolean) => void) => (
    <div style={{ display: "grid", gap: 6 }}>
      <div>
        <b style={{ fontSize: 13 }}>{label}</b>
        <div className="muted" style={{ fontSize: 11.5 }}>{hint}</div>
      </div>
      <div className="row" style={{ gap: 6 }}>
        <button type="button" className={`filter-pill ${on ? "active" : ""}`} onClick={() => set(true)}>On</button>
        <button type="button" className={`filter-pill ${!on ? "active" : ""}`} onClick={() => set(false)}>Off</button>
      </div>
    </div>
  );
  return (
    <div style={{ display: "grid", gap: 14 }}>
      {row("Clean up my messages", "Fixes grammar and filler words before sending. IDs, repo and tool names are never changed; you check it first.", auto, setAuto)}
      {row("Read answers aloud", "Speaks a short version of each answer. Sensitive details, numbers and diffs stay on screen.", speak, setSpeak)}
    </div>
  );
}
