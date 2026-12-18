/**
 * WriteErrorNotice — tells the operator when a value didn't reach the machine.
 *
 * Screen widgets (buttons, toggles, inputs, command scripts) write through
 * api.writeTag / api.executeScript, which fire WRITE_FAILED_EVENT when the
 * backend says a write failed: the PLC is disconnected, refused the value, the
 * tag doesn't exist, and so on. This component shows those messages in one
 * place, so every widget gets the same feedback without its own error handling.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { WRITE_FAILED_EVENT } from '../lib/api';

/** How long a message stays up unless the operator closes it. */
export const NOTICE_MS = 8000;
/** Most messages shown at once; older ones drop off. */
const MAX_MESSAGES = 3;

interface Notice {
  id: number;
  message: string;
}

export function WriteErrorNotice() {
  const [notices, setNotices] = useState<Notice[]>([]);
  const nextId = useRef(1);
  const timers = useRef(new Map<number, ReturnType<typeof setTimeout>>());

  const dismiss = useCallback((id: number) => {
    const timer = timers.current.get(id);
    if (timer) clearTimeout(timer);
    timers.current.delete(id);
    setNotices(list => list.filter(n => n.id !== id));
  }, []);

  useEffect(() => {
    const handler = (e: Event) => {
      const message = (e as CustomEvent<{ message?: string }>).detail?.message;
      if (!message) return;
      const id = nextId.current++;
      setNotices(list => {
        // Repeated presses on a button with a disconnected PLC show one message.
        const rest = list.filter(n => n.message !== message);
        return [...rest, { id, message }].slice(-MAX_MESSAGES);
      });
      timers.current.set(id, setTimeout(() => dismiss(id), NOTICE_MS));
    };
    window.addEventListener(WRITE_FAILED_EVENT, handler);
    const pending = timers.current;
    return () => {
      window.removeEventListener(WRITE_FAILED_EVENT, handler);
      pending.forEach(clearTimeout);
      pending.clear();
    };
  }, [dismiss]);

  if (notices.length === 0) return null;

  return (
    <div className="fixed bottom-4 left-1/2 -translate-x-1/2 z-[1000] flex flex-col gap-2 w-[min(32rem,calc(100vw-2rem))]">
      {notices.map(n => (
        <div
          key={n.id}
          role="alert"
          className="flex items-start gap-3 rounded-lg border border-red-500/60 bg-red-950/95 px-4 py-3 text-sm text-red-50 shadow-lg"
        >
          <span className="flex-1">{n.message}</span>
          <button
            type="button"
            onClick={() => dismiss(n.id)}
            className="shrink-0 rounded px-2 text-red-200 hover:text-white hover:bg-red-900"
            aria-label="Dismiss"
          >
            ✕
          </button>
        </div>
      ))}
    </div>
  );
}
