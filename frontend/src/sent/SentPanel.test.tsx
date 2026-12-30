import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { FormReview, Row } from "../api";
import { aFormReview, aReviewedField, aRow, applicationsRoutes, fakeApi, reviewRoutes } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

const pdf = () => new Response(new Blob(["%PDF-1.7"], { type: "application/pdf" }));
const SENT_AT = "2026-12-02T10:00:00Z";

// jsdom has no object URLs nor clipboard: the browser's part is faked, the API's is not.
const writeText = vi.fn(async () => {});
beforeEach(() => {
  Object.assign(URL, { createObjectURL: () => "blob:http://localhost/file", revokeObjectURL: () => {} });
  Object.assign(navigator, { clipboard: { writeText } });
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  localStorage.clear();
  writeText.mockClear();
  Reflect.deleteProperty(URL, "createObjectURL");
  Reflect.deleteProperty(URL, "revokeObjectURL");
  Reflect.deleteProperty(navigator, "clipboard");
});

/** Camille's application sent by applAI: two questions, a CV and a letter attached, two other fields. */
function sentByApplai(overrides: Partial<FormReview> = {}): FormReview {
  return aFormReview({
    state: "sent",
    fields: [
      aReviewedField({ field: 0, label: "Prénom", type: "text", value: "Camille" }),
      aReviewedField({ field: 1, label: "CV", type: "file", value: null, file: ["cv-camille.pdf"], slots: ["cv"] }),
      aReviewedField({ field: 2, label: "Pourquoi nous ?", type: "textarea", value: "Rempli par applAI.", drafted: "question" }),
      aReviewedField({ field: 3, label: "Votre expérience", type: "textarea", value: "Dix ans de quais.", drafted: "question" }),
      aReviewedField({ field: 4, label: "Lettre", type: "file", value: null, file: ["lettre.pdf"], slots: ["cover_letter"], drafted: "letter" }),
      aReviewedField({ field: 5, label: "Ville", type: "text", value: "Lyon" }),
    ],
    problems: null, has_screenshot: true,
    ...overrides,
  });
}

async function openBoard(
  reviews: Record<number, FormReview>,
  extra: Record<string, unknown> = {},
  language: "fr" | "en" = "fr",
  row: Partial<Row> = {},
) {
  const rows = Object.values(reviews).map((review) =>
    aRow({ id: review.application_id, offer_id: review.application_id, title: review.title, company: review.company, state: "sent", changed_at: SENT_AT, ...row }));
  const calls = fakeApi({
    ...reviewRoutes(),
    ...applicationsRoutes({ sent: rows }),
    ...Object.fromEntries(Object.values(reviews).map((r) => [`GET /api/applications/${r.application_id}/review`, r])),
    "GET /api/applications/1/files/cv": pdf, "GET /api/applications/1/files/cover_letter": pdf,
    ...extra,
  });
  if (language === "en") localStorage.setItem("applai.language", "en");
  const words = language === "en" ? en : fr;
  localStorage.setItem("applai.toggle", "sent");
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: words["nav.applications"] }));
  await screen.findAllByRole("heading", { level: 3 });
  return { calls, words };
}

/** Each row's title, which opens its panel. */
const viewButtons = (words: typeof fr) =>
  within(screen.getByRole("region", { name: words["applications.toggle.sent"] }))
    .getAllByRole("heading", { level: 3 }).map((heading) => within(heading).getByRole("button"));
const panel = () => screen.findByRole("complementary");

describe("the side panel of a sent application", () => {
  it("opens beside the board with the row selected and the offer's title, company and send date, and closes with × or Escape", async () => {
    const { words } = await openBoard({ 1: sentByApplai() });
    const [open] = viewButtons(words) as [HTMLElement];

    fireEvent.click(open);

    const side = within(await panel());
    expect(side.getByRole("heading", { name: "Chef de quai" })).toBeTruthy();
    expect(side.getByText(/Brindille Logistique/)).toBeTruthy();
    expect(side.getByText(/2 déc/)).toBeTruthy();
    expect(screen.getByRole("region", { name: /Envoyées/ })).toBeTruthy(); // the board stays shown
    const row = screen.getByRole("region", { name: /Envoyées/ }).querySelector("li") as HTMLElement;
    expect(row.getAttribute("aria-current")).toBe("true");
    expect(screen.queryByRole("button", { name: words["correct.back"] })).toBeNull(); // not the final-check screen

    fireEvent.click(side.getByRole("button", { name: words["validation.preview.close"] }));
    expect(screen.queryByRole("complementary")).toBeNull();
    expect(row.getAttribute("aria-current")).toBeNull();
    expect(document.activeElement).toBe(open);

    fireEvent.click(open);
    await panel();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("complementary")).toBeNull();
    expect(document.activeElement).toBe(open);
  });

  it("starts with the company and its Glassdoor rating: stars filled to it, a link to the company's page", async () => {
    const glassdoor = { rating: 4.3, url: "https://www.glassdoor.fr/Pr%C3%A9sentation/Travailler-chez-Brindille-Logistique-EI_IE100.11,25.htm" };
    const { words } = await openBoard({ 1: sentByApplai() }, {}, "fr", { glassdoor });
    fireEvent.click(viewButtons(words)[0] as HTMLElement);

    const side = within(await panel());
    const link = side.getByRole("link", { name: "Glassdoor 4,3" });
    expect(link.getAttribute("href")).toBe(glassdoor.url);
    expect(link.getAttribute("target")).toBe("_blank");
    expect(link.getAttribute("rel")).toBe("noopener noreferrer");
    const fills = Array.from(link.querySelectorAll<HTMLElement>("[data-star-fill]")).map((star) => star.style.width);
    expect(fills).toEqual(["100%", "100%", "100%", "100%", "30%"]);
    expect(link.parentElement?.textContent).toMatch(/^Brindille Logistique/);
  });

  it("shows no rating when its company has none", async () => {
    const { words } = await openBoard({ 1: sentByApplai() });
    fireEvent.click(viewButtons(words)[0] as HTMLElement);

    expect(within(await panel()).queryByRole("link", { name: /Glassdoor/ })).toBeNull();
  });

  it("shows another sent application when its row is opened, in the same panel", async () => {
    const other = sentByApplai({ application_id: 2, offer_id: 2, title: "Agent de transit", company: "Quai Nord" });
    const { words } = await openBoard({ 1: sentByApplai(), 2: other });

    fireEvent.click(viewButtons(words)[0] as HTMLElement);
    await within(await panel()).findByText("Rempli par applAI.");
    fireEvent.click(viewButtons(words)[1] as HTMLElement);

    expect(await screen.findByRole("heading", { name: "Agent de transit", level: 2 })).toBeTruthy();
    expect(screen.getAllByRole("complementary")).toHaveLength(1);
    expect(screen.queryByRole("heading", { name: "Chef de quai", level: 2 })).toBeNull();
  });

  it("draws the tabs Réponses with its count, CV, Lettre, Champs and Capture after Entretiens, answers shown first", async () => {
    const { words } = await openBoard({ 1: sentByApplai() });
    fireEvent.click(viewButtons(words)[0] as HTMLElement);

    const tabs = within(await screen.findByRole("tablist")).getAllByRole("tab");
    expect(tabs.map((tab) => tab.textContent)).toEqual(["Entretiens", "Réponses · 2", "CV", "Lettre", "Champs", "Capture"]);
    expect(tabs[1]?.getAttribute("aria-selected")).toBe("true");
    expect(within(screen.getByRole("tabpanel")).getByText("Pourquoi nous ?")).toBeTruthy();
  });

  it("does not draw a tab with nothing to show", async () => {
    const bare = sentByApplai({
      fields: [aReviewedField({ field: 0, label: "Prénom", type: "text", value: "Camille" })], has_screenshot: false,
    });
    const { words } = await openBoard({ 1: bare });
    fireEvent.click(viewButtons(words)[0] as HTMLElement);

    const tabs = within(await screen.findByRole("tablist")).getAllByRole("tab");
    expect(tabs.map((tab) => tab.textContent)).toEqual(["Entretiens", "Champs"]);
    expect(tabs[1]?.getAttribute("aria-selected")).toBe("true");
  });

  it("lists the questions drafting answered with the answer as sent, not as filled, and copies it", async () => {
    const review = sentByApplai({
      send_corrections: [
        { label: "Pourquoi nous ?", filled: "Rempli par applAI.", sent: "Corrigé dans Chrome." },
        { label: "Votre expérience", filled: "Dix ans de quais.", sent: null }, // the tab was not read
      ],
    });
    const { words } = await openBoard({ 1: review });
    fireEvent.click(viewButtons(words)[0] as HTMLElement);

    const answers = within(await screen.findByRole("tabpanel"));
    expect(answers.getByRole("heading", { name: "Pourquoi nous ?" })).toBeTruthy();
    expect(answers.getByText("Corrigé dans Chrome.")).toBeTruthy();
    expect(answers.queryByText("Rempli par applAI.")).toBeNull();
    expect(answers.getByText("Dix ans de quais.")).toBeTruthy();
    fireEvent.click(answers.getAllByRole("button", { name: words["validation.sent.copy"] })[0] as HTMLElement);
    expect(writeText).toHaveBeenCalledWith("Corrigé dans Chrome.");
    expect(await answers.findByRole("button", { name: words["validation.sent.copied"] })).toBeTruthy();
  });

  it.each(["fr", "en"] as const)("says in %s that the fields changed in Chrome could not be read before the send", async (language) => {
    const { words } = await openBoard({ 1: sentByApplai({ send_read_error: "send_not_read" }) }, {}, language);
    fireEvent.click(viewButtons(words)[0] as HTMLElement);

    expect((await within(await panel()).findByRole("note")).textContent).toBe(words["message.send_not_read"]);
  });

  it("lists the questions of an application sent outside applAI from its sent answers", async () => {
    const outside = aFormReview({
      state: "sent", fields: [], problems: null, has_screenshot: false, sent_files: ["cv"],
      answers: {
        letter: "Madame, Monsieur,\n\nJ'ai organisé un quai de 40 portes.", notes: [],
        questions: [{ label: "Pourquoi nous ?", answer: "J'ai organisé un quai de 40 portes." }],
        fields: [{ group: "identity", label: "Prénom", value: "Camille", checked: null, required: true }],
      },
    });
    const { calls } = await openBoard({ 1: outside });
    fireEvent.click(viewButtons(fr)[0] as HTMLElement);

    const tabs = within(await screen.findByRole("tablist")).getAllByRole("tab");
    expect(tabs.map((tab) => tab.textContent)).toEqual(["Entretiens", "Réponses · 1", "CV", "Lettre", "Champs"]);
    expect(within(screen.getByRole("tabpanel")).getByText("J'ai organisé un quai de 40 portes.")).toBeTruthy();
    // a letter pasted in a field is its text, not a PDF
    fireEvent.click(screen.getByRole("tab", { name: "Lettre" }));
    expect(within(screen.getByRole("tabpanel")).getByText("Madame, Monsieur,")).toBeTruthy();
    expect(calls.some((call) => call.path.endsWith("/files/cover_letter"))).toBe(false);
  });

  it("shows the CV and the letter sent as PDFs, each full screen on request", async () => {
    const { words } = await openBoard({ 1: sentByApplai() });
    fireEvent.click(viewButtons(words)[0] as HTMLElement);

    fireEvent.click(await screen.findByRole("tab", { name: "CV" }));
    expect(await within(screen.getByRole("tabpanel")).findByTitle(words["validation.sent.cv"])).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: new RegExp(words["validation.sent.full_screen"]) }));
    expect(within(await screen.findByRole("dialog")).getByTitle(words["validation.sent.cv"])).toBeTruthy();

    // Escape closes the dialog and leaves the panel open
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("complementary")).toBeTruthy();

    fireEvent.click(screen.getByRole("tab", { name: "Lettre" }));
    expect(await within(screen.getByRole("tabpanel")).findByTitle(words["validation.sent.cover_letter"])).toBeTruthy();
  });

  it("shows the other fields in Champs and the screenshot taken before sending in Capture", async () => {
    const { words } = await openBoard({ 1: sentByApplai() });
    fireEvent.click(viewButtons(words)[0] as HTMLElement);

    fireEvent.click(await screen.findByRole("tab", { name: "Champs" }));
    const fields = within(screen.getByRole("tabpanel"));
    expect(fields.getByText("Prénom")).toBeTruthy();
    expect(fields.getByText("Camille")).toBeTruthy();
    expect(fields.getByText("Ville")).toBeTruthy();
    expect(fields.queryByText("Pourquoi nous ?")).toBeNull(); // an answer, in Réponses
    expect(fields.queryByText("CV")).toBeNull(); // a PDF, in CV

    fireEvent.click(screen.getByRole("tab", { name: "Capture" }));
    expect(screen.getByAltText(words["validation.screenshot.alt"]).getAttribute("src")).toBe("/api/applications/1/screenshot");
  });

  it("says when the form review fails to load, leaves the board usable and loads again on the next opening", async () => {
    let answer: () => Response = () => new Response("boom", { status: 500 });
    const { calls, words } = await openBoard({ 1: sentByApplai() }, { "GET /api/applications/1/review": () => answer() });

    fireEvent.click(viewButtons(words)[0] as HTMLElement);

    const alert = await within(await panel()).findByRole("alert");
    expect(alert.textContent).toBe(words["validation.error"]);
    expect(screen.getAllByRole("tab").map((tab) => tab.textContent)).toEqual(["Entretiens"]); // from the row
    expect(screen.getByRole("button", { name: /Envoyées 1/ })).toBeTruthy(); // the board still answers
    expect(viewButtons(words)).toHaveLength(1);

    answer = () => Response.json(sentByApplai());
    fireEvent.click(viewButtons(words)[0] as HTMLElement);

    expect(await screen.findByRole("tab", { name: "Réponses · 2" })).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
    await waitFor(() => expect(calls.filter((c) => c.path === "/api/applications/1/review")).toHaveLength(2));
  });
});
