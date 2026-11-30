import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { aControl, fakeApi, reviewRoutes } from "./fake-api";
import en from "./locales/en.json";
import fr from "./locales/fr.json";

afterEach(() => { vi.unstubAllGlobals(); localStorage.clear(); });

const words = { fr, en };

function openInsights(language: "fr" | "en", control: unknown = aControl()) {
  fakeApi({ ...reviewRoutes(), "GET /api/control": control });
  if (language === "en") localStorage.setItem("applai.language", "en");
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: words[language]["nav.insights"] }));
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

  it("says the numbers could not be loaded when the API fails", async () => {
    openInsights("fr", new Response("settings.yaml: control_window must be", { status: 500 }));

    expect((await screen.findByRole("alert")).textContent).toBe(fr["insights.error"]);
    expect(screen.queryByRole("listitem")).toBeNull();
  });
});
