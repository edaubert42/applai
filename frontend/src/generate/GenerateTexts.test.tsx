import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { aDraft, aRow, anAnswer, applicationsRoutes, fakeApi, reviewRoutes, servicesRoutes } from "../fake-api";
import fr from "../locales/fr.json";

const GENERATE = "POST /api/applications/7/generate";
const REWRITE = "POST /api/applications/7/rewrite";
const DRAFT = "GET /api/applications/7/draft";

const letter = anAnswer({
  id: 1,
  kind: "cover_letter",
  field_index: 0,
  label: "Lettre de motivation",
  text: "Votre entrepôt m’intéresse.\n\nJ’ai organisé les quais.",
  sentences: [],
});
const question = anAnswer({ id: 2, field_index: 1, label: "Pourquoi nous ?", text: "Parce que vos quais sont bien tenus.", sentences: [] });

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  Reflect.deleteProperty(navigator, "clipboard");
});

/** Opens the page of a by-hand application, with this draft already kept. */
async function openPage(routes: Record<string, unknown> = {}, language: "fr" | "en" = "fr", kept = aDraft([])) {
  const calls = fakeApi({
    ...reviewRoutes(),
    ...servicesRoutes(),
    ...applicationsRoutes({
      in_progress: [aRow({ id: 7, offer_id: 7, title: "Data engineer H/F", company: "Pivoine Analytics", by_hand_at: "2026-12-05T09:30:00Z", language })],
    }),
    [DRAFT]: kept,
    ...routes,
  });
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: fr["nav.generate"] }));
  fireEvent.click(await screen.findByRole("button", { name: /Data engineer H\/F/ }));
  await screen.findByRole("region", { name: fr["generate.letter"] });
  return calls;
}

const block = (name: string) => within(screen.getByRole("region", { name }));
const generates = (calls: { method: string; path: string; body: unknown }[]) => calls.filter((c) => c.path.endsWith("/generate")).map((c) => c.body);

function selectPassage(container: HTMLElement, passage: string) {
  const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const index = (node.textContent ?? "").indexOf(passage);
    if (index === -1) continue;
    const range = document.createRange();
    range.setStart(node, index);
    range.setEnd(node, index + passage.length);
    window.getSelection()?.removeAllRanges();
    window.getSelection()?.addRange(range);
    fireEvent.mouseUp(container);
    return;
  }
  throw new Error(`Passage not found: ${passage}`);
}

describe("the offer page's cover letter and answers", () => {
  it("generates the letter with the page's language, then shows its text, « Copier » and the PDF link", async () => {
    const writeText = vi.fn(async () => {});
    Object.assign(navigator, { clipboard: { writeText } });
    const calls = await openPage({ [GENERATE]: aDraft([letter]) }, "en");

    fireEvent.change(screen.getByLabelText(fr["generate.language"]), { target: { value: "fr" } });
    fireEvent.click(block(fr["generate.letter"]).getByRole("button", { name: fr["generate.generate"] }));

    const text = await block(fr["generate.letter"]).findByText("Votre entrepôt m’intéresse.");
    expect(generates(calls)).toEqual([{ kind: "cover_letter", language: "fr" }]);
    expect(text).toBeTruthy();
    fireEvent.click(block(fr["generate.letter"]).getByRole("button", { name: fr["validation.sent.copy"] }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith(letter.text));
    const pdf = block(fr["generate.letter"]).getByRole("link", { name: fr["generate.pdf"] });
    expect(pdf.getAttribute("href")).toBe("/api/applications/7/files/cover_letter");
  });

  it("shows the letter and the answers already kept, and the judge's warnings", async () => {
    await openPage({}, "fr", aDraft([{ ...letter, warnings: ["Phrase sans fait"] }, question]));

    expect(block(fr["generate.letter"]).getByText("J’ai organisé les quais.")).toBeTruthy();
    expect(block(fr["generate.letter"]).getByRole("note").textContent).toContain("Phrase sans fait");
    expect(block(fr["generate.questions"]).getByText("Pourquoi nous ?")).toBeTruthy();
    expect(block(fr["generate.questions"]).getByText("Parce que vos quais sont bien tenus.")).toBeTruthy();
  });

  it.each([
    ["opening_reused", "la lettre commence comme une autre de vos lettres."],
    ["opening_without_company_fact", "l’ouverture ne cite aucun des faits trouvés sur l’entreprise."],
    ["opening_from_offer", "rien de solide trouvé sur l’entreprise : l’ouverture part de l’offre seule, elle est plus faible."],
  ])("says what is wrong with a letter's opening (%s)", async (code, sentence) => {
    await openPage({}, "fr", aDraft([{ ...letter, warnings: [`judge_answer:${code}`] }]));

    const said = block(fr["generate.letter"]).getByRole("note").textContent;
    expect(said).toBe(`À vérifier : ${sentence}`);
  });

  it("sends a question with its limit, and shows its answer under it with « Copier »", async () => {
    const calls = await openPage({ [GENERATE]: aDraft([question]) });
    const questions = block(fr["generate.questions"]);

    fireEvent.change(questions.getByLabelText(fr["generate.question"]), { target: { value: "  Pourquoi nous ?  " } });
    fireEvent.change(questions.getByLabelText(fr["generate.limit"]), { target: { value: "500" } });
    fireEvent.click(questions.getByRole("button", { name: fr["generate.generate"] }));

    await questions.findByText("Parce que vos quais sont bien tenus.");
    expect(generates(calls)).toEqual([{ kind: "question", language: "fr", label: "Pourquoi nous ?", max_chars: 500 }]);
    expect(questions.getByText("Pourquoi nous ?")).toBeTruthy();
    expect(questions.getByRole("button", { name: fr["validation.sent.copy"] })).toBeTruthy();
    expect((questions.getByLabelText(fr["generate.question"]) as HTMLInputElement).value).toBe("");
  });

  it("sends a question without a limit when none is given", async () => {
    const calls = await openPage({ [GENERATE]: aDraft([question]) }, "en");
    const questions = block(fr["generate.questions"]);

    fireEvent.change(questions.getByLabelText(fr["generate.question"]), { target: { value: "Pourquoi nous ?" } });
    fireEvent.click(questions.getByRole("button", { name: fr["generate.generate"] }));

    await questions.findByText("Parce que vos quais sont bien tenus.");
    expect(generates(calls)).toEqual([{ kind: "question", language: "en", label: "Pourquoi nous ?" }]);
  });

  it("sends a remark on a selected passage to the rewrite, and the new text replaces the old", async () => {
    const calls = await openPage({
      [REWRITE]: aDraft([{ ...letter, text: "Votre entrepôt me plaît.\n\nJ’ai organisé les quais." }]),
    }, "fr", aDraft([letter]));
    const area = await block(fr["generate.letter"]).findByRole("region", { name: fr["correct.highlight_area"].replace("{label}", "Lettre de motivation") });

    selectPassage(area, "m’intéresse");
    const bubble = within(screen.getByRole("dialog", { name: fr["correct.remark_bubble"] }));
    fireEvent.change(bubble.getByLabelText(fr["correct.remark_label"]), { target: { value: "Plus direct" } });
    fireEvent.click(bubble.getByRole("button", { name: fr["correct.save"] }));
    fireEvent.click(screen.getByRole("button", { name: fr["correct.rewrite"] }));

    await screen.findByText("Votre entrepôt me plaît.");
    expect(calls.filter((c) => c.path.endsWith("/rewrite")).map((c) => c.body)).toEqual([
      { remarks: [{ answer_id: 1, passage: "m’intéresse", text: "Plus direct", keep: true }] },
    ]);
    expect(screen.queryByText("Votre entrepôt m’intéresse.")).toBeNull();
    expect(document.querySelectorAll("mark")).toHaveLength(0);
  });

  it("shows a failed letter in its block, keeps the previous text, and generates again", async () => {
    let attempt = 0;
    const calls = await openPage({
      [GENERATE]: () => (++attempt === 1 ? Response.json({ detail: "boom" }, { status: 502 }) : aDraft([{ ...letter, text: "Nouvelle lettre." }])),
    }, "fr", aDraft([letter, question]));
    const letterBlock = block(fr["generate.letter"]);

    fireEvent.click(letterBlock.getByRole("button", { name: fr["generate.generate"] }));

    expect((await letterBlock.findByRole("alert")).textContent).toBe(fr["generate.failed"]);
    expect(letterBlock.getByText("J’ai organisé les quais.")).toBeTruthy();
    expect(block(fr["generate.questions"]).queryByRole("alert")).toBeNull();
    expect((letterBlock.getByRole("button", { name: fr["generate.generate"] }) as HTMLButtonElement).disabled).toBe(false);

    fireEvent.click(letterBlock.getByRole("button", { name: fr["generate.generate"] }));

    await letterBlock.findByText("Nouvelle lettre.");
    expect(letterBlock.queryByRole("alert")).toBeNull();
    expect(generates(calls)).toEqual([{ kind: "cover_letter", language: "fr" }, { kind: "cover_letter", language: "fr" }]);
  });

  it("shows a failed question in its block, keeps what was typed and the answer already there, and tries again", async () => {
    let attempt = 0;
    await openPage({
      [GENERATE]: () => (++attempt === 1 ? new Response("bad gateway", { status: 502 }) : aDraft([question, anAnswer({ id: 3, field_index: 2, label: "Votre salaire ?", text: "Selon la grille." })])),
    }, "fr", aDraft([question]));
    const questions = block(fr["generate.questions"]);

    fireEvent.change(questions.getByLabelText(fr["generate.question"]), { target: { value: "Votre salaire ?" } });
    fireEvent.click(questions.getByRole("button", { name: fr["generate.generate"] }));

    expect((await questions.findByRole("alert")).textContent).toBe(fr["generate.failed"]);
    expect((questions.getByLabelText(fr["generate.question"]) as HTMLInputElement).value).toBe("Votre salaire ?");
    expect(questions.getByText("Parce que vos quais sont bien tenus.")).toBeTruthy();

    fireEvent.click(questions.getByRole("button", { name: fr["generate.generate"] }));

    await questions.findByText("Selon la grille.");
    expect(questions.queryByRole("alert")).toBeNull();
  });

  it("disables every button and says so while a run is going, and sends nothing twice", async () => {
    let finish: () => void = () => {};
    const calls = await openPage({
      [GENERATE]: () => new Promise<Response>((resolve) => (finish = () => resolve(Response.json(aDraft([letter]))))),
    });
    const letterBlock = block(fr["generate.letter"]);

    fireEvent.click(letterBlock.getByRole("button", { name: fr["generate.generate"] }));

    const busy = (await letterBlock.findByRole("button", { name: fr["generate.generating"] })) as HTMLButtonElement;
    expect(busy.disabled).toBe(true);
    fireEvent.click(busy);
    const other = block(fr["generate.questions"]).getByRole("button", { name: fr["generate.generate"] }) as HTMLButtonElement;
    expect(other.disabled).toBe(true);
    finish();

    await letterBlock.findByText("J’ai organisé les quais.");
    expect(generates(calls)).toHaveLength(1);
  });

  it("keeps the text and the remark when the rewrite fails, and rewrites again", async () => {
    let attempt = 0;
    await openPage({
      [REWRITE]: () => (++attempt === 1 ? Response.json({ detail: "refused_no_fact" }, { status: 502 }) : aDraft([{ ...letter, text: "Lettre réécrite." }])),
    }, "fr", aDraft([letter]));
    const area = await block(fr["generate.letter"]).findByRole("region", { name: fr["correct.highlight_area"].replace("{label}", "Lettre de motivation") });
    selectPassage(area, "quais");
    const bubble = within(screen.getByRole("dialog", { name: fr["correct.remark_bubble"] }));
    fireEvent.change(bubble.getByLabelText(fr["correct.remark_label"]), { target: { value: "Précis" } });
    fireEvent.click(bubble.getByRole("button", { name: fr["correct.save"] }));

    fireEvent.click(screen.getByRole("button", { name: fr["correct.rewrite"] }));

    expect((await screen.findByRole("alert")).textContent).toBe(fr["correct.rewrite_failed"]);
    expect(screen.getByText("Précis")).toBeTruthy();
    expect(block(fr["generate.letter"]).getByText(/J’ai organisé les/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: fr["correct.rewrite"] }));

    await screen.findByText("Lettre réécrite.");
  });
});
