"use client";

import { forwardRef, useEffect, useImperativeHandle, useRef, type KeyboardEvent } from "react";
import { Button } from "./ui";
import { VoiceInput } from "./VoiceInput";

export interface ComposerHandle {
  focus: () => void;
}

/** Message box: Enter sends, Shift+Enter adds a new line; the mic (where supported) fills it by voice. */
export const Composer = forwardRef<ComposerHandle, { value: string; onChange: (v: string) => void; onSend: () => void; busy: boolean }>(
  function Composer({ value, onChange, onSend, busy }, ref) {
    const area = useRef<HTMLTextAreaElement>(null);
    useImperativeHandle(ref, () => ({
      focus: () => {
        const el = area.current;
        if (!el) return;
        el.focus();
        el.setSelectionRange(el.value.length, el.value.length);
      },
    }));
    useEffect(() => {
      const el = area.current;
      if (!el) return;
      el.style.height = "auto";
      el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
    }, [value]);

    function onKeyDown(e: KeyboardEvent<HTMLTextAreaElement>) {
      if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
        e.preventDefault();
        if (!busy && value.trim()) onSend();
      }
    }
    return (
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (!busy && value.trim()) onSend();
        }}
        className="relative flex items-end gap-2 rounded-lg border border-line-strong bg-paper p-2 focus-within:border-accent"
      >
        <label htmlFor="message" className="sr-only">
          Message Genie
        </label>
        <textarea
          id="message"
          ref={area}
          rows={1}
          value={value}
          maxLength={2000}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={onKeyDown}
          placeholder="What are you in the mood for?"
          className="max-h-[180px] min-h-10 flex-1 resize-none bg-transparent px-2 py-2 text-[15px] leading-6 outline-none placeholder:text-muted/80 focus-visible:outline-none"
        />
        <VoiceInput value={value} onChange={onChange} disabled={busy} />
        <Button type="submit" disabled={busy || !value.trim()} aria-label="Send message">
          Send
        </Button>
      </form>
    );
  },
);
