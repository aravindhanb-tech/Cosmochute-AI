// Text and microphone input. Voice is input only: Cosmo never speaks or plays audio back.
import { useEffect, useRef, useState } from "react";
import { modKey } from "../lib/platform";
import { useCosmo } from "../lib/store";
import { ArrowUpIcon, MicIcon } from "./Icons";

type SR = {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  onresult: ((e: { results: ArrayLike<ArrayLike<{ transcript: string }> & { isFinal: boolean }> }) => void) | null;
  onerror: ((e: { error: string }) => void) | null;
  onend: (() => void) | null;
  start(): void;
  stop(): void;
};

function browserRecognizer(): SR | null {
  const w = window as unknown as { SpeechRecognition?: new () => SR; webkitSpeechRecognition?: new () => SR };
  const Ctor = w.SpeechRecognition ?? w.webkitSpeechRecognition;
  return Ctor ? new Ctor() : null;
}

function toBase64(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result).split(",", 2)[1] ?? "");
    r.onerror = () => reject(r.error);
    r.readAsDataURL(blob);
  });
}

function MicButton({ onText }: { onText: (text: string) => void }) {
  const { client } = useCosmo();
  const [state, setState] = useState<"idle" | "listening" | "transcribing">("idle");
  const [note, setNote] = useState("");
  const stopRef = useRef<() => void>(() => undefined);
  const engine = useRef<string | null>(null);

  useEffect(() => () => stopRef.current(), []);

  async function start() {
    setNote("");
    if (engine.current === null) engine.current = (await client.voiceConfig().catch(() => ({ stt: "browser" }))).stt;
    const sr = engine.current === "browser" ? browserRecognizer() : null;
    if (sr) {
      sr.lang = navigator.language || "en-US";
      sr.interimResults = false;
      sr.continuous = false;
      sr.onresult = (e) => {
        const text = Array.from(e.results).map((r) => r[0]?.transcript ?? "").join(" ").trim();
        if (text) onText(text);
      };
      sr.onerror = (e) => setNote(e.error === "not-allowed" ? "Microphone access was blocked." : "I didn't catch that.");
      sr.onend = () => setState("idle");
      stopRef.current = () => sr.stop();
      sr.start();
      setState("listening");
      return;
    }
    // Record on this device, transcribe on the Cosmo server.
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true, video: false });
    } catch {
      setNote("Microphone access was blocked.");
      return;
    }
    const rec = new MediaRecorder(stream);
    const chunks: Blob[] = [];
    rec.ondataavailable = (e) => e.data.size && chunks.push(e.data);
    rec.onstop = async () => {
      stream.getTracks().forEach((t) => t.stop());
      setState("transcribing");
      try {
        const blob = new Blob(chunks, { type: rec.mimeType || "audio/webm" });
        const t = await client.transcribe(await toBase64(blob), blob.type);
        if (!t.available) setNote(t.reason);
        else if (t.text) onText(t.text);
        else setNote("I didn't catch that.");
      } catch (e) {
        setNote(e instanceof Error ? e.message : "Voice input failed.");
      } finally {
        setState("idle");
      }
    };
    stopRef.current = () => rec.state !== "inactive" && rec.stop();
    rec.start(250);
    setState("listening");
  }

  const listening = state === "listening";
  return (
    <>
      <button
        type="button"
        className={`round-btn mic${listening ? " live" : ""}`}
        aria-label={listening ? "Stop voice input" : "Voice input"}
        aria-pressed={listening}
        disabled={state === "transcribing"}
        onClick={() => (listening ? stopRef.current() : void start())}
        title={listening ? "Stop" : "Speak your request (microphone only)"}
      >
        <MicIcon />
      </button>
      {state !== "idle" && (
        <span className="muted small composer-note" role="status">
          {listening ? "Listening… click to stop" : "Transcribing…"}
        </span>
      )}
      {note && (
        <span className="muted small composer-note" role="status">
          {note}
        </span>
      )}
    </>
  );
}

export function Composer() {
  const { send, busy, setCommandBarOpen } = useCosmo();
  const [text, setText] = useState("");
  const [via, setVia] = useState<"text" | "voice">("text");
  const ref = useRef<HTMLTextAreaElement>(null);

  function submit() {
    const t = text.trim();
    if (!t || busy) return;
    void send(t, via);
    setText("");
    setVia("text");
  }

  return (
    <div className="composer-dock">
    <form
      className="composer"
      onSubmit={(e) => {
        e.preventDefault();
        submit();
      }}
    >
      <textarea
        ref={ref}
        aria-label="Message Cosmo"
        placeholder="Ask Cosmo Assistant anything..."
        rows={1}
        value={text}
        onChange={(e) => {
          setText(e.target.value);
          if (!e.target.value) setVia("text");
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            submit();
          }
        }}
      />
      <div className="composer-toolbar">
        <div className="composer-left-tools">
          <button type="button" className="composer-tools-pill" onClick={() => setCommandBarOpen(true)}>
            Search · {modKey} K
          </button>
        </div>
        <div className="composer-right-tools">
          <MicButton
            onText={(t) => {
              setText(t);
              setVia("voice");
              ref.current?.focus();
            }}
          />
          <button className="round-btn send-btn" type="submit" aria-label="Send" title="Send" disabled={!text.trim() || busy}>
            <ArrowUpIcon />
          </button>
        </div>
      </div>
    </form>
    </div>
  );
}
