"use client";
// Mic-only voice input for the chat bar. Speak, and the transcript runs straight through the OS loop; answers
// and action cards appear on screen only (Cosmo never speaks). Recognition uses the server's private speech model
// when one is configured, otherwise the browser's Web Speech API.
import { useEffect, useRef, useState } from "react";
import { Mic, Square } from "lucide-react";
import { apiGet, apiPost } from "@/lib/api";

type VoiceConfig = { stt: "browser" | "faster_whisper" | "openai" };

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

/** Push-to-talk: click to start, click again (or pause) to finish. Interim words stream into `onInterim`;
 *  the final transcript goes to `onFinal`, which sends it. */
export function useVoiceInput(userId: string, onInterim: (t: string) => void, onFinal: (text: string) => void) {
  const [cfg, setCfg] = useState<VoiceConfig | null>(null);
  const [listening, setListening] = useState(false);
  const [error, setError] = useState("");
  const recRef = useRef<SpeechRec | null>(null);
  const mediaRef = useRef<MediaRecorder | null>(null);
  const finalText = useRef("");

  useEffect(() => {
    apiGet<VoiceConfig>("/api/aios/voice/config", userId).then(setCfg).catch(() => setCfg({ stt: "browser" }));
  }, [userId]);

  const supported = cfg?.stt && cfg.stt !== "browser" ? typeof window !== "undefined" && !!navigator.mediaDevices : !!browserRecognizer();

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
            const t = await apiPost<{ available: boolean; reason?: string; text?: string }>("/api/aios/voice/transcribe", {
              user: userId, audio: b64, mime: blob.type,
            });
            if (!t.available) setError(t.reason || "Speech recognition is unavailable.");
            else if (t.text?.trim()) onFinal(t.text.trim());
            else setError("I didn't catch that.");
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
      if (fin) finalText.current = fin;
      onInterim((finalText.current + (interim ? ` ${interim}` : "")).trim());
    };
    rec.onerror = (e) => setError(e.error === "not-allowed" ? "Microphone access was blocked." : "I didn't catch that.");
    rec.onend = () => {
      setListening(false);
      const text = finalText.current.trim();
      if (text) onFinal(text);
    };
    recRef.current = rec;
    rec.start();
    setListening(true);
  }

  function stop() {
    recRef.current?.stop();
    if (mediaRef.current && mediaRef.current.state !== "inactive") mediaRef.current.stop();
  }

  return { supported, listening, error, start, stop };
}

export function MicButton({ listening, disabled, onStart, onStop }: {
  listening: boolean; disabled?: boolean; onStart: () => void; onStop: () => void;
}) {
  return (
    <button type="button" className={`composer-tool-btn ${listening ? "listening" : ""}`} disabled={disabled}
      onClick={listening ? onStop : onStart} aria-label={listening ? "Stop listening" : "Speak your request"}
      title={listening ? "Stop listening" : "Speak your request"}>
      {listening ? <Square size={14} /> : <Mic size={15} />}
    </button>
  );
}
