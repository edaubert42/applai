import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { Answer, Draft } from "../api";
import { aCvChange, aDraft, aRow, anAnswer, applicationsRoutes, fakeApi, reviewRoutes } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  localStorage.clear();
});

const DRAFT = "GET /api/applications/1/draft";
const second = anAnswer({
  id: 2,
  kind: "cover_letter",
  field_index: 1,
  label: "Lettre de motivation",
  sentences: [],
  text: "Votre quai m’intéresse.",
});
const answers: Answer[] = [anAnswer({ status: "accepted" }), second];
const running = aDraft(answers, { cv_tailoring: true, cv_warning: "cv_untailored: 1 em or en dash found" });
const ended = aDraft(answers, { cv_tailoring: false, cv_photo: "with", cv_changes: [aCvChange()] });
const written: Draft = { ...running }; // a call's draft: only a read of it says cv_tailoring
delete written.cv_tailoring;

const reads = (calls: { method: string; path: string }[]) =>
  calls.filter((c) => c.method === "GET" && c.path.endsWith("/draft")).length;
const later = (ms = 3000) => act(() => vi.advanceTimersByTimeAsync(ms));
const validate = () => screen.queryByRole("button", { name: fr["correct.validate"] });
const adapting = () => screen.queryByRole("status");
const answerNamed = (name: string) => within(screen.getByRole("article", { name }));

/** The Correct screen opened while the tailoring runs; served.draft is what the next read gets. */
async function openRunning(routes: Record<string, unknown> = {}, language: "fr" | "en" = "fr") {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const served: { draft: Draft | Promise<Draft> | number } = { draft: running };
  const read = () =>
    typeof served.draft === "number" ? new Response("down", { status: served.draft }) : served.draft;
  const calls = fakeApi({
    ...reviewRoutes(),
    ...applicationsRoutes({ waiting: [aRow()] }),
    [DRAFT]: read,
    ...routes,
  });
  if (language === "en") localStorage.setItem("applai.language", "en");
  render(<App />);
  const words = language === "en" ? en : fr;
  fireEvent.click(screen.getByRole("button", { name: words["nav.applications"] }));
  fireEvent.click(await screen.findByRole("button", { name: words["correct.open"] }));
  await screen.findByRole("heading", { name: "Chef de quai" });
  return { calls, served, words };
}

describe("the Correct screen while the CV is adapted again", () => {
  it.each(["fr", "en"] as const)("says so, offers no Validate and reads the draft again, in %s", async (language) => {
    const { calls, words } = await openRunning({}, language);

    expect(adapting()?.textContent).toBe(words["correct.tailoring"]);
    expect(screen.queryByRole("button", { name: words["correct.validate"] })).toBeNull();
    expect(reads(calls)).toBe(1);
    await later();
    await later();
    expect(reads(calls)).toBe(3);
  });

  it("shows the new CV changes once it ends, keeps the answer being typed, and stops reading", async () => {
    const { calls, served } = await openRunning();
    const letter = answerNamed("Lettre de motivation");
    fireEvent.click(letter.getByRole("button", { name: fr["correct.edit"] }));
    fireEvent.change(letter.getByLabelText(fr["correct.edit_text"]), { target: { value: "Je tape encore." } });

    served.draft = ended;
    await later();

    expect(screen.getByText("Réduit les retards de livraison de 20 %.")).toBeTruthy();
    expect(screen.queryByText(/1 em or en dash/)).toBeNull();
    expect(adapting()).toBeNull();
    expect(validate()).not.toBeNull();
    expect((letter.getByLabelText(fr["correct.edit_text"]) as HTMLTextAreaElement).value).toBe("Je tape encore.");
    const before = reads(calls);
    await later(9000);
    expect(reads(calls)).toBe(before);
  });

  it("shows the failure once it ends", async () => {
    const { served } = await openRunning();

    served.draft = { ...running, cv_tailoring: false, draft_error: "agent cv_tailoring failed: timeout" };
    await later();

    expect(screen.getByText(/agent cv_tailoring failed: timeout/)).toBeTruthy();
    expect(adapting()).toBeNull();
    expect(validate()).not.toBeNull();
  });

  it("says a read failed, keeps reading, and stops saying it once applAI is back from a restart", async () => {
    const { served } = await openRunning();

    served.draft = 502;
    await later();
    expect(screen.getByRole("alert").textContent).toBe(fr["correct.error"]);
    expect(adapting()).not.toBeNull();
    expect(validate()).toBeNull();

    served.draft = { ...running, cv_tailoring: false };
    await later();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(adapting()).toBeNull();
    expect(validate()).not.toBeNull();
  });

  it("keeps saying it after a title line set meanwhile", async () => {
    await openRunning({ "POST /api/applications/1/cv/headline": { ...written, cv_headline: "Data lead" } });
    const block = within(screen.getByRole("region", { name: fr["cv.title"] }));

    fireEvent.click(block.getByRole("button", { name: fr["cv.headline_edit"] }));
    fireEvent.change(block.getByLabelText(fr["cv.headline"]), { target: { value: "Data lead" } });
    fireEvent.click(block.getByRole("button", { name: fr["correct.save"] }));

    expect(await block.findByText("Data lead")).toBeTruthy();
    expect(adapting()).not.toBeNull();
    expect(validate()).toBeNull();
  });

  it("keeps saying it after a rewrite meanwhile", async () => {
    const rewritten = { ...written, answers: [anAnswer({ text: "Nouveau texte." }), second] };
    await openRunning({ "POST /api/applications/1/rewrite": rewritten });

    fireEvent.change(screen.getByLabelText(fr["correct.instruction_label"]), { target: { value: "Plus court." } });
    fireEvent.click(screen.getByRole("button", { name: fr["correct.rewrite"] }));

    expect(await screen.findByText("Nouveau texte.")).toBeTruthy();
    expect(adapting()).not.toBeNull();
    expect(validate()).toBeNull();
  });

  it("drops a read sent before a decision made meanwhile", async () => {
    const { served } = await openRunning({
      "POST /api/applications/1/draft/2": { ...second, status: "accepted" },
    });
    let release: (draft: Draft) => void = () => {};
    served.draft = new Promise<Draft>((resolve) => (release = resolve));
    await later();

    const letter = answerNamed("Lettre de motivation");
    fireEvent.click(letter.getByRole("button", { name: fr["correct.accept"] }));
    await letter.findByText(fr["correct.status.accepted"]);
    await act(async () => release(running));

    expect(letter.getByText(fr["correct.status.accepted"])).toBeTruthy();
  });

  it("drops a read that lands with a decision, before the screen is redrawn", async () => {
    let decide: (answer: Answer) => void = () => {};
    const { served } = await openRunning({
      "POST /api/applications/1/draft/2": new Promise<Answer>((resolve) => (decide = resolve)),
    });
    let release: (draft: Draft) => void = () => {};
    served.draft = new Promise<Draft>((resolve) => (release = resolve));
    await later();

    const letter = answerNamed("Lettre de motivation");
    fireEvent.click(letter.getByRole("button", { name: fr["correct.accept"] }));
    await act(async () => {
      decide({ ...second, status: "accepted" });
      release(running);
    });

    expect(letter.getByText(fr["correct.status.accepted"])).toBeTruthy();
  });
});
