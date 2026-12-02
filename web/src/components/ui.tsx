import { Fragment, useId, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import type { Tone } from "../lib/labels";

const TONES: Record<Tone, string> = {
  plain: "border-line bg-sunk text-ink-2",
  ok: "border-ok/25 bg-ok-soft text-ok",
  warn: "border-warn/25 bg-warn-soft text-warn",
  alarm: "border-alarm/25 bg-alarm-soft text-alarm",
};

export function Badge({ tone = "plain", children }: { tone?: Tone; children: ReactNode }) {
  return (
    <span
      className={`inline-flex shrink-0 items-center gap-1.5 rounded border px-1.5 py-0.5 text-[12px] leading-4 font-medium whitespace-nowrap ${TONES[tone]}`}
    >
      {children}
    </span>
  );
}

export function Card({ id, className = "", children }: { id?: string; className?: string; children: ReactNode }) {
  return (
    <section id={id} className={`min-w-0 rounded-md border border-line bg-panel ${className}`}>
      {children}
    </section>
  );
}

export function CardHead({ title, aside, id }: { title: ReactNode; aside?: ReactNode; id?: string }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 border-b border-line px-4 py-3">
      <h2 id={id} className="text-[15px] font-semibold tracking-tight">
        {title}
      </h2>
      {aside && <div className="flex flex-wrap items-center gap-2 text-[13px] text-muted">{aside}</div>}
    </div>
  );
}

/** A labeled show/hide, keyboard and screen-reader friendly. */
export function Disclosure({
  label,
  children,
  initiallyOpen = false,
}: {
  label: ReactNode;
  children: ReactNode;
  initiallyOpen?: boolean;
}) {
  const [open, setOpen] = useState(initiallyOpen);
  const id = useId();
  return (
    <div>
      <button
        type="button"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen((o) => !o)}
        className="-mx-1 inline-flex min-h-11 items-center gap-1.5 rounded px-1 text-left text-[13px] font-medium text-link hover:underline lg:min-h-8"
      >
        <Chevron open={open} />
        {label}
      </button>
      <div id={id} hidden={!open}>
        {open && children}
      </div>
    </div>
  );
}

export function Chevron({ open }: { open: boolean }) {
  return (
    <svg
      aria-hidden="true"
      viewBox="0 0 12 12"
      className={`size-3 transition-transform ${open ? "rotate-90" : ""}`}
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
    >
      <path d="M4.5 2.5 8 6l-3.5 3.5" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

export function Dot({ tone }: { tone: Tone }) {
  const color = { plain: "bg-line-strong", ok: "bg-ok", warn: "bg-warn pulse-ring", alarm: "bg-alarm" }[tone];
  return <span aria-hidden="true" className={`inline-block size-2 shrink-0 rounded-full ${color}`} />;
}

export interface Piece {
  text: string;
  code: boolean;
  bold: boolean;
}

type Unit = { kind: "text" | "code"; text: string } | { kind: "mark" };

/**
 * How Prose splits model text, by splitting strings only, never parsing HTML:
 * a backtick pair is code (an unpaired backtick leaves the text as written), and
 * outside code a `**` pair is bold. A `**` opens only before a non-space and
 * closes only after one, and a pair never spans a line, so `2 ** 10` and a
 * stray `**` stay as written.
 */
export function prosePieces(text: string): Piece[] {
  const ticks = text.split("`");
  const segments = ticks.length % 2 === 1 ? ticks.map((t, i) => ({ text: t, code: i % 2 === 1 })) : [{ text, code: false }];
  const units: Unit[] = [];
  for (const s of segments) {
    if (s.code) {
      units.push({ kind: "code", text: s.text });
      continue;
    }
    s.text.split("**").forEach((t, i) => {
      if (i > 0) units.push({ kind: "mark" });
      if (t) units.push({ kind: "text", text: t });
    });
  }

  const solid = (u: Unit | undefined, edge: "first" | "last") =>
    u !== undefined && (u.kind === "code" || (u.kind === "text" && /\S/.test(edge === "first" ? u.text[0]! : u.text[u.text.length - 1]!)));
  const role = new Map<number, "open" | "close">();
  let pending = -1;
  units.forEach((u, i) => {
    if (u.kind !== "mark") {
      if (u.text.includes("\n")) pending = -1; // a pair never spans a line
      return;
    }
    if (pending >= 0 && solid(units[i - 1], "last")) {
      role.set(pending, "open").set(i, "close");
      pending = -1;
    } else if (solid(units[i + 1], "first")) {
      pending = i;
    }
  });

  const out: Piece[] = [];
  let bold = false;
  const push = (t: string, code: boolean) => {
    const last = out[out.length - 1];
    if (last && !code && !last.code && last.bold === bold) last.text += t;
    else out.push({ text: t, code, bold });
  };
  units.forEach((u, i) => {
    if (u.kind === "mark") {
      const r = role.get(i);
      if (r) bold = r === "open";
      else push("**", false);
    } else push(u.text, u.kind === "code");
  });
  return out;
}

/**
 * Model text with its `inline code` set in mono and its **bold** in bold. Every
 * piece goes in as a text node (prosePieces): nothing is parsed as HTML.
 */
export function Prose({ text }: { text: string }) {
  return (
    <>
      {prosePieces(text).map((p, i) => {
        const node = p.code ? (
          <code key={i} className="rounded-sm bg-sunk px-1 py-px font-mono text-[0.88em]">
            {p.text}
          </code>
        ) : (
          p.text
        );
        return p.bold ? (
          <strong key={i} className="font-semibold text-ink">
            {node}
          </strong>
        ) : (
          <Fragment key={i}>{node}</Fragment>
        );
      })}
    </>
  );
}

/**
 * Model text shown to its first 3 lines, with a Show more toggle when it runs
 * longer (measured, so it follows the width). The whole text is always in the
 * page; the clamp is only visual.
 */
export function ClampedProse({ text, className }: { text: string; className: string }) {
  const [open, setOpen] = useState(false);
  const [long, setLong] = useState(false);
  const ref = useRef<HTMLParagraphElement>(null);
  const id = useId();
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || open) return;
    const measure = () => setLong(el.scrollHeight > el.clientHeight + 1);
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [open, text]);
  return (
    <div>
      <p ref={ref} id={id} className={`${className} ${open ? "" : "line-clamp-3"}`}>
        <Prose text={text} />
      </p>
      {(long || open) && (
        <button
          type="button"
          aria-expanded={open}
          aria-controls={id}
          onClick={() => setOpen((o) => !o)}
          className="-mx-1 mt-0.5 inline-flex min-h-11 items-center gap-1.5 rounded px-1 text-left text-[13px] font-medium text-link hover:underline lg:min-h-8"
        >
          <Chevron open={open} />
          {open ? "Show less" : "Show more"}
        </button>
      )}
    </div>
  );
}

export function ExternalLink({ href, children, className = "" }: { href: string; children: ReactNode; className?: string }) {
  return (
    <a href={href} target="_blank" rel="noopener noreferrer" className={`font-medium text-link hover:underline ${className}`}>
      {children}
    </a>
  );
}
