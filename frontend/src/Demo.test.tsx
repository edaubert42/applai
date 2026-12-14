import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "./App";
import { aBench, aControl, aCosts, aFormReview, aRow, aService, applicationsRoutes, fakeApi, reviewRoutes, servicesRoutes } from "./fake-api";
import en from "./locales/en.json";
import fr from "./locales/fr.json";

afterEach(() => { vi.unstubAllGlobals(); localStorage.clear(); });

const words = { fr, en };
const health = (demo: boolean) => ({ status: "ok", database_revision: "0001", demo });
const waiting = [
  aRow({ id: 3, offer_id: 3, title: "Analyste logistique", state: "validated" }),
  aRow({ id: 7, offer_id: 7, title: "Chef de quai", state: "drafted" }),
];

function renderApp(demo: boolean, language: "fr" | "en" = "fr", routes: Record<string, unknown> = {}) {
  const calls = fakeApi({
    ...reviewRoutes(),
    ...applicationsRoutes({ waiting }),
    "GET /api/health": health(demo),
    "GET /api/applications/3/review": aFormReview({ application_id: 3, offer_id: 3, title: "Analyste logistique", state: "validated" }),
    "GET /api/control": aControl(),
    "GET /api/costs": aCosts(),
    "GET /api/bench": aBench(),
    ...routes,
  });
  if (language === "en") localStorage.setItem("applai.language", "en");
  render(<App />);
  return calls;
}

const heading1 = (name: string) => screen.findByRole("heading", { level: 1, name });

describe("the demo", () => {
  it.each(["fr", "en"] as const)("shows a banner on every page, in %s", async (language) => {
    const w = words[language];
    renderApp(true, language);

    for (const page of ["review", "applications", "insights", "settings"] as const) {
      fireEvent.click(screen.getByRole("button", { name: w[`nav.${page}`] }));
      await heading1(w[`nav.${page}`]);
      expect((await screen.findByRole("note")).textContent).toBe(w["demo.banner"]);
      if (page === "insights") {
        expect(await screen.findAllByRole("listitem", { name: /./ })).toHaveLength(4); // the four levels
        expect(screen.queryByRole("alert")).toBeNull();
      }
    }
    expect(w["demo.banner"]).toBe(language === "fr" ? "Démo" : "Demo");
  });

  it("shows no banner outside the demo", async () => {
    const calls = renderApp(false);
    await heading1(fr["nav.review"]);

    expect(calls.map((call) => call.path)).toContain("/api/health");
    expect(screen.queryByRole("note")).toBeNull();
  });

  it("shows no banner when the health check fails, and the app still works", async () => {
    renderApp(false, "fr", { "GET /api/health": new Response("down", { status: 500 }) });

    await heading1(fr["nav.review"]);
    expect(screen.queryByRole("note")).toBeNull();
  });

  it("opens on Offres, not on a trace", async () => {
    renderApp(true);

    await heading1(fr["nav.review"]);
    expect(screen.getByRole("button", { name: fr["nav.review"] }).getAttribute("aria-current")).toBe("page");
    expect(screen.queryByRole("heading", { name: fr["trace.title"] })).toBeNull();
  });

  it("shows no services chip in the demo, which watches nothing", async () => {
    const down = servicesRoutes({ sites: [aService({ id: "extension", state: "red" })] });
    renderApp(false, "fr", down);
    expect(await screen.findByText("1 en panne")).toBeTruthy();
    cleanup();

    renderApp(true, "fr", down);
    await heading1(fr["nav.review"]);
    await screen.findByRole("note");
    expect(screen.queryByText("1 en panne")).toBeNull();
  });

  it("opens on Offres outside the demo", async () => {
    renderApp(false);

    await heading1(fr["nav.review"]);
    expect(screen.queryByRole("heading", { name: fr["trace.title"] })).toBeNull();
  });

  async function openValidation(w: typeof fr | typeof en) {
    fireEvent.click(await screen.findByRole("button", { name: w["nav.applications"] }));
    fireEvent.click(await screen.findByRole("button", { name: w["validation.open"] }));
    await screen.findByRole("heading", { name: "Analyste logistique" });
  }

  it.each(["fr", "en"] as const)("hides the send and send-authorization buttons, in %s", async (language) => {
    const w = words[language];
    renderApp(true, language);
    await openValidation(w);

    expect(screen.getByRole("button", { name: w["validation.resume"] })).toBeTruthy();
    for (const name of ["validation.all_good", "validation.send_authorized", "validation.mark_sent"] as const) {
      expect(screen.queryByRole("button", { name: w[name] })).toBeNull();
    }
  });

  it.each([true, false])("shows « Rouvrir les réponses » on a reviewed application only outside the demo (demo: %s)", async (demo) => {
    renderApp(demo, "fr", {
      ...applicationsRoutes({ waiting: [aRow({ id: 3, offer_id: 3, title: "Analyste logistique", state: "reviewed" })] }),
      "GET /api/applications/3/review": aFormReview({ application_id: 3, offer_id: 3, title: "Analyste logistique", state: "reviewed" }),
    });
    await openValidation(fr);

    expect(screen.queryAllByRole("button", { name: fr["validation.reopen"] })).toHaveLength(demo ? 0 : 1);
  });

  it("still shows the send buttons outside the demo", async () => {
    renderApp(false);
    fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));
    fireEvent.click(await screen.findByRole("button", { name: fr["validation.open"] }));
    await screen.findByRole("heading", { name: "Analyste logistique" });

    expect(screen.getByRole("button", { name: fr["validation.all_good"] })).toBeTruthy();
    expect(screen.getByRole("button", { name: fr["validation.mark_sent"] })).toBeTruthy();
  });
});
