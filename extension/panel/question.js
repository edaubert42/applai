// The side panel's « Nouvelle réponse », opened by the menu « applAI : rédiger la réponse » on a box of
// the page (background/menu.js): the box the right click focused, found by its index in readForm's
// order (page.js's markSlot); « Question comprise », the words selected, else the box's label as
// readForm gives it, which the candidate corrects; an instruction, if any. « Rédiger et remplir »
// posts them (applai.apply.copilot_question), shows that Drafting runs, then wakes the code-fill loop
// (code_fill.js), which puts the answer in the box. A box the read does not list, or a file field, is
// refused before any post. It clicks nothing in the page and sends nothing (ADR 0003).
import { readForm } from "../forms.js";
import { button, h, head } from "../popup.js";
import { markSlot } from "./page.js";

const START = "applai-code-fill"; // code_fill.js's start of a loop
const UNLISTED = "applAI ne lit pas cette case : écris ta réponse dans la page.";
const FILE = "C'est un champ de fichier : applAI n'y écrit pas de réponse.";
const NOT_WRITTEN = "applAI n'écrit pas dans cette page : écris ta réponse toi-même.";
// Whether code writes in the page, or has not read it yet: applAI refuses the question elsewhere.
export const writes = ({ by_code: byCode, state }) => byCode !== false || state === "created";

// What it shows (applicationId, tabId, call, redraw: the panel's draw, current: the status read last,
// back(draft): the overview read again, given the draft applAI answered, if any): open(ask) opens it on the menu's click
// ({ selection }); nodes() are its screen, none once it is left.
export function questionSection({ applicationId: id, tabId, call, redraw, current, back }) {
  const question = h("textarea", { rows: 3 }), instruction = h("textarea", { rows: 2 });
  let shown = false, box, message = "", running = false; // box: undefined while the page is read, null when refused
  const inPage = (func, args) => chrome.scripting.executeScript({ target: { tabId }, func, args })
    .then(([read]) => read?.result ?? null, () => null); // a page Chrome does not script
  const open = async (ask) => {
    [shown, box, message, question.value, instruction.value] = [true, undefined, "", ask.selection?.trim() ?? "", ""];
    if (!writes(current())) [box, message] = [null, NOT_WRITTEN];
    redraw();
    if (box === null) return;
    const index = await inPage(markSlot, [null, null, false, true]);
    const field = index === null ? null : (await inPage(readForm, [null, false, false]))?.[index] ?? null;
    box = field && field.type !== "file" ? { index, ...field } : null;
    if (!box) message = field ? FILE : UNLISTED;
    question.value ||= field?.label ?? "";
    redraw();
  };
  const leave = async (draft = null) => {
    shown = false;
    await back(draft);
    redraw();
  };
  const write = async () => {
    if (running || !box) return; // a second click while Drafting runs posts nothing
    const label = question.value.trim(), more = instruction.value.trim();
    if (!label) {
      message = "Écris la question";
      return redraw();
    }
    [running, message] = [true, ""];
    redraw();
    let draft = null;
    try {
      const answered = await call(`/api/applications/${id}/questions`, { field: box.index, label, ...(more ? { instruction: more } : {}) }, "POST");
      if (answered.ok) draft = answered.data;
      else message = typeof answered.data?.detail === "string" ? answered.data.detail : `applAI a refusé (${answered.status}).`;
    } catch {
      message = "applAI ne répond pas : rien n'a changé dans la page.";
    }
    running = false;
    if (!draft) {
      shown = true; // left meanwhile (« ‹ Tout »): the screen comes back with why it failed
      return redraw();
    }
    chrome.runtime.sendMessage({ type: START, applicationId: id, tabId }).catch(() => {});
    await leave(draft);
  };
  const nodes = () => shown ? [head("Nouvelle réponse", () => leave()), h("div", { class: "ask" },
    box === undefined && h("p", { class: "note" }, "Lecture de la page…"),
    box && [
      h("label", { class: "box" }, "Question comprise · corrige-la si besoin", question),
      h("label", { class: "box" }, "Une consigne ? (facultatif)", instruction),
      running ? h("p", { class: "note" }, "Rédaction en cours…") : button("Rédiger et remplir", write, "start"),
      h("p", { class: "note" }, "Ajoutée à la candidature : elle reste dans « Réponses », même si tu recharges la page."),
    ],
    message && h("p", { class: "note" }, message))] : [];
  return { open, nodes };
}
