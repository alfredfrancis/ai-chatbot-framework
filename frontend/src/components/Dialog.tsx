import { useEffect, useId, useRef, type ReactNode } from "react";

const FOCUSABLE = "button, [href], input, select, textarea, [tabindex]:not([tabindex='-1'])";

/** A modal over the page: focus moves in and stays in, Esc closes, focus goes back where it was. A destructive
 *  question is an `alertdialog`, so screen readers announce it as one. */
export function Dialog({ title, children, actions, onClose, alert = false }: {
  title: string; children: ReactNode; actions: ReactNode; onClose: () => void; alert?: boolean;
}) {
  const box = useRef<HTMLDivElement>(null);
  const close = useRef(onClose);
  close.current = onClose;
  const id = useId();
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    const first = box.current?.querySelector<HTMLElement>("[data-autofocus]") ?? box.current?.querySelector<HTMLElement>(FOCUSABLE);
    first?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") { e.preventDefault(); close.current(); return; }
      if (e.key !== "Tab" || !box.current) return;
      const all = [...box.current.querySelectorAll<HTMLElement>(FOCUSABLE)].filter((el) => !el.hasAttribute("disabled"));
      if (!all.length) return;
      const [head, tail] = [all[0], all[all.length - 1]];
      if (e.shiftKey && document.activeElement === head) { e.preventDefault(); tail.focus(); }
      else if (!e.shiftKey && document.activeElement === tail) { e.preventDefault(); head.focus(); }
    };
    document.addEventListener("keydown", onKey);
    return () => { document.removeEventListener("keydown", onKey); before?.focus?.(); };
  }, []);
  return (
    <div className="dialog-wrap" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className="dialog" role={alert ? "alertdialog" : "dialog"} aria-modal="true" aria-labelledby={`${id}-title`}
        aria-describedby={`${id}-body`} ref={box}>
        <h2 id={`${id}-title`}>{title}</h2>
        <div className="dialog-body" id={`${id}-body`}>{children}</div>
        <div className="dialog-actions">{actions}</div>
      </div>
    </div>
  );
}
