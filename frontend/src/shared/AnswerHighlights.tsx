import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { useSettings } from "./lib/settings";
import { button } from "./lib/styles";

export interface LocalRemark {
  id: number;
  answer_id: number;
  passage: string;
  start: number;
  end: number;
  text: string;
  keep: boolean;
}

interface TextSpan {
  start: number;
  end: number;
  passage: string;
}

function trimSpan(text: string, a: number, b: number): TextSpan | null {
  let [start, end] = a <= b ? [a, b] : [b, a];
  while (start < end && /\s/.test(text.charAt(start))) start++;
  while (end > start && /\s/.test(text.charAt(end - 1))) end--;
  return end > start ? { start, end, passage: text.slice(start, end) } : null;
}

/** Splits text on blank lines while preserving each trimmed paragraph's offsets in text. */
function splitParagraphs(text: string): TextSpan[] {
  const result: TextSpan[] = [];
  let cursor = 0;
  for (const match of text.matchAll(/\n\s*\n/g)) {
    const span = trimSpan(text, cursor, match.index);
    if (span) result.push(span);
    cursor = match.index + match[0].length;
  }
  const tail = trimSpan(text, cursor, text.length);
  if (tail) result.push(tail);
  return result;
}

function pointOffset(container: HTMLElement, node: Node, offset: number): number | null {
  if (node === container) {
    const paragraphs = container.querySelectorAll<HTMLElement>("[data-p-start]");
    const target = paragraphs.item(offset);
    if (target) return Number(target.dataset.pStart);
    const last = paragraphs.item(paragraphs.length - 1);
    return last ? Number(last.dataset.pStart) + (last.textContent?.length ?? 0) : null;
  }
  const p = (node instanceof HTMLElement ? node : node.parentElement)?.closest<HTMLElement>("[data-p-start]");
  if (!p || !container.contains(p)) return null;
  const pStart = Number(p.dataset.pStart);
  if (node instanceof Element) {
    let count = 0;
    for (let i = 0; i < offset && i < node.childNodes.length; i++) {
      count += node.childNodes.item(i)?.textContent?.length ?? 0;
    }
    const prefix = node === p ? 0 : (pointOffset(container, node.parentNode as Node, Array.from(node.parentNode?.childNodes ?? []).indexOf(node as ChildNode)) ?? pStart) - pStart;
    return pStart + prefix + count;
  }
  const walker = document.createTreeWalker(p, NodeFilter.SHOW_TEXT);
  let count = 0;
  for (let cur = walker.nextNode(); cur; cur = walker.nextNode()) {
    if (cur === node) return pStart + count + offset;
    count += cur.textContent?.length ?? 0;
  }
  return null;
}

function selectionOffsets(container: HTMLElement, text: string): { start: number; end: number } | null {
  const sel = window.getSelection();
  if (!sel || sel.rangeCount === 0) return null;
  const range = sel.getRangeAt(0);
  if (!container.contains(range.commonAncestorContainer)) return null;
  const start = pointOffset(container, range.startContainer, range.startOffset);
  const end = pointOffset(container, range.endContainer, range.endOffset);
  if (start === null || end === null) return null;
  if (start === end) return { start, end };
  const span = trimSpan(text, start, end);
  return span ? { start: span.start, end: span.end } : { start, end };
}

function moveCursor(text: string, pos: number, key: string, byWord: boolean): number {
  if (key === "Home") return 0;
  if (key === "End") return text.length;
  if (key === "ArrowDown") {
    const nl = text.indexOf("\n", pos);
    return nl !== -1 ? Math.min(text.length, nl + 1) : Math.min(text.length, pos + 60);
  }
  if (key === "ArrowUp") {
    const nl = text.lastIndexOf("\n", Math.max(0, pos - 1));
    return nl !== -1 ? nl : Math.max(0, pos - 60);
  }
  const dir = key === "ArrowRight" ? 1 : -1;
  if (!byWord) return Math.max(0, Math.min(text.length, pos + dir));
  let i = pos;
  if (dir > 0) {
    while (i < text.length && /\s/.test(text.charAt(i))) i++;
    while (i < text.length && !/\s/.test(text.charAt(i))) i++;
  } else {
    while (i > 0 && /\s/.test(text.charAt(i - 1))) i--;
    while (i > 0 && !/\s/.test(text.charAt(i - 1))) i--;
  }
  return i;
}

function renderParagraph(p: TextSpan, remarks: LocalRemark[], active: TextSpan | null): ReactNode {
  const rel = remarks
    .filter((r) => r.start < p.end && r.end > p.start)
    .map((r) => ({ start: Math.max(0, r.start - p.start), end: Math.min(p.passage.length, r.end - p.start), text: r.text }));
  const act =
    active && active.start < p.end && active.end > p.start
      ? { start: Math.max(0, active.start - p.start), end: Math.min(p.passage.length, active.end - p.start) }
      : null;
  if (rel.length === 0 && !act) return p.passage;

  const points = new Set<number>([0, p.passage.length, ...rel.flatMap((r) => [r.start, r.end])]);
  if (act) {
    points.add(act.start);
    points.add(act.end);
  }
  const sorted = [...points].sort((a, b) => a - b);
  const parts: ReactNode[] = [];
  for (let i = 0; i < sorted.length - 1; i++) {
    const a = sorted[i];
    const b = sorted[i + 1];
    if (a === undefined || b === undefined) continue;
    const slice = p.passage.slice(a, b);
    const covering = rel.filter((r) => r.start < b && r.end > a);
    if (covering.length > 0) {
      parts.push(
        <mark key={a} title={covering.map((r) => r.text).join(" · ")} className="rounded bg-unknown-bg px-0.5 text-unknown underline decoration-unknown-border decoration-2 underline-offset-2">
          {slice}
        </mark>,
      );
    } else if (act && act.start < b && act.end > a) {
      parts.push(<span key={a} className="rounded bg-raised underline decoration-link decoration-2 underline-offset-2">{slice}</span>);
    } else {
      parts.push(slice);
    }
  }
  return parts;
}

/** Selectable answer text with highlighted remarks, keyboard selection, remark bubble, and remove actions. */
export default function AnswerHighlights({
  answerId,
  answerLabel,
  text,
  remarks,
  disabled,
  onAddRemark,
  onRemoveRemark,
}: {
  answerId: number;
  answerLabel: string;
  text: string;
  remarks: LocalRemark[];
  disabled: boolean;
  onAddRemark: (remark: Omit<LocalRemark, "id">) => void;
  onRemoveRemark: (id: number) => void;
}) {
  const { t } = useSettings();
  const areaRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const [cursor, setCursor] = useState<{ anchor: number; focus: number } | null>(null);
  const [pending, setPending] = useState<TextSpan | null>(null);
  const [remarkText, setRemarkText] = useState("");
  const [keep, setKeep] = useState(true);
  const [prevText, setPrevText] = useState(text);
  const [prevDisabled, setPrevDisabled] = useState(disabled);

  if (prevText !== text) {
    setPrevText(text);
    setCursor(null);
    setPending(null);
    setRemarkText("");
  }
  if (prevDisabled !== disabled) {
    setPrevDisabled(disabled);
    if (disabled) {
      setPending(null);
      setRemarkText("");
    }
  }

  useEffect(() => {
    if (pending && !disabled) inputRef.current?.focus();
  }, [pending, disabled]);

  function openBubble(span: TextSpan) {
    setPending(span);
    setRemarkText("");
    setKeep(true);
  }

  function closeBubble() {
    setPending(null);
    setRemarkText("");
    areaRef.current?.focus();
  }

  function handleMouseUp() {
    if (disabled || !areaRef.current) return;
    const offsets = selectionOffsets(areaRef.current, text);
    if (!offsets) return;
    setCursor({ anchor: offsets.start, focus: offsets.end });
    const span = offsets.start === offsets.end ? null : trimSpan(text, offsets.start, offsets.end);
    if (span) openBubble(span);
  }

  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (disabled || event.metaKey) return;
    if (["ArrowRight", "ArrowLeft", "ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) {
      event.preventDefault();
      const focus = moveCursor(text, cursor?.focus ?? 0, event.key, event.ctrlKey || event.altKey);
      setCursor(event.shiftKey ? { anchor: cursor?.anchor ?? 0, focus } : { anchor: focus, focus });
    } else if (event.key === "Enter") {
      const fromCursor = cursor ? trimSpan(text, cursor.anchor, cursor.focus) : null;
      const fromDom = !fromCursor && areaRef.current ? selectionOffsets(areaRef.current, text) : null;
      const span = fromCursor ?? (fromDom && fromDom.start !== fromDom.end ? trimSpan(text, fromDom.start, fromDom.end) : null);
      if (span) {
        event.preventDefault();
        openBubble(span);
      }
    } else if (event.key === "Escape" && cursor && cursor.anchor !== cursor.focus) {
      setCursor({ anchor: cursor.focus, focus: cursor.focus });
    }
  }

  const active = disabled
    ? null
    : (pending ?? (cursor && cursor.anchor !== cursor.focus ? trimSpan(text, cursor.anchor, cursor.focus) : null));
  const field = "min-h-11 w-full rounded-block border border-outline bg-surface px-4 py-2";

  return (
    <div className="space-y-3">
      <div
        ref={areaRef}
        role="region"
        tabIndex={0}
        aria-label={t("correct.highlight_area", { label: answerLabel })}
        onFocus={() => setCursor((now) => now ?? { anchor: 0, focus: 0 })}
        onMouseUp={handleMouseUp}
        onKeyDown={handleKeyDown}
        className="-m-1 max-w-[70ch] space-y-3 rounded-block p-1 focus-visible:outline-2 focus-visible:outline-link"
      >
        {splitParagraphs(text).map((p) => (
          <p key={p.start} data-p-start={p.start} className="whitespace-pre-line [overflow-wrap:anywhere]">
            {renderParagraph(p, remarks, active)}
          </p>
        ))}
      </div>

      {pending && !disabled && (
        <form
          role="dialog"
          aria-label={t("correct.remark_bubble")}
          onSubmit={(event) => {
            event.preventDefault();
            const trimmed = remarkText.trim();
            if (disabled || !trimmed) return;
            onAddRemark({ answer_id: answerId, passage: pending.passage, start: pending.start, end: pending.end, text: trimmed, keep });
            setCursor({ anchor: pending.end, focus: pending.end });
            closeBubble();
          }}
          onKeyDown={(event) => {
            if (event.key === "Escape") {
              event.preventDefault();
              closeBubble();
            }
          }}
          className="space-y-3 rounded-block border border-outline bg-raised p-4"
        >
          <p className="text-sm text-muted [overflow-wrap:anywhere]">{t("correct.remark_passage", { passage: pending.passage })}</p>
          <label className="block space-y-1">
            <span className="text-sm text-muted">{t("correct.remark_label")}</span>
            <input ref={inputRef} value={remarkText} onChange={(event) => setRemarkText(event.target.value)} className={field} />
          </label>
          <label className="flex min-h-11 cursor-pointer items-center gap-2 text-sm">
            <input type="checkbox" checked={keep} onChange={(event) => setKeep(event.target.checked)} className="size-4 accent-primary" />
            <span>{t("correct.remark_keep")}</span>
          </label>
          <div className="flex flex-wrap gap-3">
            <button type="submit" disabled={disabled || !remarkText.trim()} className={button}>{t("correct.save")}</button>
            <button type="button" onClick={closeBubble} className={button}>{t("correct.cancel")}</button>
          </div>
        </form>
      )}

      {remarks.length > 0 && (
        <ul aria-label={t("correct.remarks_list", { label: answerLabel })} className="space-y-2">
          {remarks.map((remark) => (
            <li key={remark.id} className="flex flex-wrap items-center justify-between gap-2 rounded-block border border-unknown-border bg-raised px-3 py-2 text-sm">
              <div className="flex min-w-0 flex-wrap items-center gap-2">
                <span className="rounded bg-unknown-bg px-1.5 py-0.5 text-unknown [overflow-wrap:anywhere]">
                  {t("correct.remark_passage", { passage: remark.passage })}
                </span>
                <span className="[overflow-wrap:anywhere]">{remark.text}</span>
                {!remark.keep && <span className="rounded-pill bg-surface px-2.5 py-0.5 text-xs text-muted">{t("correct.remark_once")}</span>}
              </div>
              <button
                type="button"
                disabled={disabled}
                onClick={() => onRemoveRemark(remark.id)}
                aria-label={t("correct.remark_remove", { passage: remark.passage })}
                className="min-h-11 cursor-pointer rounded-pill border border-outline px-3 text-sm font-semibold text-link hover:bg-surface disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline-2 focus-visible:outline-link"
              >
                {t("correct.remove")}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
