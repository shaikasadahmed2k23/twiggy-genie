"use client";

import { useEffect, useRef, useState } from "react";
import { cx } from "@/lib/format";

/** The bits of the Web Speech API we use (not in TypeScript's DOM types everywhere). */
interface SpeechResultList {
  length: number;
  [i: number]: { 0: { transcript: string }; isFinal: boolean };
}
interface Recognition {
  lang: string;
  interimResults: boolean;
  continuous: boolean;
  onresult: ((e: { resultIndex: number; results: SpeechResultList }) => void) | null;
  onend: (() => void) | null;
  onerror: ((e: { error: string }) => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
}
type RecognitionCtor = new () => Recognition;

function recognitionCtor(): RecognitionCtor | null {
  if (typeof window === "undefined") return null;
  const w = window as unknown as { SpeechRecognition?: RecognitionCtor; webkitSpeechRecognition?: RecognitionCtor };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

/**
 * Mic button: speech (en-IN, so Indian English and Hinglish dish names come out right) goes into the
 * message box as you talk. Nothing is sent: you read it and press Send. Hidden when the browser has
 * no speech recognition.
 */
export function VoiceInput({ value, onChange, disabled }: { value: string; onChange: (v: string) => void; disabled?: boolean }) {
  const [supported, setSupported] = useState(false);
  const [listening, setListening] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const rec = useRef<Recognition | null>(null);
  const base = useRef("");

  // Only known after mount (no window on the server), so the first render matches the server's.
  // eslint-disable-next-line react-hooks/set-state-in-effect -- feature detection must run in the browser
  useEffect(() => setSupported(recognitionCtor() !== null), []);
  useEffect(() => () => rec.current?.abort(), []);

  if (!supported) return null;

  function start() {
    const Ctor = recognitionCtor();
    if (!Ctor) return;
    const r = new Ctor();
    r.lang = "en-IN";
    r.interimResults = true;
    r.continuous = false;
    base.current = value.trim() ? `${value.trim()} ` : ""; // speech is appended to what is typed
    r.onresult = (e) => {
      let said = "";
      for (let i = 0; i < e.results.length; i++) said += e.results[i][0].transcript;
      onChange(base.current + said.trimStart());
    };
    r.onerror = (e) => {
      setProblem(e.error === "not-allowed" || e.error === "service-not-allowed"
        ? "Microphone access is blocked. Allow it in your browser to talk to Genie."
        : e.error === "no-speech" ? "Didn't catch that. Try again." : null);
    };
    r.onend = () => setListening(false);
    rec.current = r;
    setProblem(null);
    setListening(true);
    r.start();
  }

  function stop() {
    rec.current?.stop();
  }

  return (
    <>
      <button
        type="button"
        onClick={listening ? stop : start}
        disabled={disabled}
        aria-pressed={listening}
        aria-label={listening ? "Stop voice input" : "Speak your message"}
        title={listening ? "Stop" : "Speak (English or Hinglish)"}
        className={cx(
          "inline-flex h-10 w-10 shrink-0 items-center justify-center rounded-md border transition-colors disabled:cursor-not-allowed disabled:opacity-50",
          listening ? "border-accent bg-accent-soft text-accent-deep" : "border-transparent text-ink-soft hover:bg-sand",
        )}
      >
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
          <rect x="9" y="3" width="6" height="11" rx="3" />
          <path d="M5 11a7 7 0 0 0 14 0M12 18v3" strokeLinecap="round" />
        </svg>
        {listening && <span className="sr-only">Listening</span>}
      </button>
      <span role="status" aria-live="polite" className="sr-only">
        {listening ? "Listening" : problem ?? ""}
      </span>
      {problem && <span className="absolute -top-7 left-2 text-xs text-danger">{problem}</span>}
    </>
  );
}
