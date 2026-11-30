import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { aBench, aControl, aCosts, fakeApi, reviewRoutes } from "./fake-api";
import en from "./locales/en.json";
import fr from "./locales/fr.json";

afterEach(() => { vi.unstubAllGlobals(); localStorage.clear(); });

const words = { fr, en };

function openInsights(
  language: "fr" | "en",
  control: unknown = aControl(),
  costs: unknown = aCosts(),
  bench: unknown = aBench(),
) {
  fakeApi({
    ...reviewRoutes(),
    "GET /api/control": control,
    "GET /api/costs": costs,
    "GET /api/bench": bench,
  });
  if (language === "en") localStorage.setItem("applai.language", "en");
  const rendered = render(<App />);
  fireEvent.click(screen.getByRole("button", { name: words[language]["nav.insights"] }));
  return rendered;
}

describe("the Insights tab", () => {
  it("reads À revoir, Candidatures, Insights, Réglages in the nav", () => {
    fakeApi(reviewRoutes());
    render(<App />);

    const nav = within(screen.getByRole("navigation"));
    expect(nav.getAllByRole("button").map((button) => button.textContent)).toEqual([
      "À revoir", "Candidatures", "Insights", "Réglages",
    ]);
  });

  it("shows each level's rate, count and pill, in French", async () => {
    openInsights("fr");

    const offer = await screen.findByRole("listitem", { name: "Offre" });
    expect(within(offer).getByText("5 % · 20 vérifiées")).toBeTruthy();
    expect(within(offer).getByText("Autonome")).toBeTruthy();
    const answers = screen.getByRole("listitem", { name: "Réponses" });
    expect(within(answers).getByText("15 % · 20 vérifiées")).toBeTruthy();
    expect(within(answers).getByText("Tu vérifies")).toBeTruthy();
    const form = screen.getByRole("listitem", { name: "Formulaire" });
    expect(within(form).getByText("0 % · 1 vérifiée")).toBeTruthy();
    expect(within(form).getByText("Pas encore assez")).toBeTruthy();
    const application = screen.getByRole("listitem", { name: "Candidature complète" });
    expect(within(application).getByText("Aucune vérifiée")).toBeTruthy();
    expect(within(application).getByText("Pas encore assez")).toBeTruthy();
    expect(within(offer).getByTitle("Seuil : 10 %")).toBeTruthy();
  });

  it("shows the same in English", async () => {
    openInsights("en");

    const offer = await screen.findByRole("listitem", { name: "Offer" });
    expect(within(offer).getByText("5% · 20 checked")).toBeTruthy();
    expect(within(offer).getByText("Autonomous")).toBeTruthy();
    expect(within(screen.getByRole("listitem", { name: "Answers" })).getByText("You check")).toBeTruthy();
    expect(within(screen.getByRole("listitem", { name: "Full application" })).getByText("Not enough yet")).toBeTruthy();
  });

  it("shows the cost below autonomy: volumes, averages, rewrites and the agents' bars, in French", async () => {
    openInsights("fr");

    const section = await screen.findByRole("region", { name: "Coût" });
    expect(section.compareDocumentPosition(screen.getByRole("region", { name: "Autonomie" }))).toBe(
      Node.DOCUMENT_POSITION_PRECEDING,
    );
    const stat = (name: string) => within(within(section).getByText(name).closest("div") as HTMLElement);
    expect(stat("Offres lues").getByText("10")).toBeTruthy();
    expect(stat("Candidatures préparées").getByText("5")).toBeTruthy();
    expect(stat("Candidatures envoyées").getByText("1")).toBeTruthy();
    expect(stat("Coût total estimé").getByText("1,80 $")).toBeTruthy();
    expect(stat("Par candidature préparée").getByText("0,36 $")).toBeTruthy();
    expect(within(section).getByText("1,4 retouche par candidature, 0,09 $")).toBeTruthy();
    const rows = within(section).getAllByRole("listitem");
    expect(rows.map((row) => row.querySelector("h3")?.textContent)).toEqual(["Rédaction", "Relecture", "Tri"]);
    const [drafting, , triage] = rows as [HTMLElement, HTMLElement, HTMLElement];
    expect(within(drafting).getByText("Opus 5.5")).toBeTruthy();
    expect(within(drafting).getByText("1,50 $")).toBeTruthy();
    expect(within(triage).getByText("0,002 $ par offre lue")).toBeTruthy();
    expect(within(drafting).queryByText(/par offre lue/)).toBeNull();
  });

  it("shows the same in English", async () => {
    openInsights("en");

    const section = await screen.findByRole("region", { name: "Cost" });
    expect(within(section).getByText("Offers read")).toBeTruthy();
    expect(within(section).getByText("$0.36")).toBeTruthy();
    expect(within(section).getByText("1.4 rewrites per application, $0.09")).toBeTruthy();
    expect(within(section).getByText("$0.002 per offer read")).toBeTruthy();
  });

  it("shows zeros, not NaN, when no run has a cost", async () => {
    const none = aCosts({
      offers_read: 0, applications_prepared: 0, applications_sent: 0, total_cost_usd: 0,
      cost_per_application_prepared: 0, triage_cost_per_offer_read: 0, rewrites: 0,
      rewrites_per_application_prepared: 0, rewrite_cost_usd: 0, rewrite_cost_per_application_prepared: 0,
      agents: [],
    });
    openInsights("fr", aControl(), none);

    const section = await screen.findByRole("region", { name: "Coût" });
    expect(within(section).getByText("0 retouche par candidature, 0,00 $")).toBeTruthy();
    expect(within(section).getAllByText("0,00 $")).toHaveLength(2);
    expect(section.textContent).not.toMatch(/NaN|Infinity/);
    expect(within(section).queryByRole("listitem")).toBeNull();
  });

  it("says the costs could not be loaded and still shows autonomy", async () => {
    openInsights("fr", aControl(), new Response("boom", { status: 500 }));

    expect((await screen.findByRole("alert")).textContent).toBe(fr["insights.costs.error"]);
    expect(screen.getByRole("listitem", { name: "Offre" })).toBeTruthy();
    expect(screen.queryByRole("region", { name: "Coût" })).toBeNull();
  });

  it("shows why the candidate corrects below autonomy: decline reasons and answer changes, in French", async () => {
    const control = {
      ...aControl(),
      decline_reasons: [
        { reason: "salary", count: 2 },
        { reason: "location", count: 1 },
      ],
      answer_changes: [
        { before: "passionné par", after: "j'ai réduit", count: 2 },
        { before: "n'hésitez pas", after: null, count: 1 },
      ],
    };
    const { container } = openInsights("fr", control);

    const section = await screen.findByRole("region", { name: "Pourquoi vous corrigez" });
    const autonomy = screen.getByRole("region", { name: "Autonomie" });
    const cost = await screen.findByRole("region", { name: "Coût" });
    expect(section.compareDocumentPosition(autonomy)).toBe(Node.DOCUMENT_POSITION_PRECEDING);
    expect(section.compareDocumentPosition(cost)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);

    const lists = within(section).getAllByRole("list");
    expect(lists).toHaveLength(2);
    const [reasonsList, changesList] = lists as [HTMLElement, HTMLElement];
    expect(within(reasonsList).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "Salaire · 2",
      "Lieu · 1",
    ]);

    const changeItems = within(changesList).getAllByRole("listitem");
    expect(changeItems).toHaveLength(2);
    const [firstChange, secondChange] = changeItems as [HTMLElement, HTMLElement];
    expect(within(firstChange).getByText("« passionné par »").className).toContain("text-muted");
    expect(within(firstChange).getByText(/→ j'ai réduit/)).toBeTruthy();
    expect(within(firstChange).getByText("2")).toBeTruthy();
    expect(within(secondChange).getByText("« n'hésitez pas »").className).toContain("text-muted");
    expect(within(secondChange).getByText(/→ supprimé/)).toBeTruthy();
    expect(within(secondChange).getByText("1")).toBeTruthy();

    expect(container.querySelector(".line-through, del, s, strike")).toBeNull();
  });

  it("shows why the candidate corrects in English", async () => {
    const control = {
      ...aControl(),
      decline_reasons: [
        { reason: "salary", count: 2 },
        { reason: "location", count: 1 },
      ],
      answer_changes: [
        { before: "passionné par", after: "j'ai réduit", count: 2 },
        { before: "n'hésitez pas", after: null, count: 1 },
      ],
    };
    openInsights("en", control);

    const section = await screen.findByRole("region", { name: "Why you correct" });
    const [reasonsList, changesList] = within(section).getAllByRole("list") as [HTMLElement, HTMLElement];
    expect(within(reasonsList).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "Salary · 2",
      "Location · 1",
    ]);
    expect(within(changesList).getByText("“passionné par”")).toBeTruthy();
    expect(within(changesList).getByText(/→ removed/)).toBeTruthy();
  });

  it("shows empty messages when no decline reason or answer change was recorded", async () => {
    openInsights("fr");

    const section = await screen.findByRole("region", { name: "Pourquoi vous corrigez" });
    expect(within(section).getByText(fr["insights.why.declines.none"])).toBeTruthy();
    expect(within(section).getByText(fr["insights.why.changes.none"])).toBeTruthy();
    expect(within(section).queryByRole("listitem")).toBeNull();
  });

  it("says the numbers could not be loaded when the API fails", async () => {
    openInsights("fr", new Response("settings.yaml: control_window must be", { status: 500 }));

    expect((await screen.findByRole("alert")).textContent).toBe(fr["insights.error"]);
    expect(screen.queryByRole("listitem", { name: "Offre" })).toBeNull();
    expect(screen.queryByRole("region", { name: "Pourquoi vous corrigez" })).toBeNull();
  });

  it("shows the Bench entries below cost in French", async () => {
    openInsights("fr");

    const section = await screen.findByRole("region", { name: "Bench" });
    expect(section.compareDocumentPosition(screen.getByRole("region", { name: "Coût" }))).toBe(
      Node.DOCUMENT_POSITION_PRECEDING,
    );
    const rows = within(section).getAllByRole("listitem");
    expect(rows.map((row) => row.querySelector("h3")?.textContent)).toEqual(["Haiku 5.5", "Sonnet 5.5"]);
    const [haiku] = rows as [HTMLElement, HTMLElement];
    expect(within(haiku).getByText("34 offres · 2026-11-30")).toBeTruthy();
    expect(within(haiku).getByText("Rappel 91 %")).toBeTruthy();
    expect(within(haiku).getByText("Précision 85 %")).toBeTruthy();
    expect(within(haiku).getByText("0,002 $ par offre")).toBeTruthy();
    expect(within(haiku).getByTitle("Seuil : 90 %")).toBeTruthy();
  });

  it("shows the Bench section in English, including below threshold and missing precision", async () => {
    const low = aBench({
      triage: [
        { model: "claude-haiku-5-5", cases: 1, runs: 3, recall: 0.5, precision: null, cost_per_offer_usd: 0.002, date: "2026-11-30" },
      ],
    });
    openInsights("en", aControl(), aCosts(), low);

    const section = await screen.findByRole("region", { name: "Bench" });
    expect(within(section).getByText("1 offer · 2026-11-30")).toBeTruthy();
    expect(within(section).getByText("Recall 50%")).toBeTruthy();
    expect(within(section).getByText("Precision —")).toBeTruthy();
    expect(within(section).getByText("$0.002 per offer")).toBeTruthy();
    expect(within(section).getByTitle("Threshold: 90%")).toBeTruthy();
  });

  it("says no measure yet when the bench file has none, in French and English", async () => {
    openInsights("fr", aControl(), aCosts(), aBench({ triage: [] }));
    const frSection = await screen.findByRole("region", { name: "Bench" });
    expect(within(frSection).getByText(fr["insights.bench.empty"])).toBeTruthy();

    cleanup();
    localStorage.clear();
    openInsights("en", aControl(), aCosts(), aBench({ triage: [] }));
    const enSection = await screen.findByRole("region", { name: "Bench" });
    expect(within(enSection).getByText(/no measure yet/i)).toBeTruthy();
  });

  it("says the bench could not be loaded and still shows autonomy", async () => {
    openInsights("fr", aControl(), aCosts(), new Response("boom", { status: 500 }));

    expect((await screen.findByRole("alert")).textContent).toBe(fr["insights.bench.error"]);
    expect(screen.getByRole("listitem", { name: "Offre" })).toBeTruthy();
    expect(screen.queryByRole("region", { name: "Bench" })).toBeNull();
  });
});
