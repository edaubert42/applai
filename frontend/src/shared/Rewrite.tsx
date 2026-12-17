import { useRef, useState } from "react";
import type { LocalRemark } from "./AnswerHighlights";
import { api, type Draft, type RewriteRequest } from "../api";
import { useSettings } from "./lib/settings";
import { button } from "./lib/styles";

/**
 * The rewrite of an application's texts as Correct has it: the remarks on selected passages, a
 * general instruction, and the call that drafts the texts again. onDraft gets the new draft.
 */
export function useRewrite(applicationId: number | null, onDraft: (draft: Draft) => void) {
  const [remarks, setRemarks] = useState<LocalRemark[]>([]);
  const [instruction, setInstructionText] = useState("");
  const [rewriting, setRewriting] = useState(false);
  const [failed, setFailed] = useState(false);
  const nextRemarkId = useRef(1);
  const trimmed = instruction.trim();

  function addRemark(remark: Omit<LocalRemark, "id">) {
    const id = nextRemarkId.current++;
    setFailed(false);
    setRemarks((current) => [...current, { ...remark, id }]);
  }

  function removeRemark(id: number) {
    setFailed(false);
    setRemarks((current) => current.filter((r) => r.id !== id));
  }

  /** The remarks of texts that changed or went: they no longer point at a passage. */
  function dropRemarks(answerIds: number[]) {
    setRemarks((current) => current.filter((r) => !answerIds.includes(r.answer_id)));
  }

  function setInstruction(text: string) {
    setInstructionText(text);
    setFailed(false);
  }

  function rewrite() {
    if (applicationId === null || rewriting || (remarks.length === 0 && !trimmed)) return;
    setRewriting(true);
    setFailed(false);
    const body: RewriteRequest = {};
    if (remarks.length > 0) {
      body.remarks = remarks.map(({ answer_id, passage, text, keep }) => ({ answer_id, passage, text, keep }));
    }
    if (trimmed) body.instruction = trimmed;
    api.rewriteAnswers(applicationId, body).then(
      (updated) => {
        onDraft(updated);
        setRemarks([]);
        setInstructionText("");
        setRewriting(false);
      },
      () => {
        setRewriting(false);
        setFailed(true);
      },
    );
  }

  return {
    remarks, instruction, rewriting, failed, canRewrite: remarks.length > 0 || trimmed.length > 0,
    addRemark, removeRemark, dropRemarks, setInstruction, rewrite,
  };
}

/** The instruction field and the rewrite button; blocked: another call is running on the application. */
export function RewritePanel({ rewrite, blocked = false }: { rewrite: ReturnType<typeof useRewrite>; blocked?: boolean }) {
  const { t } = useSettings();
  const field = "min-h-11 w-full rounded-block border border-outline bg-raised px-4 py-2";
  return (
    <section aria-label={t("correct.rewrite")} className="space-y-3 rounded-block bg-surface p-4">
      <label className="block space-y-1">
        <span className="text-sm text-muted">{t("correct.instruction_label")}</span>
        <input
          value={rewrite.instruction}
          disabled={rewrite.rewriting}
          placeholder={t("correct.instruction_placeholder")}
          onChange={(event) => rewrite.setInstruction(event.target.value)}
          className={field}
        />
      </label>
      <p className="text-sm text-muted">{t("correct.highlight_hint")}</p>
      <button
        type="button"
        disabled={rewrite.rewriting || blocked || !rewrite.canRewrite}
        aria-busy={rewrite.rewriting}
        onClick={rewrite.rewrite}
        className={button}
      >
        {rewrite.rewriting ? t("correct.rewriting") : t("correct.rewrite")}
      </button>
      {rewrite.failed && <p role="alert" className="text-sm text-minus">{t("correct.rewrite_failed")}</p>}
    </section>
  );
}
