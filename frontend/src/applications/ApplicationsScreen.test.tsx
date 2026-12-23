import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { aRow, applicationsRoutes, fakeApi, reviewRoutes } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const fill = (template: string, values: Record<string, string | number>) =>
  template.replace(/\{(\w+)\}/g, (_, name: string) => String(values[name]));

const groups = {
  in_progress: [aRow({ id: 3, offer_id: 3, title: "Assistant douane", state: "filled" })],
  waiting: [
    aRow(),
    aRow({ id: 2, offer_id: 2, title: "Analyste logistique", state: "form_checked" }),
  ],
  sent: [aRow({ id: 4, offer_id: 4, title: "Agent de transit", state: "sent" })],
  dropped: [],
  archived: [],
};

async function openScreen(
  routes: Parameters<typeof fakeApi>[0] = applicationsRoutes(groups),
  language: "fr" | "en" = "fr",
) {
  const calls = fakeApi({ ...reviewRoutes(), ...routes });
  if (language === "en") localStorage.setItem("applai.language", "en"); // as chosen on Réglages
  render(<App />);
  const nav = language === "en" ? en["nav.applications"] : fr["nav.applications"];
  fireEvent.click(screen.getByRole("button", { name: nav }));
  await screen.findAllByRole("region");
  return calls;
}

// What the server says blocks a row (applai.applications.Cause), one per row.
const noForm = { code: "no_form", count: null } as const;
const stepFailed = { code: "step_failed", count: null } as const;

const groupNamed =(name: string) => within(screen.getByRole("region", { name }));

describe("the Applications dashboard", () => {
  it("shows the board last read at once when its tab is opened again, then what changed since", async () => {
    let answer: (board: unknown) => void = () => {};
    let board: unknown = applicationsRoutes(groups)["GET /api/applications"];
    await openScreen({ ...applicationsRoutes(groups), "GET /api/applications": () => board });
    fireEvent.click(screen.getByRole("button", { name: fr["nav.insights"] }));
    board = new Promise((resolve) => (answer = resolve));

    fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));

    expect(screen.queryByText(fr["screen.loading"])).toBeNull();
    expect(screen.getByText("Agent de transit")).toBeTruthy();
    await act(async () => answer({ ...applicationsRoutes()["GET /api/applications"], sent: [aRow({ id: 9, offer_id: 9, title: "Cariste", state: "sent" })] }));
    expect(screen.getByText("Cariste")).toBeTruthy();
    expect(screen.queryByText("Agent de transit")).toBeNull();
  });

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("lists the four groups with their rows, in %s", async (language, words) => {
    await openScreen(undefined, language);

    for (const [group, count] of [["in_progress", 3], ["sent", 1], ["dropped", 0], ["archived", 0]] as const) {
      expect(screen.getByRole("region", { name: fill(words[`applications.group.${group}`], { n: count }) })).toBeTruthy();
    }
    expect(screen.queryByText(/^(En attente de vous|Waiting for you)/)).toBeNull();
    const rows = groupNamed(fill(words["applications.group.in_progress"], { n: 3 })).getAllByRole("listitem");
    expect(rows).toHaveLength(3);
    // the next-step label already says it is the owner's turn: no second mark
    expect(screen.queryByText(words["applications.your_turn"])).toBeNull();
    const first = within(rows[0] as HTMLElement);
    expect(first.getByRole("heading", { name: "Chef de quai" })).toBeTruthy();
    expect(first.getByText("Brindille Logistique")).toBeTruthy();
    expect(first.getByText(words["applications.state.drafted"])).toBeTruthy();
    expect(first.getByText(new Date("2026-11-20T09:30:00Z").toLocaleString(language, {
      day: "numeric", month: "short", hour: "2-digit", minute: "2-digit",
    }))).toBeTruthy();
    expect(first.getByRole("link", { name: words["applications.offer"] }).getAttribute("href")).toBe(
      "https://jobs.example.org/brindille-logistique/chef-de-quai",
    );
    expect(within(rows[1] as HTMLElement).getByText(words["applications.state.form_checked"])).toBeTruthy();
    expect(groupNamed(fill(words["applications.group.dropped"], { n: 0 })).getByText(words["applications.none"])).toBeTruthy();
  });

  it("lists in progress the latest change first, your turn or not", async () => {
    await openScreen(applicationsRoutes({
      waiting: [aRow({ changed_at: "2026-11-20T09:30:00Z" }), aRow({ id: 2, offer_id: 2, title: "Analyste logistique", changed_at: "2026-11-18T08:00:00Z" })],
      in_progress: [aRow({ id: 3, offer_id: 3, title: "Assistant douane", state: "filled", changed_at: "2026-11-22T10:00:00Z" })],
    }));

    const rows = groupNamed(fill(fr["applications.group.in_progress"], { n: 3 })).getAllByRole("heading", { level: 3 });
    expect(rows.map((row) => row.textContent)).toEqual(["Assistant douane", "Chef de quai", "Analyste logistique"]);
  });

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("shows the current step's action on the row and the other actions in a closed menu, in %s", async (language, words) => {
    await openScreen(undefined, language);
    const waiting = groupNamed(fill(words["applications.group.in_progress"], { n: 3 }));
    const [drafted, checked] = waiting.getAllByRole("listitem").map((row) => within(row as HTMLElement));
    const inMenu = (element: HTMLElement) => element.closest("li details");

    expect(inMenu(drafted!.getByRole("button", { name: words["correct.open"] }))).toBeNull();
    expect(inMenu(checked!.getByRole("button", { name: words["validation.open"] }))).toBeNull();
    const menu = drafted!.getByLabelText(words["applications.more"]).closest("details") as HTMLDetailsElement;
    expect(menu.open).toBe(false);
    for (const action of [
      drafted!.getByRole("link", { name: words["applications.offer"] }),
      drafted!.getByRole("button", { name: words["trace.open"] }),
      drafted!.getByRole("button", { name: words["applications.sent_outside.open"] }),
      drafted!.getByRole("button", { name: words["validation.drop"] }),
    ]) {
      expect(inMenu(action)).toBe(menu);
    }
  });

  it("keeps the API's order inside a group", async () => {
    await openScreen();

    const titles = groupNamed(fill(fr["applications.group.in_progress"], { n: 3 }))
      .getAllByRole("heading", { level: 3 })
      .map((heading) => heading.textContent);

    expect(titles).toEqual(["Chef de quai", "Analyste logistique", "Assistant douane"]);
  });

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("marks your turn on a row whose next step a blocking cause hides, in %s", async (language, words) => {
    const blocked = aRow({ state: "drafted", cause: { code: "questions_missing", count: 2 } });
    await openScreen(applicationsRoutes({ waiting: [blocked], in_progress: groups.in_progress }), language);

    const [mine, agents] = groupNamed(fill(words["applications.group.in_progress"], { n: 2 }))
      .getAllByRole("listitem")
      .map((row) => within(row as HTMLElement));
    expect(mine!.getByText(words["applications.your_turn"])).toBeTruthy();
    expect(agents!.queryByText(words["applications.your_turn"])).toBeNull();
  });

  it("keeps in progress, interviews, exchanges, sent and refused open, and folds dropped and archived", async () => {
    await openScreen();

    const open = Object.fromEntries(
      screen.getAllByRole("region").map((region) => [region.getAttribute("aria-labelledby"), region.querySelector("details")?.open]),
    );
    expect(open).toEqual({
      "group-in_progress": true, "group-interviews": true, "group-exchanges": true, "group-sent": true, "group-refused": true,
      "group-dropped": false, "group-archived": false,
    });
  });

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("marks each application with its one method pill, in %s", async (language, words) => {
    const notion = aRow({ id: null, offer_id: 9, title: "Gestionnaire de flotte", state: "Candidature envoyée", origin: "old_workflow" });
    const outside = aRow({ id: 10, offer_id: 10, title: "Cariste", state: "sent", sent_outside: true, fast_apply_at: "2026-12-03T09:30:00Z" });
    const copilot = aRow({ id: 11, offer_id: 11, title: "Magasinier", state: "filled", copilot_at: "2026-12-04T09:30:00Z" });
    const express = aRow({ id: 12, offer_id: 12, title: "Agent de transit", state: "drafted", fast_apply_at: "2026-12-03T09:30:00Z" });
    const standard = aRow({ id: 13, offer_id: 13, title: "Chef de quai", state: "drafted" });
    const byHand = aRow({
      id: 14, offer_id: 14, title: "Préparateur de commandes", state: "sent", sent_outside: true,
      by_hand_at: "2026-12-05T09:30:00Z",
    });
    await openScreen(
      applicationsRoutes({ in_progress: [copilot, express, standard], sent: [notion, outside, byHand] }),
      language,
    );

    const row = (title: string) => within(screen.getByText(title).closest("li") as HTMLElement);
    const pills = [
      words["applications.method.outside"],
      words["applications.method.by_hand"],
      words["applications.method.copilot"],
      words["applications.fast_apply.mark"],
      words["applications.method.applai"],
    ];
    const shown = (title: string) => pills.filter((label) => row(title).queryByText(label) !== null);

    expect(shown("Gestionnaire de flotte")).toEqual([words["applications.method.outside"]]);
    expect(row("Gestionnaire de flotte").getByText("Candidature envoyée")).toBeTruthy();
    expect(shown("Cariste")).toEqual([words["applications.method.outside"]]);
    expect(shown("Magasinier")).toEqual([words["applications.method.copilot"]]);
    expect(shown("Agent de transit")).toEqual([words["applications.fast_apply.mark"]]);
    expect(shown("Chef de quai")).toEqual([words["applications.method.applai"]]);
    expect(shown("Préparateur de commandes")).toEqual([words["applications.method.by_hand"]]);
  });

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("treats a Notion offer taken over by an application as an applAI application, in %s", async (language, words) => {
    const taken = aRow({
      id: 15, offer_id: 15, title: "Planificateur", state: "filled", origin: "old_workflow",
      copilot_at: "2026-12-04T09:30:00Z",
    });
    await openScreen(applicationsRoutes({ in_progress: [taken] }), language);

    const row = within(screen.getByText("Planificateur").closest("li") as HTMLElement);
    expect(row.getByText(words["applications.method.copilot"])).toBeTruthy();
    expect(row.queryByText(words["applications.method.outside"])).toBeNull();
    expect(row.getByText(words["applications.state.filled"])).toBeTruthy();
    expect(row.queryAllByText(/./, { selector: "[data-step]" })).toHaveLength(5);
  });

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("shows the 5 named steps with the current one marked for screen readers, in %s", async (language, words) => {
    const names = ["form", "texts", "fill", "check", "send"] as const;
    const stateOfStep = [
      ["created", "form_captured"],
      ["drafted"],
      ["answers_checked", "filled"],
      ["reviewed", "form_checked"],
      ["validated"],
    ];
    const states = stateOfStep.flat();
    const rows = states.map((state, index) => aRow({ id: index + 1, offer_id: index + 1, title: `Offre ${state}`, state }));
    await openScreen(applicationsRoutes({ in_progress: rows }), language);

    for (const [current, step] of stateOfStep.entries()) {
      for (const state of step) {
        const row = within(screen.getByText(`Offre ${state}`).closest("li") as HTMLElement);
        const marked = row.getAllByText(/./, { selector: "[data-step]" });
        expect(marked.map((mark) => mark.textContent)).toEqual(names.map((name) => words[`applications.step.${name}`]));
        expect(marked.map((mark) => mark.dataset.step)).toEqual(
          names.map((_, index) => (index < current ? "done" : index === current ? "current" : "next")),
        );
        expect(marked.map((mark) => mark.getAttribute("aria-current"))).toEqual(
          names.map((_, index) => (index === current ? "step" : null)),
        );
      }
    }
  });

  it("shows the company's logo on its row, its initials when it has none", async () => {
    const withLogo = aRow({ id: 1, offer_id: 1, title: "Chef de quai", state: "sent", logo: "brindille-logistique.png" });
    const without = aRow({ id: 2, offer_id: 2, title: "Magasinier", state: "drafted" });
    await openScreen(applicationsRoutes({ sent: [withLogo], waiting: [without] }));

    const row = (title: string) => within(screen.getByText(title).closest("li") as HTMLElement);
    expect(row("Chef de quai").getByRole("img").getAttribute("src")).toBe("/api/logos/brindille-logistique.png");
    expect(row("Magasinier").queryByRole("img")).toBeNull();
  });

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("shows why the form was not found and sends a pasted URL, in %s", async (language, words) => {
    const error = words["applications.cause.no_form"];
    const created = aRow({ id: 7, offer_id: 7, state: "created", form_url_error: "page_http:403", cause: noForm });
    const lever = "https://jobs.lever.co/brindille-logistique/chef-de-quai";
    const calls = fakeApi({
      ...reviewRoutes(),
      ...applicationsRoutes({ in_progress: [created] }),
      "PUT /api/applications/7/form-url": { form_url: lever, form_url_error: null },
    });
    if (language === "en") localStorage.setItem("applai.language", "en"); // as chosen on Réglages
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: words["nav.applications"] }));
    const row = within(await screen.findByRole("listitem"));

    expect(row.getByText(error)).toBeTruthy();
    expect(row.queryByText(/403/)).toBeNull(); // the raw error is the Trace's
    fireEvent.change(row.getByLabelText(words["applications.form_url.label"]), { target: { value: lever } });
    fireEvent.click(row.getByRole("button", { name: words["applications.form_url.save"] }));

    const link = await row.findByRole("link", { name: words["applications.form"] });
    expect(link.getAttribute("href")).toBe(lever);
    expect(row.queryByText(error)).toBeNull(); // the line goes once the URL is saved
    expect(calls.filter((call) => call.method === "PUT")).toEqual([
      { method: "PUT", path: "/api/applications/7/form-url", body: { url: lever } },
    ]);
  });

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("says a created card's form has no field and keeps the paste box, in %s", async (language, words) => {
    const page = "https://jobs.lever.co/brindille-logistique/chef-de-quai";
    const empty = aRow({ id: 7, offer_id: 7, state: "created", form_url: page, form_url_error: "form_no_field", cause: noForm });
    await openScreen(applicationsRoutes({ in_progress: [empty] }), language);

    const row = within(await screen.findByRole("listitem"));
    expect(row.getByText(words["applications.cause.no_form"])).toBeTruthy();
    expect(row.queryByText(words["message.form_no_field"])).toBeNull();
    expect(row.getByLabelText(words["applications.form_url.label"])).toBeTruthy();
    expect(row.getByRole("button", { name: words["applications.form_url.save"] })).toBeTruthy();
  });

  it.each([
    ["fr", fr, "click_no_form"],
    ["en", en, "click_no_form"],
    ["fr", fr, "click_sign_in_needed"],
    ["en", en, "click_sign_in_needed"],
  ] as const)("words a « Postuler » click that found no form and keeps the paste box, in %s: %s", async (language, words, code) => {
    await openScreen(applicationsRoutes({ in_progress: [aRow({ id: 7, offer_id: 7, state: "created", form_url_error: code, cause: noForm })] }), language);

    const row = within(await screen.findByRole("listitem"));
    expect(row.getByText(words["applications.cause.no_form"])).toBeTruthy();
    expect(row.queryByText(words[`message.${code}`])).toBeNull();
    expect(row.getByLabelText(words["applications.form_url.label"])).toBeTruthy();
    expect(row.getByRole("button", { name: words["applications.form_url.save"] })).toBeTruthy();
  });

  it("offers neither the paste box nor Retry on a created card taken over by hand", async () => {
    // its reader failed before the take-over, and a generation failed since: the server's step_failed
    const taken = aRow({
      id: 7, offer_id: 7, state: "created", by_hand_at: "2026-12-09T09:30:00Z", form_url: "https://jobs.lever.co/brindille-logistique/chef-de-quai",
      form_url_error: "form_not_allowed", form_agent_error: "form_agent_failed", draft_error: "agent drafting failed: timeout", cause: stepFailed,
    });
    await openScreen(applicationsRoutes({ in_progress: [taken] }), "fr");

    const row = within(await screen.findByRole("listitem"));
    expect(row.queryByLabelText(fr["applications.form_url.label"])).toBeNull();
    expect(row.queryByRole("button", { name: fr["applications.retry"] })).toBeNull();
    expect(row.getByText(fr["applications.method.by_hand"])).toBeTruthy();
  });

  it("still offers to paste another URL on a created card whose form URL has no error", async () => {
    const waiting = aRow({ id: 7, offer_id: 7, state: "created", form_url: "https://jobs.lever.co/brindille-logistique/chef-de-quai" });
    await openScreen(applicationsRoutes({ in_progress: [waiting] }), "fr");

    const row = within(await screen.findByRole("listitem"));
    expect(row.getByLabelText(fr["applications.form_url.label"])).toBeTruthy();
    expect(row.queryByRole("alert")).toBeNull();
  });

  it("stays one column on a phone: stacked groups, wrapping rows, no grid", async () => {
    await openScreen();

    const regions = screen.getAllByRole("region");
    const container = regions[0]?.parentElement as HTMLElement;
    expect(regions.every((region) => region.parentElement === container)).toBe(true);
    expect(container.className).not.toMatch(/\b(grid|columns|flex-row)\b|(?:grid-cols|columns)-/);
    for (const row of screen.getAllByRole("listitem")) expect(row.className).toContain("flex-wrap");
  });

  it("tells the candidate when the applications could not be loaded", async () => {
    fakeApi(reviewRoutes());
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));

    expect((await screen.findByRole("alert")).textContent).toBe(fr["applications.error"]);
  });

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("says Claude in Chrome is not connected on a row waiting on Filling, in place of its other line, with Relancer, in %s", async (language, words) => {
    const waiting = aRow({ id: 8, offer_id: 8, state: "answers_checked" });
    const errored = aRow({ id: 9, offer_id: 9, title: "Chef de produit", state: "answers_checked", fill_error: "form not loaded", cause: stepFailed });
    const post = vi.spyOn(window, "postMessage");
    await openScreen(
      {
        ...applicationsRoutes({ in_progress: [waiting, errored] }),
        "GET /api/browser/status": { connected: false, last_asked_at: null },
      },
      language,
    );

    const rows = groupNamed(fill(words["applications.group.in_progress"], { n: 2 })).getAllByRole("listitem");
    for (const row of rows) {
      const line = within(row as HTMLElement);
      expect(line.getByRole("alert").textContent).toBe(words["applications.cause.chrome"]);
      expect(line.getAllByRole("alert")).toHaveLength(1);
      expect(line.queryByText(words["applications.cause.step_failed"])).toBeNull();
      expect(line.queryByText(/form not loaded/)).toBeNull();
    }
    expect(fr["applications.cause.chrome"]).toBe("Claude in Chrome n’est pas connecté");
    fireEvent.click(within(rows[0] as HTMLElement).getByRole("button", { name: words["services.reload"] }));
    expect(post).toHaveBeenCalledWith({ type: "applai-reload" }, window.location.origin); // the extension reloads, nothing else
  });

  it("shows no extension message in the demo, whose fills are replayed", async () => {
    const waiting = aRow({ id: 8, offer_id: 8, state: "answers_checked" });
    const calls = await openScreen({
      ...applicationsRoutes({ in_progress: [waiting] }),
      "GET /api/browser/status": { connected: false, last_asked_at: null },
      "GET /api/health": { status: "ok", database_revision: "0001", demo: true },
    });

    await waitFor(() => expect(calls.map((call) => call.path)).toContain("/api/browser/status"));
    await new Promise((resolve) => setTimeout(resolve, 50)); // the answers are applied
    expect(screen.queryByText(fr["applications.cause.chrome"])).toBeNull();
  });

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("shows whether a filled form's tab is open, closed, or says nothing when unknown, in %s", async (language, words) => {
    const open = aRow({ id: 1, offer_id: 1, title: "Chef de quai", state: "filled", tab_open: true });
    const closed = aRow({ id: 2, offer_id: 2, title: "Magasinier", state: "reviewed", tab_open: false });
    const unknown = aRow({ id: 3, offer_id: 3, title: "Cariste", state: "validated", tab_open: null });
    await openScreen(applicationsRoutes({ in_progress: [open], waiting: [closed, unknown] }), language);

    const [closedRow, unknownRow, openRow] = groupNamed(fill(words["applications.group.in_progress"], { n: 3 }))
      .getAllByRole("listitem")
      .map((row) => within(row as HTMLElement));
    expect(openRow!.getByText(words["applications.tab.open"])).toBeTruthy();
    expect(closedRow!.getByText(words["applications.tab.closed"])).toBeTruthy();
    expect(unknownRow!.queryByText(/^(Tab|Onglet) /)).toBeNull();
  });

  it("shows where the agent filling in Chrome stands on each application, in French", async () => {
    const waiting = aRow({ id: 1, offer_id: 1, title: "Chef de quai", state: "answers_checked", agent_state: "waiting" });
    const running = aRow({ id: 2, offer_id: 2, title: "Magasinier", state: "answers_checked", running: "form_filler", agent_state: "running" });
    const toValidate = aRow({ id: 3, offer_id: 3, title: "Cariste", state: "reviewed", agent_state: "to_validate" });
    const byExtension = aRow({ id: 4, offer_id: 4, title: "Préparateur", state: "answers_checked" });
    await openScreen(applicationsRoutes({ in_progress: [waiting, running, byExtension], waiting: [toValidate] }), "fr");

    const card = (title: string) => within(screen.getByText(title).closest("li") as HTMLElement);
    expect(card("Chef de quai").getByText(/en attente$/)).toBeTruthy();
    expect(card("Magasinier").getByRole("status").textContent).toMatch(/en cours$/);
    expect(card("Magasinier").queryByText(fr["applications.running.form_filler"])).toBeNull();
    expect(card("Cariste").getByText(/à valider$/)).toBeTruthy();
    expect(card("Préparateur").queryByText(/^Remplissage dans Chrome/)).toBeNull();
    expect([fr["applications.agent.waiting"], fr["applications.agent.running"], fr["applications.agent.to_validate"]].map((words) => words.split(" : ")[1])).toEqual(["en attente", "en cours", "à valider"]);
  });

  it("says which cap a fill waits on, with its numbers, in French", async () => {
    const validations = aRow({ id: 1, offer_id: 1, title: "Chef de quai", state: "answers_checked", agent_state: "waiting", waiting_on: { cap: "final_validation_max", count: 5, max: 5 }, cause: { code: "cap", count: null } });
    const agents = aRow({ id: 2, offer_id: 2, title: "Magasinier", state: "answers_checked", agent_state: "waiting", waiting_on: { cap: "filling_agents_max", count: 2, max: 2 }, cause: { code: "cap", count: null } });
    const room = aRow({ id: 3, offer_id: 3, title: "Cariste", state: "answers_checked", agent_state: "waiting" });
    await openScreen(applicationsRoutes({ in_progress: [validations, agents, room] }), "fr");

    const card = (title: string) => within(screen.getByText(title).closest("li") as HTMLElement);
    expect(card("Chef de quai").getByText("En attente : 5 candidatures attendent ta validation finale (maximum 5)")).toBeTruthy();
    expect(card("Chef de quai").queryByText(fr["applications.agent.waiting"])).toBeNull();
    expect(card("Chef de quai").queryByRole("button", { name: /Réessayer|Reprendre|Corriger|Relancer/ })).toBeNull(); // a cap has no button
    expect(card("Magasinier").getByText("En attente : 2 remplissages en cours (maximum 2)")).toBeTruthy();
    expect(card("Cariste").getByText(fr["applications.agent.waiting"])).toBeTruthy();
  });

  it("says the tabs in French as the issue words them", () => {
    expect([fr["applications.tab.open"], fr["applications.tab.closed"]]).toEqual(["Onglet ouvert", "Onglet fermé"]);
    expect([en["applications.tab.open"], en["applications.tab.closed"]]).toEqual(["Tab open", "Tab closed"]);
  });

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("says a step failed when the extension could not fill a form, not why, in %s", async (language, words) => {
    const errored = aRow({ id: 9, offer_id: 9, state: "answers_checked", fill_error: "fill_not_loaded", cause: stepFailed });
    await openScreen(applicationsRoutes({ in_progress: [errored] }), language);

    const alert = await screen.findByText(words["applications.cause.step_failed"]);
    expect(alert.getAttribute("role")).toBe("alert");
    expect(screen.queryByText(new RegExp(words["message.fill_not_loaded"]))).toBeNull(); // the Trace says why
    expect(screen.getByRole("button", { name: words["applications.retry"] })).toBeTruthy();
  });

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("tells the candidate to sign in on a Workday form, read or filled, in %s", async (language, words) => {
    const url = "https://ormeau.wd3.myworkdayjobs.com/fr-FR/careers/job/Lyon/Data-engineer_R-0042";
    const signIn = { code: "sign_in", count: null } as const;
    const read = aRow({ id: 8, offer_id: 8, title: "Cariste", state: "created", form_url: url, form_url_error: "form_sign_in_needed", cause: signIn });
    const filled = aRow({ id: 9, offer_id: 9, state: "answers_checked", form_url: url, fill_error: "fill_sign_in_needed", cause: signIn });
    await openScreen(applicationsRoutes({ in_progress: [read, filled] }), language);

    const lines = await screen.findAllByText(words["applications.cause.sign_in"]);
    expect(lines.map((line) => line.getAttribute("role"))).toEqual(["alert", "alert"]);
    expect(screen.queryByRole("textbox", { name: words["applications.form_url.label"] })).toBeNull(); // its URL stays
    const [readRow, filledRow] = lines.map((line) => within(line.closest("li") as HTMLElement));
    // The tab first, then Reprendre where something goes on (the fill); a read that rereads by itself has none.
    expect(readRow!.getByRole("link", { name: words["applications.cause.open_tab"] }).getAttribute("href")).toBe(url);
    expect(readRow!.queryByRole("button", { name: words["applications.resume"] })).toBeNull();
    expect(filledRow!.queryByRole("button", { name: words["applications.resume"] })).toBeNull();
    const open = filledRow!.getByRole("link", { name: words["applications.cause.open_tab"] });
    expect(open.getAttribute("target")).toBe("_blank");
    fireEvent.click(open);
    expect(filledRow!.queryByRole("link", { name: words["applications.cause.open_tab"] })).toBeNull();
    expect(filledRow!.getByRole("button", { name: words["applications.resume"] })).toBeTruthy();
  });

  it.each([
    ["fr", fr, /dans un autre onglet de ce Chrome/],
    ["en", en, /in another tab of this Chrome/],
  ] as const)("tells the candidate to sign in in another tab of the same Chrome, never in the locked one, in %s", (_, words, other) => {
    const codes = ["form_sign_in_needed", "fill_sign_in_needed", "fill_again_sign_in_needed"] as const;
    for (const code of codes) expect(words[`message.${code}`]).toMatch(other);
  });

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("reports a form outside the extension's list with its host, open link, I applied, and URL paste, in %s", async (language, words) => {
    const brightlake = "https://careers.brightlake.example/jobs/data-engineer/apply";
    const lever = "https://jobs.lever.co/brightlake/data-engineer";
    const created = aRow({
      id: 10,
      offer_id: 10,
      title: "Analyste données",
      state: "created",
      running: "form_capture",
      form_url: brightlake,
      form_url_error: "form_not_allowed",
      cause: noForm,
    });
    let board = applicationsRoutes({ in_progress: [created] })["GET /api/applications"];
    const calls = await openScreen(
      {
        "GET /api/applications": () => board,
        "PUT /api/applications/10/form-url": { form_url: lever, form_url_error: null },
        "POST /api/applications/10/sent-outside": () => {
          board = applicationsRoutes({ sent: [{ ...created, state: "sent" }] })["GET /api/applications"];
          return new Response(null, { status: 204 });
        },
      },
      language,
    );

    const row = within(screen.getByRole("heading", { name: "Analyste données" }).closest("li") as HTMLElement);
    const expectedMessage = words["applications.cause.no_form"];
    expect(row.getByRole("alert").textContent).toBe(expectedMessage);
    expect(row.queryByRole("status")).toBeNull();
    const formLink = row.getByRole("link", { name: words["applications.form"] });
    expect(formLink.getAttribute("href")).toBe(brightlake);
    expect(formLink.getAttribute("target")).toBe("_blank");
    expect(formLink.getAttribute("rel")).toContain("noopener");
    expect(formLink.getAttribute("rel")).toContain("noreferrer");
    expect(formLink.closest("li details")).toBeNull();
    const sentButton = row.getByRole("button", { name: words["applications.sent_outside.open"] });
    expect(sentButton.closest("li details")).toBeNull();
    // One row of buttons on every card: these and « ⋯ », last, share it.
    const more = row.getByLabelText(words["applications.more"]).closest("details") as HTMLElement;
    expect(formLink.parentElement).toBe(more.parentElement);
    expect(sentButton.parentElement).toBe(more.parentElement);
    expect(more.parentElement?.lastElementChild).toBe(more);

    // Pasting a new form URL clears the error; the paste form stays, a created card's form may fail again.
    fireEvent.change(row.getByLabelText(words["applications.form_url.label"]), { target: { value: lever } });
    fireEvent.click(row.getByRole("button", { name: words["applications.form_url.save"] }));
    await waitFor(() => expect(row.queryByText(expectedMessage)).toBeNull());
    const updatedLink = row.getByRole("link", { name: words["applications.form"] });
    expect(updatedLink.getAttribute("href")).toBe(lever);
    expect(row.getByRole("textbox", { name: words["applications.form_url.label"] })).toBeTruthy();
    expect(calls.filter((call) => call.method === "PUT")).toEqual([
      { method: "PUT", path: "/api/applications/10/form-url", body: { url: lever } },
    ]);
  });

  it("handles I applied directly and falls back safely when form_url is missing on form_not_allowed", async () => {
    const brightlake = "https://careers.brightlake.example/apply";
    const withUrl = aRow({
      id: 11,
      offer_id: 11,
      title: "Offre Brightlake",
      state: "created",
      form_url: brightlake,
      form_url_error: "form_not_allowed",
      cause: noForm,
    });
    const legacy = aRow({
      id: 12,
      offer_id: 12,
      title: "Offre sans URL",
      state: "created",
      form_url: null,
      form_url_error: "form_not_allowed",
      cause: noForm,
    });
    let board = applicationsRoutes({ in_progress: [withUrl, legacy] })["GET /api/applications"];
    const calls = await openScreen({
      "GET /api/applications": () => board,
      "POST /api/applications/11/sent-outside": () => {
        board = applicationsRoutes({ in_progress: [legacy], sent: [{ ...withUrl, state: "sent" }] })["GET /api/applications"];
        return new Response(null, { status: 204 });
      },
    });

    const row11 = within(screen.getByRole("heading", { name: "Offre Brightlake" }).closest("li") as HTMLElement);
    fireEvent.click(row11.getByRole("button", { name: fr["applications.sent_outside.open"] }));
    expect(row11.getByText(fr["applications.sent_outside.question"])).toBeTruthy();
    fireEvent.click(row11.getByRole("button", { name: fr["applications.sent_outside.confirm"] }));
    const sentGroup = within(await screen.findByRole("region", { name: fill(fr["applications.group.sent"], { n: 1 }) }));
    expect(sentGroup.getByRole("heading", { name: "Offre Brightlake" })).toBeTruthy();
    expect(calls.some((call) => call.method === "POST" && call.path === "/api/applications/11/sent-outside")).toBe(true);

    const row12 = within(screen.getByRole("heading", { name: "Offre sans URL" }).closest("li") as HTMLElement);
    expect(row12.getByRole("alert").textContent).toBe(fr["applications.cause.no_form"]);
    expect(row12.queryByRole("link", { name: fr["applications.form"] })).toBeNull();
  });
});

describe("board auto-refresh and menu placement", () => {
  it("refreshes a working application moving from drafted to filled without reload, then stops when terminal", async () => {
    let board = applicationsRoutes({ waiting: [aRow({ id: 1, offer_id: 1, state: "drafted" })] })["GET /api/applications"];
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const calls = fakeApi({
      ...reviewRoutes(),
      ...applicationsRoutes(),
      "GET /api/applications": () => board,
    });
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));
    expect(await screen.findByText(fr["applications.state.drafted"])).toBeTruthy();

    board = applicationsRoutes({ in_progress: [aRow({ id: 1, offer_id: 1, state: "filled" })] })["GET /api/applications"];
    await act(() => vi.advanceTimersByTimeAsync(5_000));
    expect(screen.getByText(fr["applications.state.filled"])).toBeTruthy();

    board = applicationsRoutes({ sent: [aRow({ id: 1, offer_id: 1, state: "sent" })] })["GET /api/applications"];
    await act(() => vi.advanceTimersByTimeAsync(5_000));
    expect(screen.getByText(fr["applications.state.sent"])).toBeTruthy();

    const fetchesWhenTerminal = calls.filter((call) => call.path === "/api/applications").length;
    await act(() => vi.advanceTimersByTimeAsync(15_000));
    expect(calls.filter((call) => call.path === "/api/applications")).toHaveLength(fetchesWhenTerminal);
  });

  it("cleans up the auto-refresh timer on unmount", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const calls = fakeApi({
      ...reviewRoutes(),
      ...applicationsRoutes({ in_progress: [aRow({ id: 1, offer_id: 1, state: "filled", running: "review" })] }),
    });
    const { unmount } = render(<App />);
    fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));
    await screen.findByText(fr["applications.state.filled"]);
    const fetchesBeforeUnmount = calls.filter((call) => call.path === "/api/applications").length;

    unmount();
    await act(() => vi.advanceTimersByTimeAsync(15_000));
    expect(calls.filter((call) => call.path === "/api/applications")).toHaveLength(fetchesBeforeUnmount);
  });
});

describe("the loading line of the applications", () => {
  const working = applicationsRoutes({ in_progress: [aRow({ state: "filled" })] })["GET /api/applications"];

  /** The screen opened on an answer the test gives when it chooses. */
  function openHeld() {
    let answer: (value: unknown) => void = () => {};
    let board: unknown = new Promise((resolve) => (answer = resolve));
    fakeApi({ ...reviewRoutes(), ...applicationsRoutes(), "GET /api/applications": () => board });
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: new RegExp(`^(${fr["nav.applications"]}|${en["nav.applications"]})$`) }));
    const hold = () => (board = new Promise((resolve) => (answer = resolve)));
    return { hold, answer: (value: unknown) => act(async () => answer(value)) };
  }

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("is read by a screen reader while the first answer is awaited, in %s", (language, words) => {
    localStorage.setItem("applai.language", language);
    openHeld();

    expect(screen.getByRole("status").textContent).toBe(words["screen.loading"]);
  });

  it.each([
    ["the list", working, fr["applications.state.filled"]],
    ["the error", new Response("boom", { status: 500 }), fr["applications.error"]],
  ])("is gone once %s is shown", async (_, reply, shown) => {
    const { answer } = openHeld();

    await answer(reply);

    expect(await screen.findByText(shown)).toBeTruthy();
    expect(screen.queryByText(fr["screen.loading"])).toBeNull();
  });

  it("never comes back on a refresh of a list already shown, nor on its tab opened again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const { hold, answer } = openHeld();
    await answer(working);

    hold();
    await act(() => vi.advanceTimersByTimeAsync(5_000)); // the poll of a working row
    expect(screen.queryByText(fr["screen.loading"])).toBeNull();
    await answer(new Response("boom", { status: 500 }));
    expect(screen.getByRole("alert").textContent).toBe(fr["applications.error"]);
    expect(screen.queryByText(fr["screen.loading"])).toBeNull();

    hold();
    fireEvent.click(screen.getByRole("button", { name: fr["nav.review"] }));
    fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));
    expect(screen.queryByText(fr["screen.loading"])).toBeNull();
  });
});
