import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { aFormReview, aRow, applicationsRoutes, fakeApi, reviewRoutes } from "../fake-api";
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

  it("closes the « ⋯ » menu on a click outside it and once an action in it is chosen", async () => {
    await openScreen();
    const row = within(groupNamed(fill(fr["applications.group.in_progress"], { n: 3 })).getAllByRole("listitem")[0] as HTMLElement);
    const summary = row.getByLabelText(fr["applications.more"]);
    const menu = summary.closest("details") as HTMLDetailsElement;

    fireEvent.click(summary);
    expect(menu.open).toBe(true);
    fireEvent.click(menu); // a click inside keeps it open
    expect(menu.open).toBe(true);
    fireEvent.click(document.body);
    expect(menu.open).toBe(false);

    fireEvent.click(summary);
    fireEvent.click(row.getByRole("button", { name: fr["validation.drop"] }));
    expect(menu.open).toBe(false);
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

  it("keeps in progress, sent and refused open, and folds dropped and archived", async () => {
    await openScreen();

    const open = Object.fromEntries(
      screen.getAllByRole("region").map((region) => [region.getAttribute("aria-labelledby"), region.querySelector("details")?.open]),
    );
    expect(open).toEqual({
      "group-in_progress": true, "group-sent": true, "group-refused": true, "group-dropped": false, "group-archived": false,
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

  it("joins the dots by a line filled up to the current step", async () => {
    await openScreen();
    const lines = (title: string) =>
      Array.from((screen.getAllByText(title)[0]!.closest("li") as HTMLElement).querySelectorAll<HTMLElement>('[data-line="done"], [data-line="next"]'))
        .map((line) => line.dataset.line);

    expect(lines("Chef de quai")).toEqual(["done", "next", "next", "next"]); // drafted: step 2
    expect(lines("Analyste logistique")).toEqual(["done", "done", "done", "next"]); // form_checked: step 4
  });

  it("shows no line on a sent application, a dropped one or an old-workflow one", async () => {
    const old = aRow({ id: null, offer_id: 9, title: "Gestionnaire de flotte", state: "sent", origin: "old_workflow" });
    const dropped = aRow({ id: 5, offer_id: 5, title: "Offre abandonnée", state: "dropped", reasons: ["salary"] });
    await openScreen(applicationsRoutes({ in_progress: [old], sent: groups.sent, dropped: [dropped] }));

    const marks = (title: string) =>
      within(screen.getByText(title).closest("li") as HTMLElement).queryAllByText(/./, { selector: "[data-step]" });
    expect(marks("Agent de transit")).toHaveLength(0);
    expect(marks("Offre abandonnée")).toHaveLength(0);
    expect(marks("Gestionnaire de flotte")).toHaveLength(0);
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

  describe("a pasted form URL that fails", () => {
    const lever = "https://jobs.lever.co/brindille-logistique/chef-de-quai";

    async function paste(answer: unknown, language: "fr" | "en" = "fr", afterwards = aRow({ id: 7, offer_id: 7, state: "created" })) {
      // `answer` is the PUT's reply: a Response, or a function that rejects.
      const created = aRow({ id: 7, offer_id: 7, state: "created" });
      let loaded = 0; // the board's first load shows the row created, the next ones as it is now
      const calls = fakeApi({
        ...reviewRoutes(),
        ...applicationsRoutes(),
        "GET /api/applications": () =>
          applicationsRoutes({ in_progress: [loaded++ === 0 ? created : afterwards] })["GET /api/applications"],
        "PUT /api/applications/7/form-url": answer,
      });
      if (language === "en") localStorage.setItem("applai.language", "en");
      render(<App />);
      const words = language === "en" ? en : fr;
      fireEvent.click(screen.getByRole("button", { name: words["nav.applications"] }));
      const row = within(await screen.findByRole("listitem"));
      fireEvent.change(row.getByLabelText(words["applications.form_url.label"]), { target: { value: lever } });
      fireEvent.click(row.getByRole("button", { name: words["applications.form_url.save"] }));
      return { calls, words, row };
    }

    it.each([
      ["fr", fr],
      ["en", en],
    ] as const)("says the application is past form capture on a 409 and loads the row again, in %s", async (language, words) => {
      const { calls, row } = await paste(new Response("{}", { status: 409 }), language, aRow({ id: 7, offer_id: 7, state: "drafted" }));

      expect((await row.findByRole("alert")).textContent).toBe(words["applications.form_url.past"]);
      expect(await row.findByText(words["applications.state.drafted"])).toBeTruthy();
      expect(calls.filter((call) => call.method === "GET" && call.path === "/api/applications")).toHaveLength(2);
    });

    it.each([
      ["fr", fr],
      ["en", en],
    ] as const)("keeps the scheme message on a 422, in %s", async (language, words) => {
      const { row } = await paste(new Response("{}", { status: 422 }), language);

      expect((await row.findByRole("alert")).textContent).toBe(words["applications.form_url.failed"]);
    });

    it.each([
      ["fr", fr],
      ["en", en],
    ] as const)("says applAI is not reachable when the request is rejected, in %s", async (language, words) => {
      const { row } = await paste(() => Promise.reject(new TypeError("Failed to fetch")), language);

      expect((await row.findByRole("alert")).textContent).toBe(words["applications.form_url.unreachable"]);
    });

    it("says the server failed on another status", async () => {
      const { row } = await paste(new Response("boom", { status: 500 }));

      expect((await row.findByRole("alert")).textContent).toBe(fr["applications.form_url.error"]);
    });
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

describe("a row whose company has a Glassdoor rating", () => {
  const glassdoor = { rating: 4.3, url: "https://www.glassdoor.fr/Pr%C3%A9sentation/Travailler-chez-Brindille-Logistique-EI_IE100.11,25.htm" };

  it("shows the company above the title with the rating next to it, and no rating in a row without one", async () => {
    await openScreen(
      applicationsRoutes({
        ...groups,
        in_progress: [
          aRow({ id: 3, offer_id: 3, title: "Assistant douane", company: "Quai Nord", state: "filled" }),
        ],
        waiting: [aRow({ glassdoor })],
        sent: [],
      }),
    );

    const rated = screen.getByRole("heading", { name: "Chef de quai" }).closest("li")!;
    const text = rated.textContent ?? "";
    expect(text.indexOf("Brindille Logistique")).toBeGreaterThanOrEqual(0);
    expect(text.indexOf("Brindille Logistique")).toBeLessThan(text.indexOf("Glassdoor 4,3"));
    expect(text.indexOf("Glassdoor 4,3")).toBeLessThan(text.indexOf("Chef de quai"));
    expect(rated.querySelectorAll("p")).toHaveLength(0); // the company line under the title is gone
    const bare = screen.getByRole("heading", { name: "Assistant douane" }).closest("li")!;
    expect(within(bare).getByText("Quai Nord")).toBeTruthy();
    expect(bare.textContent).not.toContain("Glassdoor");
  });
});

describe("who acts next on an application", () => {
  const rowOf = (title: string) => within(screen.getByRole("heading", { name: title }).closest("li") as HTMLElement);

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("shows a spinning mark and the stage's name on a row an agent runs on, in %s", async (language, words) => {
    const agents = ["form_capture", "drafting", "drafting_judge", "cv_tailoring", "filling", "review"] as const;
    const rows = agents.map((agent, i) => aRow({ id: i + 1, offer_id: i + 1, title: `Poste ${agent}`, state: "created", running: agent }));
    await openScreen(applicationsRoutes({ in_progress: rows }), language);

    for (const agent of agents) {
      const status = rowOf(`Poste ${agent}`).getByRole("status");
      expect(status.textContent).toBe(words[`applications.running.${agent}`]);
      const mark = status.querySelector("svg") as SVGElement;
      // Tailwind's motion-safe: variant spins it only unless the candidate asked for reduced motion.
      expect([...mark.classList]).toContain("motion-safe:animate-spin");
      expect([...mark.classList]).not.toContain("animate-spin");
    }
    expect(words["applications.running.drafting_judge"]).toBe(words["applications.running.drafting"]);
  });

  it.each(["fr", "en"] as const)("shows no spinner on a row no agent runs on, in %s", async (language) => {
    await openScreen(applicationsRoutes({ in_progress: [aRow({ state: "created" })] }), language);

    expect(screen.queryByRole("status")).toBeNull();
  });

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("names the gate on a row whose next move is the candidate's, in %s", async (language, words) => {
    const gates = ["drafted", "reviewed", "form_checked", "validated"] as const;
    const rows = gates.map((state, i) => aRow({ id: i + 1, offer_id: i + 1, title: `Poste ${state}`, state }));
    await openScreen(applicationsRoutes({ waiting: rows }), language);

    for (const state of gates) {
      expect(rowOf(`Poste ${state}`).getByText(words[`applications.next.${state}`])).toBeTruthy();
    }
  });

  it("words the four gates in French as the issue does", () => {
    expect([fr["applications.next.drafted"], fr["applications.next.reviewed"]]).toEqual([
      "À vous : vérifier les textes",
      "À vous : vérifier le formulaire",
    ]);
    expect([fr["applications.next.form_checked"], fr["applications.next.validated"]]).toEqual([
      "À vous : validation finale",
      "À vous : envoyer",
    ]);
  });

  it("shows no gate pill on a row the candidate has nothing to do on", async () => {
    const filled = aRow({ state: "filled" });
    const sent = aRow({ id: 2, offer_id: 2, title: "Envoyée", state: "sent" });
    await openScreen(applicationsRoutes({ in_progress: [filled], sent: [sent] }));

    expect(screen.queryByText(/^À vous/)).toBeNull();
  });

  it("shows the running agent, not the gate, while an agent works on a waiting row", async () => {
    const row = aRow({ state: "drafted", running: "drafting_judge" });
    await openScreen(applicationsRoutes({ waiting: [row] }));

    expect(rowOf("Chef de quai").getByRole("status").textContent).toBe(fr["applications.running.drafting_judge"]);
    expect(screen.queryByText(fr["applications.next.drafted"])).toBeNull();
  });

  it("keeps the gate on a row whose fill_error the row does not show, past answers_checked", async () => {
    const reviewed = aRow({ state: "reviewed", fill_error: "fill_again_not_loaded" });
    await openScreen(applicationsRoutes({ waiting: [reviewed] }));

    expect(rowOf("Chef de quai").getByText(fr["applications.next.reviewed"])).toBeTruthy();
  });

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("shows a failure and no spinner on a row with a draft_error or a fill_error, in %s", async (language, words) => {
    const drafting = aRow({ id: 1, offer_id: 1, title: "Poste rédaction", state: "form_captured", running: "drafting", draft_error: "drafting_failed", cause: stepFailed });
    const filling = aRow({ id: 2, offer_id: 2, title: "Poste remplissage", state: "answers_checked", running: "filling", fill_error: "fill_not_loaded", cause: stepFailed });
    await openScreen(applicationsRoutes({ in_progress: [drafting, filling] }), language);

    for (const title of ["Poste rédaction", "Poste remplissage"]) {
      const failed = rowOf(title);
      expect(failed.getByRole("alert").textContent).toBe(words["applications.cause.step_failed"]);
      expect(failed.queryByRole("status")).toBeNull();
    }
  });

  it("shows one failure line, whatever the stage and the error, and none of the raw errors", async () => {
    const errors = {
      "Poste page": { state: "form_captured", running: "drafting", form_url_error: "form_not_loaded" },
      "Poste plan": { state: "form_captured", fill_error: "profile.yaml not found" },
      "Poste suite": { state: "answers_checked", form_url_error: "form_not_loaded" },
      "Poste rédaction": { state: "form_captured", draft_error: "interrupted_drafting" },
      "Poste remplissage": { state: "answers_checked", fill_error: "interrupted_filling" },
      "Poste verrou": { state: "answers_checked", fill_error: "fill_lock_failed" },
      "Poste relecture": { state: "filled", review_error: "interrupted_review" },
    } as const;
    const rows = Object.entries(errors).map(([title, fields], i) => aRow({ id: i + 1, offer_id: i + 1, title, ...fields, cause: stepFailed }));
    await openScreen(applicationsRoutes({ in_progress: rows }));

    for (const title of Object.keys(errors)) {
      const row = rowOf(title);
      expect(row.getAllByRole("alert").map((alert) => alert.textContent)).toEqual([fr["applications.cause.step_failed"]]);
      expect(row.queryByRole("status")).toBeNull();
    }
    for (const code of ["interrupted_drafting", "interrupted_filling", "interrupted_review", "fill_lock_failed"] as const) {
      expect(screen.queryByText(fr[`message.${code}`])).toBeNull();
    }
    expect(screen.queryByText(/profile\.yaml|form_not_loaded/)).toBeNull();
  });
});

describe("dropping an application", () => {
  const states = ["created", "form_captured", "drafted", "answers_checked", "filled", "reviewed", "form_checked", "validated"];
  const open = states.map((state, i) => aRow({ id: i + 1, offer_id: i + 1, title: `Poste ${state}`, state }));
  const sent = aRow({ id: 20, offer_id: 20, title: "Envoyée", state: "sent" });
  const dropped = aRow({ id: 21, offer_id: 21, title: "Abandonnée", state: "dropped", reasons: ["salary", "offer_closed"] });
  const old = aRow({ id: null, offer_id: 22, title: "Ancienne", state: "Candidature envoyée", origin: "old_workflow" });
  const rowOf = (title: string) => within(screen.getByRole("heading", { name: title }).closest("li") as HTMLElement);
  const boardOf = (groups: Parameters<typeof applicationsRoutes>[0]) => applicationsRoutes(groups)["GET /api/applications"];

  async function openBoard(routes: Record<string, unknown>, language: "fr" | "en" = "fr") {
    const calls = fakeApi({ ...reviewRoutes(), ...applicationsRoutes(), ...routes });
    if (language === "en") localStorage.setItem("applai.language", "en");
    render(<App />);
    const words = language === "en" ? en : fr;
    fireEvent.click(screen.getByRole("button", { name: words["nav.applications"] }));
    await screen.findAllByRole("region");
    return calls;
  }

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("offers Drop on every application not sent or dropped, whatever its state, in %s", async (language, words) => {
    await openBoard(applicationsRoutes({ in_progress: [...open, old], sent: [sent], dropped: [dropped] }), language);

    for (const state of states) {
      expect(rowOf(`Poste ${state}`).getByRole("button", { name: words["validation.drop"] })).toBeTruthy();
    }
    for (const title of ["Envoyée", "Abandonnée", "Ancienne"]) {
      expect(rowOf(title).queryByRole("button", { name: words["validation.drop"] })).toBeNull();
    }
    expect(rowOf("Abandonnée").getByText(words["reason.salary"])).toBeTruthy();
    expect(rowOf("Abandonnée").getByText(words["reason.offer_closed"])).toBeTruthy();
  });

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("says the site closed the offer and preselects Offer closed in the drop panel, in %s", async (language, words) => {
    const closed = aRow({ id: 5, offer_id: 5, title: "Offre fermée", state: "drafted", offer_closed: true, cause: { code: "closed", count: null } });
    const open = aRow({ id: 6, offer_id: 6, title: "Offre ouverte", state: "drafted" });
    await openBoard(applicationsRoutes({ waiting: [closed, open] }), language);

    expect(rowOf("Offre fermée").getByRole("alert").textContent).toBe(words["applications.offer_closed"]);
    expect(rowOf("Offre ouverte").queryByText(words["applications.offer_closed"])).toBeNull();
    fireEvent.click(rowOf("Offre fermée").getByRole("button", { name: words["validation.drop"] })); // the line's only button
    expect((screen.getByRole("button", { name: words["decline.save"] }) as HTMLButtonElement).disabled).toBe(false);
  });

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("asks why in the decline panel, with Offer closed, then lists the row under Dropped, in %s", async (language, words) => {
    const capturing = aRow({ id: 5, offer_id: 5, title: "Agent de quai", state: "form_captured" });
    let board = boardOf({ in_progress: [capturing] });
    const calls = await openBoard(
      {
        "GET /api/applications": () => board,
        "POST /api/applications/5/drop": () => {
          board = boardOf({ dropped: [{ ...capturing, state: "dropped", reasons: ["offer_closed"] }] });
          return new Response(null, { status: 204 });
        },
      },
      language,
    );
    fireEvent.click(screen.getByRole("button", { name: words["validation.drop"] }));

    expect(screen.getByText(words["drop.title"])).toBeTruthy();
    expect(screen.getByText(words["drop.keys"])).toBeTruthy();
    const pills = ["company", "mission", "experience", "skills", "salary", "location", "other", "offer_closed"] as const;
    for (const [i, reason] of pills.entries()) {
      expect(screen.getByRole("button", { name: new RegExp(`^${i + 1}\\s*${words[`reason.${reason}`]}$`) })).toBeTruthy();
    }
    expect(screen.getAllByRole("button", { name: /^\d/ })).toHaveLength(pills.length); // no « Déjà postulé »
    expect(screen.queryByRole("button", { name: new RegExp(words["reason.already_applied"]) })).toBeNull();
    const save = screen.getByRole("button", { name: words["decline.save"] }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    fireEvent.keyDown(document, { key: "8" });
    fireEvent.change(screen.getByLabelText(words["decline.note"]), { target: { value: "Retirée du site" } });
    fireEvent.click(save);

    const droppedGroup = within(await screen.findByRole("region", { name: fill(words["applications.group.dropped"], { n: 1 }) }));
    expect(droppedGroup.getByText(words["reason.offer_closed"])).toBeTruthy();
    expect(screen.queryByText(words["drop.title"])).toBeNull();
    expect(calls.filter((call) => call.method === "POST")).toEqual([
      { method: "POST", path: "/api/applications/5/drop", body: { reasons: ["offer_closed"], note: "Retirée du site" } },
    ]);
  });

  it("is cancelled without a call; a failed drop keeps the panel and says so, and a retry drops once", async () => {
    let fails = true;
    let board = boardOf({ waiting: [aRow()] });
    const calls = await openBoard({
      "GET /api/applications": () => board,
      "POST /api/applications/1/drop": () => {
        if (fails) return new Response("boom", { status: 500 });
        board = boardOf({ dropped: [aRow({ state: "dropped", reasons: ["company"] })] });
        return new Response(null, { status: 204 });
      },
    });
    fireEvent.click(screen.getByRole("button", { name: fr["validation.drop"] }));
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByText(fr["drop.title"])).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: fr["validation.drop"] }));
    fireEvent.keyDown(document, { key: "1" });
    fireEvent.keyDown(document, { key: "Enter" });
    expect((await screen.findByRole("alert")).textContent).toBe(fr["applications.drop_failed"]);
    expect(screen.getByText(fr["drop.title"])).toBeTruthy();
    expect(screen.getByText(fr["applications.state.drafted"])).toBeTruthy();

    fails = false;
    fireEvent.keyDown(document, { key: "Enter" });
    await waitFor(() => expect(screen.queryByText(fr["drop.title"])).toBeNull());
    expect(await screen.findByText(fr["applications.state.dropped"])).toBeTruthy();
    expect(calls.filter((call) => call.method === "POST").map((call) => call.body)).toEqual([
      { reasons: ["company"] },
      { reasons: ["company"] },
    ]);
  });

  it("drops once when Enter is pressed again while the drop is on its way", async () => {
    let answer: (response: Response) => void = () => {};
    let board = boardOf({ waiting: [aRow()] });
    const calls = await openBoard({
      "GET /api/applications": () => board,
      "POST /api/applications/1/drop": () =>
        new Promise<Response>((resolve) => {
          answer = resolve;
        }),
    });
    fireEvent.click(screen.getByRole("button", { name: fr["validation.drop"] }));
    fireEvent.keyDown(document, { key: "1" });
    fireEvent.keyDown(document, { key: "Enter" });
    fireEvent.keyDown(document, { key: "Enter" });

    board = boardOf({ dropped: [aRow({ state: "dropped", reasons: ["company"] })] });
    answer(new Response(null, { status: 204 }));
    expect(await screen.findByText(fr["applications.state.dropped"])).toBeTruthy();
    expect(screen.queryByText(fr["drop.title"])).toBeNull();
    expect(calls.filter((call) => call.method === "POST")).toHaveLength(1);
  });

  it("loads the board again when the application moved on meanwhile", async () => {
    let board = boardOf({ waiting: [aRow({ state: "validated" })] });
    await openBoard({
      "GET /api/applications": () => board,
      "POST /api/applications/1/drop": () => {
        board = boardOf({ sent: [aRow({ state: "sent" })] });
        return new Response("{}", { status: 409 });
      },
    });
    fireEvent.click(screen.getByRole("button", { name: fr["validation.drop"] }));
    fireEvent.keyDown(document, { key: "2" });
    fireEvent.keyDown(document, { key: "Enter" });

    expect(await screen.findByText(fr["applications.state.sent"])).toBeTruthy();
    expect(screen.queryByText(fr["drop.title"])).toBeNull();
    expect(screen.queryByRole("button", { name: fr["validation.drop"] })).toBeNull();
  });

  it("leaves digits and Enter typed in a URL field to that field while the panel is open", async () => {
    const calls = await openBoard(applicationsRoutes({ in_progress: [aRow({ id: 7, offer_id: 7, state: "created" })] }));
    fireEvent.click(screen.getByRole("button", { name: fr["validation.drop"] }));
    fireEvent.keyDown(document, { key: "8" }); // a reason chosen: Enter would save
    const url = screen.getByLabelText(fr["applications.form_url.label"]);
    fireEvent.keyDown(url, { key: "1" });
    fireEvent.keyDown(url, { key: "Enter" });

    expect(screen.getByRole("button", { name: new RegExp(fr["reason.company"]) }).getAttribute("aria-pressed")).toBe("false");
    expect(calls.filter((call) => call.method === "POST")).toEqual([]);
  });
});

describe("recording a send made outside applAI", () => {
  const states = ["created", "form_captured", "drafted", "answers_checked", "filled", "reviewed", "form_checked", "validated"];
  const open = states.map((state, i) => aRow({ id: i + 1, offer_id: i + 1, title: `Poste ${state}`, state }));
  const sent = aRow({ id: 20, offer_id: 20, title: "Envoyée", state: "sent" });
  const dropped = aRow({ id: 21, offer_id: 21, title: "Abandonnée", state: "dropped" });
  const old = aRow({ id: null, offer_id: 22, title: "Ancienne", state: "Candidature envoyée", origin: "old_workflow" });
  const rowOf = (title: string) => within(screen.getByRole("heading", { name: title }).closest("li") as HTMLElement);
  const boardOf = (groups: Parameters<typeof applicationsRoutes>[0]) => applicationsRoutes(groups)["GET /api/applications"];
  const posts = (calls: { method: string; path: string }[]) => calls.filter((call) => call.method === "POST").map((call) => call.path);

  async function openBoard(routes: Record<string, unknown>, language: "fr" | "en" = "fr") {
    const calls = fakeApi({ ...reviewRoutes(), ...applicationsRoutes(), ...routes });
    if (language === "en") localStorage.setItem("applai.language", "en");
    render(<App />);
    const words = language === "en" ? en : fr;
    fireEvent.click(screen.getByRole("button", { name: words["nav.applications"] }));
    await screen.findAllByRole("region");
    return calls;
  }

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("offers I applied on every application not sent or dropped, in %s", async (language, words) => {
    await openBoard(applicationsRoutes({ in_progress: [...open, old], sent: [sent], dropped: [dropped] }), language);

    for (const state of states) {
      expect(rowOf(`Poste ${state}`).getByRole("button", { name: words["applications.sent_outside.open"] })).toBeTruthy();
    }
    for (const title of ["Envoyée", "Abandonnée", "Ancienne"]) {
      expect(rowOf(title).queryByRole("button", { name: words["applications.sent_outside.open"] })).toBeNull();
    }
  });

  it("asks for confirmation, is cancelled without a call, then lists the row under Sent", async () => {
    const created = aRow({ id: 5, offer_id: 5, title: "Agent de quai", state: "created", form_url_error: "page_no_form" });
    let board = boardOf({ in_progress: [created] });
    const calls = await openBoard({
      "GET /api/applications": () => board,
      "POST /api/applications/5/sent-outside": () => {
        board = boardOf({ sent: [{ ...created, state: "sent" }] });
        return new Response(null, { status: 204 });
      },
    });
    const open = () => fireEvent.click(screen.getByRole("button", { name: fr["applications.sent_outside.open"] }));

    open();
    expect(screen.getByText(fr["applications.sent_outside.question"])).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: fr["decline.cancel"] }));
    expect(screen.queryByText(fr["applications.sent_outside.question"])).toBeNull();
    expect(posts(calls)).toEqual([]);

    open();
    fireEvent.click(screen.getByRole("button", { name: fr["applications.sent_outside.confirm"] }));

    const sentGroup = within(await screen.findByRole("region", { name: fill(fr["applications.group.sent"], { n: 1 }) }));
    expect(sentGroup.getByText(fr["applications.state.sent"])).toBeTruthy();
    expect(sentGroup.queryByRole("button", { name: fr["applications.sent_outside.open"] })).toBeNull();
    expect(posts(calls)).toEqual(["/api/applications/5/sent-outside"]);
    expect(calls.some((call) => call.path.startsWith("/api/browser/") && call.path !== "/api/browser/status")).toBe(false);
  });

  it("says so when the send was not saved, keeps the row, and a retry records it once", async () => {
    let fails = true;
    let board = boardOf({ waiting: [aRow()] });
    const calls = await openBoard({
      "GET /api/applications": () => board,
      "POST /api/applications/1/sent-outside": () => {
        if (fails) return new Response("boom", { status: 500 });
        board = boardOf({ sent: [aRow({ state: "sent" })] });
        return new Response(null, { status: 204 });
      },
    });
    fireEvent.click(screen.getByRole("button", { name: fr["applications.sent_outside.open"] }));
    fireEvent.click(screen.getByRole("button", { name: fr["applications.sent_outside.confirm"] }));

    expect((await screen.findByRole("alert")).textContent).toBe(fr["applications.sent_outside.failed"]);
    expect(screen.getByText(fr["applications.state.drafted"])).toBeTruthy();

    fails = false;
    fireEvent.click(screen.getByRole("button", { name: fr["applications.sent_outside.confirm"] }));
    expect(await screen.findByText(fr["applications.state.sent"])).toBeTruthy();
    expect(posts(calls)).toEqual(["/api/applications/1/sent-outside", "/api/applications/1/sent-outside"]);
  });

  it("loads the board again when the application moved on meanwhile", async () => {
    let board = boardOf({ waiting: [aRow({ state: "validated" })] });
    await openBoard({
      "GET /api/applications": () => board,
      "POST /api/applications/1/sent-outside": () => {
        board = boardOf({ dropped: [aRow({ state: "dropped" })] });
        return new Response("{}", { status: 409 });
      },
    });
    fireEvent.click(screen.getByRole("button", { name: fr["applications.sent_outside.open"] }));
    fireEvent.click(screen.getByRole("button", { name: fr["applications.sent_outside.confirm"] }));

    expect(await screen.findByText(fr["applications.state.dropped"])).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("rescuing a dropped application", () => {
  const dropped = aRow({ id: 21, offer_id: 21, title: "Préparateur de commandes", state: "dropped", reasons: ["salary"] });
  const rowOf = (title: string) => within(screen.getByRole("heading", { name: title }).closest("li") as HTMLElement);
  const boardOf = (groups: Parameters<typeof applicationsRoutes>[0]) => applicationsRoutes(groups)["GET /api/applications"];
  const posts = (calls: { method: string; path: string }[]) => calls.filter((call) => call.method === "POST").map((call) => call.path);

  async function openBoard(routes: Record<string, unknown>, language: "fr" | "en" = "fr") {
    const calls = fakeApi({ ...reviewRoutes(), ...applicationsRoutes(), ...routes });
    if (language === "en") localStorage.setItem("applai.language", "en");
    render(<App />);
    const words = language === "en" ? en : fr;
    fireEvent.click(screen.getByRole("button", { name: words["nav.applications"] }));
    await screen.findAllByRole("region");
    return calls;
  }

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("offers Rescue on a dropped row only, in %s", async (language, words) => {
    const sent = aRow({ id: 20, offer_id: 20, title: "Envoyée", state: "sent" });
    await openBoard(applicationsRoutes({ waiting: [aRow()], sent: [sent], dropped: [dropped] }), language);

    expect(rowOf(dropped.title).getByRole("button", { name: words["applications.rescue.open"] })).toBeTruthy();
    for (const title of [aRow().title, "Envoyée"]) {
      expect(rowOf(title).queryByRole("button", { name: words["applications.rescue.open"] })).toBeNull();
    }
  });

  it("asks for confirmation, is cancelled without a call, then the row shows in progress", async () => {
    let board = boardOf({ dropped: [dropped] });
    const calls = await openBoard({
      "GET /api/applications": () => board,
      "POST /api/applications/21/rescue": () => {
        board = boardOf({ waiting: [{ ...dropped, state: "drafted", reasons: [] }] });
        return new Response(null, { status: 204 });
      },
    });
    const open = () => fireEvent.click(screen.getByRole("button", { name: fr["applications.rescue.open"] }));

    open();
    expect(screen.getByText(fr["applications.rescue.question"])).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: fr["decline.cancel"] }));
    expect(screen.queryByText(fr["applications.rescue.question"])).toBeNull();
    expect(posts(calls)).toEqual([]);

    open();
    fireEvent.click(screen.getByRole("button", { name: fr["applications.rescue.confirm"] }));

    const inProgress = within(await screen.findByRole("region", { name: fill(fr["applications.group.in_progress"], { n: 1 }) }));
    expect(inProgress.getByText(fr["applications.state.drafted"])).toBeTruthy();
    expect(inProgress.queryByRole("button", { name: fr["applications.rescue.open"] })).toBeNull();
    expect(posts(calls)).toEqual(["/api/applications/21/rescue"]);
  });

  it("says so when the rescue was not saved, keeps the row dropped, and a retry rescues it once", async () => {
    let fails = true;
    let board = boardOf({ dropped: [dropped] });
    const calls = await openBoard({
      "GET /api/applications": () => board,
      "POST /api/applications/21/rescue": () => {
        if (fails) return new Response("boom", { status: 500 });
        board = boardOf({ waiting: [{ ...dropped, state: "drafted", reasons: [] }] });
        return new Response(null, { status: 204 });
      },
    });
    fireEvent.click(screen.getByRole("button", { name: fr["applications.rescue.open"] }));
    fireEvent.click(screen.getByRole("button", { name: fr["applications.rescue.confirm"] }));

    expect((await screen.findByRole("alert")).textContent).toBe(fr["applications.rescue.failed"]);
    expect(screen.getByText(fr["applications.state.dropped"])).toBeTruthy();

    fails = false;
    fireEvent.click(screen.getByRole("button", { name: fr["applications.rescue.confirm"] }));
    expect(await screen.findByText(fr["applications.state.drafted"])).toBeTruthy();
    expect(posts(calls)).toEqual(["/api/applications/21/rescue", "/api/applications/21/rescue"]);
  });

  it("loads the board again when another tab rescued it first", async () => {
    let board = boardOf({ dropped: [dropped] });
    await openBoard({
      "GET /api/applications": () => board,
      "POST /api/applications/21/rescue": () => {
        board = boardOf({ waiting: [{ ...dropped, state: "drafted", reasons: [] }] });
        return new Response("{}", { status: 409 });
      },
    });
    fireEvent.click(screen.getByRole("button", { name: fr["applications.rescue.open"] }));
    fireEvent.click(screen.getByRole("button", { name: fr["applications.rescue.confirm"] }));

    expect(await screen.findByText(fr["applications.state.drafted"])).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("retrying a stage that failed", () => {
  const stages = [
    ["draft", "form_captured", { draft_error: "drafting_failed" }, "drafting"],
    ["fill", "answers_checked", { fill_error: "fill_not_loaded" }, "filling"],
    ["review", "filled", { review_error: "review_failed" }, "review"],
  ] as const;
  const li = (title: string) => screen.getByRole("heading", { name: title }).closest("li") as HTMLElement;
  const rowOf = (title: string) => within(li(title));
  const boardOf = (groups: Parameters<typeof applicationsRoutes>[0]) => applicationsRoutes(groups)["GET /api/applications"];

  async function openBoard(routes: Record<string, unknown>, language: "fr" | "en" = "fr") {
    const calls = fakeApi({ ...reviewRoutes(), ...applicationsRoutes(), ...routes });
    if (language === "en") localStorage.setItem("applai.language", "en");
    render(<App />);
    const words = language === "en" ? en : fr;
    fireEvent.click(screen.getByRole("button", { name: words["nav.applications"] }));
    await screen.findAllByRole("region");
    return calls;
  }

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("offers Retry next to each of the three errors and on no row without one, in %s", async (language, words) => {
    const failed = stages.map(([stage, state, error], i) =>
      aRow({ id: i + 1, offer_id: i + 1, title: `Poste ${stage}`, state, ...error, cause: stepFailed }),
    );
    const fine = aRow({ id: 9, offer_id: 9, title: "Poste sain", state: "form_captured" });
    // a fill_error past answers_checked shows on final validation, not on the row
    const past = aRow({ id: 10, offer_id: 10, title: "Poste relu", state: "reviewed", fill_error: "fill_again_not_loaded" });
    await openBoard(applicationsRoutes({ in_progress: [...failed, fine, past] }), language);

    for (const [stage] of stages) {
      expect(rowOf(`Poste ${stage}`).getByRole("button", { name: words["applications.retry"] })).toBeTruthy();
    }
    for (const title of ["Poste sain", "Poste relu"]) {
      expect(rowOf(title).queryByRole("button", { name: words["applications.retry"] })).toBeNull();
    }
  });

  it.each(stages)("calls the %s retry once on a double click, then shows the running agent", async (stage, state, error, running) => {
    const row = aRow({ id: 4, offer_id: 4, title: "Agent de quai", state, ...error, cause: stepFailed });
    let board = boardOf({ in_progress: [row] });
    const calls = await openBoard({
      "GET /api/applications": () => board,
      [`POST /api/applications/4/${stage}`]: () => {
        board = boardOf({ in_progress: [{ ...row, draft_error: null, fill_error: null, review_error: null, cause: null, running }] });
        return new Response(null, { status: 202 });
      },
    });
    const button = rowOf("Agent de quai").getByRole("button", { name: fr["applications.retry"] }) as HTMLButtonElement;
    fireEvent.click(button);
    fireEvent.click(button);
    expect(button.disabled).toBe(true);

    expect((await rowOf("Agent de quai").findByRole("status")).textContent).toBe(fr[`applications.running.${running}`]);
    expect(rowOf("Agent de quai").queryByRole("button", { name: fr["applications.retry"] })).toBeNull();
    expect(calls.filter((call) => call.method === "POST")).toEqual([
      { method: "POST", path: `/api/applications/4/${stage}`, body: undefined },
    ]);
  });

  it.each([
    ["draft", "form_captured", { fill_error: "fill_not_loaded" }],
    ["draft", "form_captured", { form_url_error: "form_page_not_read" }],
    ["fill", "answers_checked", { form_url_error: "form_page_not_read" }],
  ] as const)("offers Retry on a step_failed row with only an old error, and runs the %s again once (%s)", async (stage, state, error) => {
    const row = aRow({ id: 4, offer_id: 4, title: "Agent de quai", state, ...error, cause: stepFailed });
    const calls = await openBoard(applicationsRoutes({ in_progress: [row] }));
    const button = rowOf("Agent de quai").getByRole("button", { name: fr["applications.retry"] }) as HTMLButtonElement;
    fireEvent.click(button);
    fireEvent.click(button);

    await waitFor(() => expect(calls.filter((call) => call.method === "POST")).toEqual([
      { method: "POST", path: `/api/applications/4/${stage}`, body: undefined },
    ]));
  });

  it("offers no Resume that drafts on a sign-in stop of a form_captured row", async () => {
    const row = aRow({ id: 4, offer_id: 4, title: "Agent de quai", state: "form_captured", form_url_error: "form_sign_in_needed", cause: { code: "sign_in", count: null } });
    await openBoard(applicationsRoutes({ in_progress: [row] }));
    fireEvent.click(rowOf("Agent de quai").getByRole("link", { name: fr["applications.cause.open_tab"] }));

    expect(rowOf("Agent de quai").queryByRole("button", { name: /Réessayer|Reprendre/ })).toBeNull();
  });

  it.each([
    ["fill", "answers_checked", { fill_error: "fill_tab_left" }],
    ["retry-capture", "created", { fill_error: "fill_tab_left", form_agent_error: "form_agent_failed" }],
  ] as const)("says the tab left its site during the %s, and Retry calls it once", async (stage, state, error) => {
    const row = aRow({ id: 4, offer_id: 4, title: "Agent de quai", state, ...error, cause: { code: "tab_left", count: null } });
    const calls = await openBoard(applicationsRoutes({ in_progress: [row] }));

    expect(rowOf("Agent de quai").getByRole("alert").textContent).toBe("Onglet quitté pendant le remplissage");
    fireEvent.click(rowOf("Agent de quai").getByRole("button", { name: fr["applications.retry"] }));
    await waitFor(() => expect(calls.filter((call) => call.method === "POST")).toEqual([
      { method: "POST", path: `/api/applications/4/${stage}`, body: undefined },
    ]));
  });

  it("says the reader could not use its tab, not why, and Retry reads it again once", async () => {
    const reason = "Your tab 812 is not in the group yet: wait, then call tabs_context_mcp.";
    const error = { form_agent_error: "form_agent_tab", form_agent_reason: reason };
    const row = aRow({ id: 4, offer_id: 4, title: "Agent de quai", state: "created", ...error, cause: { code: "tab_unusable", count: null } });
    const calls = await openBoard(applicationsRoutes({ in_progress: [row] }));

    expect(rowOf("Agent de quai").getByRole("alert").textContent).toBe(fr["applications.cause.tab_unusable"]);
    expect(rowOf("Agent de quai").queryByText(reason)).toBeNull(); // the owner's, in the row's data
    fireEvent.click(rowOf("Agent de quai").getByRole("button", { name: fr["applications.retry"] }));
    await waitFor(() => expect(calls.filter((call) => call.method === "POST")).toEqual([
      { method: "POST", path: "/api/applications/4/retry-capture", body: undefined },
    ]));
  });

  it("loads the board again on a 409, and shows where the row stands", async () => {
    const row = aRow({ id: 4, offer_id: 4, state: "form_captured", draft_error: "drafting_failed", cause: stepFailed });
    let board = boardOf({ in_progress: [row] });
    await openBoard({
      "GET /api/applications": () => board,
      "POST /api/applications/4/draft": () => {
        board = boardOf({ waiting: [aRow({ id: 4, offer_id: 4, state: "drafted" })] });
        return new Response("{}", { status: 409 });
      },
    });
    fireEvent.click(rowOf("Chef de quai").getByRole("button", { name: fr["applications.retry"] }));

    expect(await screen.findByText(fr["applications.state.drafted"])).toBeTruthy();
    expect(screen.queryByRole("button", { name: fr["applications.retry"] })).toBeNull();
  });

  it("says so on the row after another failure, keeps the button, and a second click retries again", async () => {
    const row = aRow({ id: 4, offer_id: 4, state: "filled", review_error: "review_failed", cause: stepFailed });
    let fails = true;
    let board = boardOf({ in_progress: [row] });
    const calls = await openBoard({
      "GET /api/applications": () => board,
      "POST /api/applications/4/review": () => {
        if (fails) return new Response("boom", { status: 500 });
        board = boardOf({ in_progress: [{ ...row, review_error: null, cause: null, running: "review" }] });
        return new Response(null, { status: 202 });
      },
    });
    const button = () => rowOf("Chef de quai").getByRole("button", { name: fr["applications.retry"] }) as HTMLButtonElement;
    fireEvent.click(button());

    expect(await rowOf("Chef de quai").findByText(fr["applications.retry_failed"])).toBeTruthy();
    expect(rowOf("Chef de quai").getByText(fr["applications.cause.step_failed"])).toBeTruthy();
    expect(button().disabled).toBe(false);

    fails = false;
    fireEvent.click(button());
    expect((await rowOf("Chef de quai").findByRole("status")).textContent).toBe(fr["applications.running.review"]);
    expect(rowOf("Chef de quai").queryByText(fr["applications.retry_failed"])).toBeNull();
    expect(calls.filter((call) => call.method === "POST")).toHaveLength(2);
  });
});

describe("the form read in Chrome that failed or stopped", () => {
  const codes = ["form_agent_chrome", "form_agent_timeout", "form_agent_unreadable", "form_agent_failed"];
  const li = (title: string) => screen.getByRole("heading", { name: title }).closest("li") as HTMLElement;
  const rowOf = (title: string) => within(li(title));
  const failed = (overrides = {}) =>
    aRow({ id: 4, offer_id: 4, title: "Agent de quai", state: "created", form_url_error: "form_not_allowed", cause: stepFailed, ...overrides });
  // A stop at a sign-in page or a captcha, as the server words its cause.
  const stopped = (code: "form_agent_sign_in" | "form_agent_captcha") =>
    failed({ form_agent_error: code, cause: { code: code === "form_agent_sign_in" ? "sign_in" : "captcha", count: null } });

  async function openBoard(routes: Record<string, unknown>, language: "fr" | "en" = "fr") {
    const calls = fakeApi({ ...reviewRoutes(), ...applicationsRoutes(), ...routes });
    if (language === "en") localStorage.setItem("applai.language", "en");
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: (language === "en" ? en : fr)["nav.applications"] }));
    await screen.findAllByRole("region");
    return calls;
  }

  it.each(codes.flatMap((code) => [["fr", fr, code] as const, ["en", en, code] as const]))(
    "says a step failed, not why, with Retry on the row, in %s: %s",
    async (language, words, code) => {
      const fine = aRow({ id: 5, offer_id: 5, title: "Poste sain", state: "created", form_url_error: "form_not_allowed", cause: noForm });
      await openBoard(applicationsRoutes({ in_progress: [failed({ form_agent_error: code }), fine] }), language);

      const row = rowOf("Agent de quai");
      expect(row.getAllByRole("alert").map((alert) => alert.textContent)).toEqual([words["applications.cause.step_failed"]]);
      expect(row.queryByText((words as Record<string, string>)[`message.${code}`] as string)).toBeNull(); // the Trace's
      expect(row.getByRole("button", { name: words["applications.retry"] })).toBeTruthy();
      expect(rowOf("Poste sain").queryByRole("button", { name: words["applications.retry"] })).toBeNull();
    },
  );

  it.each(["form_not_allowed", "form_not_read"])(
    "shows the agent's reason as the row's only line, with Retry and Drop: %s",
    async (stop) => {
      const reason = "Le site demande de créer un compte candidat";
      await openBoard(
        applicationsRoutes({
          in_progress: [failed({ form_url_error: stop, form_agent_error: "form_agent_failed", form_agent_reason: reason, cause: { code: "closed", count: null } })],
        }),
      );

      const row = rowOf("Agent de quai");
      expect(row.getAllByRole("alert").map((alert) => alert.textContent)).toEqual([reason]);
      expect(row.queryByText(fr["message.form_agent_failed"])).toBeNull();
      expect(row.queryByText(fr[`message.${stop}` as "message.form_not_allowed"])).toBeNull();
      expect(row.getByRole("button", { name: fr["validation.drop"] })).toBeTruthy();
      expect(row.getByRole("button", { name: fr["applications.retry"] })).toBeTruthy();
    },
  );

  it("reads the form again once from a row the reader closed, and keeps its reason when the read fails again", async () => {
    const reason = "La page de l'offre renvoie une erreur";
    const row = failed({ form_agent_error: "form_agent_failed", form_agent_reason: reason, cause: { code: "closed", count: null } });
    let reads = 0;
    let board = applicationsRoutes({ in_progress: [row] })["GET /api/applications"];
    const calls = await openBoard({
      "GET /api/applications": () => board,
      "POST /api/applications/4/retry-capture": () => {
        reads += 1;
        board = applicationsRoutes({ in_progress: [{ ...row, form_agent_reason: "Le site est tombé" }] })["GET /api/applications"];
        return new Response(null, { status: 202 });
      },
    });
    const button = rowOf("Agent de quai").getByRole("button", { name: fr["applications.retry"] }) as HTMLButtonElement;
    fireEvent.click(button);
    fireEvent.click(button);

    expect(await rowOf("Agent de quai").findByText("Le site est tombé")).toBeTruthy(); // the new failure replaces the old
    expect(reads).toBe(1);
    expect(calls.filter((call) => call.method === "POST")).toEqual([
      { method: "POST", path: "/api/applications/4/retry-capture", body: undefined },
    ]);
    expect(rowOf("Agent de quai").getByRole("button", { name: fr["applications.retry"] })).toBeTruthy(); // it can go on
  });

  it("shows the field to paste a form URL on a row whose form the reader did not find, and a paste reads again", async () => {
    const reason = "Postuler n'ouvre aucun formulaire";
    const lever = "https://jobs.lever.co/brindille-logistique/chef-de-quai";
    const page = "https://www.welcometothejungle.com/fr/companies/brindille-logistique/jobs/chef-de-quai";
    const row = failed({ form_url: page, form_url_error: null, form_agent_error: "form_agent_failed", form_agent_reason: reason, cause: { code: "closed", count: null } });
    const calls = await openBoard({
      ...applicationsRoutes({ in_progress: [row] }),
      "PUT /api/applications/4/form-url": { form_url: lever, form_url_error: null },
    });
    const card = rowOf("Agent de quai");

    expect(card.getByText(reason)).toBeTruthy();
    fireEvent.change(card.getByLabelText(fr["applications.form_url.label"]), { target: { value: lever } });
    fireEvent.click(card.getByRole("button", { name: fr["applications.form_url.save"] }));

    expect((await card.findByRole("link", { name: fr["applications.form"] })).getAttribute("href")).toBe(lever);
    expect(card.queryByText(reason)).toBeNull(); // the line goes once the URL is saved
    expect(calls.filter((call) => call.method === "PUT")).toEqual([
      { method: "PUT", path: "/api/applications/4/form-url", body: { url: lever } },
    ]);
  });

  it("offers no field to paste a form URL on a row whose offer the site closed", async () => {
    const row = failed({ form_agent_error: "form_agent_failed", form_agent_reason: "La page dit que l'offre est fermée", offer_closed: true, cause: { code: "closed", count: null } });
    await openBoard(applicationsRoutes({ in_progress: [row] }));

    expect(rowOf("Agent de quai").queryByLabelText(fr["applications.form_url.label"])).toBeNull();
  });

  it("offers no Retry on a row whose offer the site closed", async () => {
    const row = failed({ form_agent_error: "form_agent_failed", form_agent_reason: "La page dit que l'offre est fermée", offer_closed: true, cause: { code: "closed", count: null } });
    await openBoard(applicationsRoutes({ in_progress: [row] }));

    expect(rowOf("Agent de quai").queryByRole("button", { name: fr["applications.retry"] })).toBeNull();
  });

  it("calls the retry once on a double click, then shows the agent running", async () => {
    const row = failed({ form_agent_error: "form_agent_timeout" });
    let board = applicationsRoutes({ in_progress: [row] })["GET /api/applications"];
    const calls = await openBoard({
      "GET /api/applications": () => board,
      "POST /api/applications/4/retry-capture": () => {
        board = applicationsRoutes({ in_progress: [{ ...row, form_agent_error: null, cause: null, running: "form_reader" }] })["GET /api/applications"];
        return new Response(null, { status: 202 });
      },
    });
    const button = rowOf("Agent de quai").getByRole("button", { name: fr["applications.retry"] }) as HTMLButtonElement;
    fireEvent.click(button);
    fireEvent.click(button);

    expect((await rowOf("Agent de quai").findByRole("status")).textContent).toBe(fr["applications.running.form_reader"]);
    expect(rowOf("Agent de quai").queryByText(fr["applications.cause.step_failed"])).toBeNull(); // the line goes with the cause
    expect(calls.filter((call) => call.method === "POST")).toEqual([
      { method: "POST", path: "/api/applications/4/retry-capture", body: undefined },
    ]);
  });

  it("keeps the line and changes nothing on the row when the retry call fails", async () => {
    const calls = await openBoard({
      ...applicationsRoutes({ in_progress: [failed({ form_agent_error: "form_agent_failed" })] }),
      "POST /api/applications/4/retry-capture": () => new Response("boom", { status: 500 }),
    });
    const row = rowOf("Agent de quai");
    fireEvent.click(row.getByRole("button", { name: fr["applications.retry"] }));

    expect(await row.findByText(fr["applications.retry_failed"])).toBeTruthy();
    expect(row.getByText(fr["applications.cause.step_failed"])).toBeTruthy();
    expect((row.getByRole("button", { name: fr["applications.retry"] }) as HTMLButtonElement).disabled).toBe(false);
    expect(calls.filter((call) => call.method === "GET" && call.path === "/api/applications")).toHaveLength(1);
  });

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("opens the tab at a sign-in page, then offers Resume, not Retry, in %s", async (language, words) => {
    const fine = aRow({ id: 5, offer_id: 5, title: "Poste sain", state: "created", form_url_error: "form_not_allowed", cause: noForm });
    await openBoard(applicationsRoutes({ in_progress: [stopped("form_agent_sign_in"), fine] }), language);

    const row = rowOf("Agent de quai");
    expect(row.getAllByRole("alert").map((alert) => alert.textContent)).toEqual([words["applications.cause.sign_in"]]);
    expect(row.queryByRole("button", { name: words["applications.resume"] })).toBeNull();
    fireEvent.click(row.getByRole("link", { name: words["applications.cause.open_tab"] }));
    expect(row.getByRole("button", { name: words["applications.resume"] })).toBeTruthy();
    expect(row.queryByRole("button", { name: words["applications.retry"] })).toBeNull();
    expect(rowOf("Poste sain").queryByRole("button", { name: words["applications.resume"] })).toBeNull();
  });

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("offers Resume at once at a captcha, in %s", async (language, words) => {
    await openBoard(applicationsRoutes({ in_progress: [stopped("form_agent_captcha")] }), language);

    const row = rowOf("Agent de quai");
    expect(row.getAllByRole("alert").map((alert) => alert.textContent)).toEqual([words["applications.cause.captcha"]]);
    expect(row.getByRole("button", { name: words["applications.resume"] })).toBeTruthy();
    expect(row.queryByRole("link", { name: words["applications.cause.open_tab"] })).toBeNull();
  });

  it("calls resume-capture once on a double click, then shows the agent running", async () => {
    const row = stopped("form_agent_sign_in");
    let board = applicationsRoutes({ in_progress: [row] })["GET /api/applications"];
    const calls = await openBoard({
      "GET /api/applications": () => board,
      "POST /api/applications/4/resume-capture": () => {
        board = applicationsRoutes({ in_progress: [{ ...row, form_agent_error: null, cause: null, running: "form_reader" }] })["GET /api/applications"];
        return new Response(null, { status: 202 });
      },
    });
    fireEvent.click(rowOf("Agent de quai").getByRole("link", { name: fr["applications.cause.open_tab"] }));
    const button = rowOf("Agent de quai").getByRole("button", { name: fr["applications.resume"] }) as HTMLButtonElement;
    fireEvent.click(button);
    fireEvent.click(button);

    expect((await rowOf("Agent de quai").findByRole("status")).textContent).toBe(fr["applications.running.form_reader"]);
    expect(rowOf("Agent de quai").queryByText(fr["applications.cause.sign_in"])).toBeNull();
    expect(calls.filter((call) => call.method === "POST")).toEqual([
      { method: "POST", path: "/api/applications/4/resume-capture", body: undefined },
    ]);
  });

  it("disables the button while the call is pending", async () => {
    let answer: (response: Response) => void = () => {};
    await openBoard({
      ...applicationsRoutes({ in_progress: [stopped("form_agent_captcha")] }),
      "POST /api/applications/4/resume-capture": () => new Promise<Response>((resolve) => (answer = resolve)),
    });
    const button = rowOf("Agent de quai").getByRole("button", { name: fr["applications.resume"] }) as HTMLButtonElement;
    fireEvent.click(button);

    await waitFor(() => expect(button.disabled).toBe(true));
    await act(async () => answer(new Response(null, { status: 202 })));
    await waitFor(() => expect(button.disabled).toBe(false));
  });

  it("shows the message of a 409 on the row and keeps the stop", async () => {
    await openBoard({
      ...applicationsRoutes({ in_progress: [stopped("form_agent_captcha")] }),
      "POST /api/applications/4/resume-capture": () =>
        Response.json({ detail: "The form of application 4 is being read." }, { status: 409 }),
    });
    const row = rowOf("Agent de quai");
    fireEvent.click(row.getByRole("button", { name: fr["applications.resume"] }));

    expect(await row.findByText("The form of application 4 is being read.")).toBeTruthy();
    expect(row.getByText(fr["applications.cause.captcha"])).toBeTruthy();
    expect((row.getByRole("button", { name: fr["applications.resume"] }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("shows that the resume did not start when the call fails, and lets the candidate try again", async () => {
    const calls = await openBoard({
      ...applicationsRoutes({ in_progress: [stopped("form_agent_captcha")] }),
      "POST /api/applications/4/resume-capture": () => new Response("boom", { status: 500 }),
    });
    const row = rowOf("Agent de quai");
    fireEvent.click(row.getByRole("button", { name: fr["applications.resume"] }));

    expect(await row.findByText(fr["applications.retry_failed"])).toBeTruthy();
    expect(row.getByText(fr["applications.cause.captcha"])).toBeTruthy();
    expect((row.getByRole("button", { name: fr["applications.resume"] }) as HTMLButtonElement).disabled).toBe(false);
    expect(calls.filter((call) => call.method === "GET" && call.path === "/api/applications")).toHaveLength(1);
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

  it("opens the « ⋯ » menu upward near the bottom of the viewport and downward otherwise", async () => {
    vi.spyOn(window, "innerHeight", "get").mockReturnValue(800);
    await openScreen(
      applicationsRoutes({
        waiting: [
          aRow({ id: 1, offer_id: 1, title: "Premier poste" }),
          aRow({ id: 2, offer_id: 2, title: "Dernier poste" }),
        ],
      }),
    );

    const rows = groupNamed(fill(fr["applications.group.in_progress"], { n: 2 })).getAllByRole("listitem");
    const topMenu = within(rows[0] as HTMLElement).getByLabelText(fr["applications.more"]).closest("details") as HTMLDetailsElement;
    const bottomMenu = within(rows[1] as HTMLElement).getByLabelText(fr["applications.more"]).closest("details") as HTMLDetailsElement;

    topMenu.getBoundingClientRect = () => ({ top: 100, bottom: 144, left: 0, right: 0, width: 44, height: 44, x: 0, y: 100, toJSON: () => ({}) });
    bottomMenu.getBoundingClientRect = () => ({ top: 720, bottom: 764, left: 0, right: 0, width: 44, height: 44, x: 0, y: 720, toJSON: () => ({}) });

    fireEvent.click(within(topMenu).getByText((_, el) => el?.tagName === "SUMMARY"));
    const topPanel = within(topMenu).getByRole("link", { name: fr["applications.offer"] }).parentElement as HTMLElement;
    expect(topPanel.className).toContain("mt-2");
    expect(topPanel.className).not.toContain("bottom-full");

    fireEvent.click(within(bottomMenu).getByText((_, el) => el?.tagName === "SUMMARY"));
    const bottomPanel = within(bottomMenu).getByRole("link", { name: fr["applications.offer"] }).parentElement as HTMLElement;
    expect(bottomPanel.className).toContain("bottom-full");
    expect(bottomPanel.className).toContain("mb-2");
    expect(bottomPanel.className).not.toContain("mt-2");
  });
});

describe("a send that failed", () => {
  const form = "https://jobs.lever.co/brindille/1/apply";
  const failed = aRow({ state: "validated", form_url: form, send_error: "send_not_confirmed", cause: stepFailed });
  const boardOf = (row: ReturnType<typeof aRow>) => applicationsRoutes({ waiting: [row] })["GET /api/applications"];
  const rowOf = () => within(screen.getByRole("heading", { name: "Chef de quai" }).closest("li") as HTMLElement);
  const posts = (calls: { method: string; path: string }[]) => calls.filter((call) => call.method === "POST").map((call) => call.path);

  async function openBoard(routes: Record<string, unknown>, language: "fr" | "en" = "fr") {
    const calls = fakeApi({ ...reviewRoutes(), ...applicationsRoutes(), ...routes });
    if (language === "en") localStorage.setItem("applai.language", "en");
    render(<App />);
    const words = language === "en" ? en : fr;
    fireEvent.click(screen.getByRole("button", { name: words["nav.applications"] }));
    await screen.findAllByRole("region");
    return calls;
  }

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("shows on the row, in place of the gate, with the form and I applied, in %s", async (language, words) => {
    await openBoard({ "GET /api/applications": boardOf(failed) }, language);

    const row = rowOf();
    expect(row.getByRole("alert").textContent).toBe(words["applications.cause.step_failed"]);
    expect(row.queryByText(words["message.send_not_confirmed"])).toBeNull(); // the Trace says why
    expect(row.queryByText(words["applications.next.validated"])).toBeNull();
    expect(row.getByRole("link", { name: words["applications.form"] }).getAttribute("href")).toBe(form);
    expect(row.getByRole("button", { name: words["applications.sent_outside.open"] })).toBeTruthy();
    expect(row.getByRole("button", { name: words["validation.open"] })).toBeTruthy();
  });

  it("offers I applied on a failed send with no form, and records it once confirmed", async () => {
    let board = boardOf({ ...failed, form_url: null });
    const calls = await openBoard({
      "GET /api/applications": () => board,
      "POST /api/applications/1/sent-outside": () => {
        board = applicationsRoutes({ sent: [{ ...failed, state: "sent", send_error: null, cause: null }] })["GET /api/applications"];
        return new Response(null, { status: 204 });
      },
    });

    expect(rowOf().queryByRole("link", { name: fr["applications.form"] })).toBeNull();
    fireEvent.click(rowOf().getByRole("button", { name: fr["applications.sent_outside.open"] }));
    fireEvent.click(screen.getByRole("button", { name: fr["applications.sent_outside.confirm"] }));

    expect(await screen.findByText(fr["applications.state.sent"])).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(posts(calls)).toEqual(["/api/applications/1/sent-outside"]);
  });

  it("shows the gate again and no failure once the send is authorized again", async () => {
    let board = boardOf(failed);
    const calls = await openBoard({
      "GET /api/applications": () => board,
      "GET /api/applications/1/review": aFormReview({ state: "validated", form_url: form, send_error: "send_not_confirmed" }),
      "POST /api/applications/1/validate-and-authorize": () => {
        board = boardOf({ ...failed, send_error: null, cause: null });
        return new Response(null, { status: 204 });
      },
    });
    fireEvent.click(rowOf().getByRole("button", { name: fr["validation.open"] }));
    fireEvent.click(await screen.findByRole("button", { name: fr["validation.all_good"] }));
    fireEvent.click(await screen.findByRole("button", { name: fr["correct.back"] }));

    await waitFor(() => expect(rowOf().getByText(fr["applications.next.validated"])).toBeTruthy());
    expect(screen.queryByRole("alert")).toBeNull();
    expect(posts(calls)).toEqual(["/api/applications/1/validate-and-authorize"]);
  });

  it("shows no failure on a row that is not validated", async () => {
    await openBoard({ "GET /api/applications": boardOf({ ...failed, state: "form_checked", cause: null }) });

    expect(screen.queryByRole("alert")).toBeNull();
    expect(rowOf().getByText(fr["applications.next.form_checked"])).toBeTruthy();
  });
});
