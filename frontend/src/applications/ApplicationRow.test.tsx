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
    const agents = ["form_capture", "company_reader", "drafting", "drafting_judge", "cv_tailoring", "filling", "review", "prep_sheet", "training_feedback", "training_translation"] as const;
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

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("says in %s why a closed tab refuses the resume, never the code", async (language, words) => {
    if (language === "en") localStorage.setItem("applai.language", "en");
    fakeApi({
      ...reviewRoutes(),
      ...applicationsRoutes({ in_progress: [stopped("form_agent_captcha")] }),
      "POST /api/applications/4/resume-capture": () => Response.json({ detail: "refused_tab_closed" }, { status: 409 }),
    });
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: words["nav.applications"] }));
    await screen.findAllByRole("region");
    fireEvent.click(rowOf("Agent de quai").getByRole("button", { name: words["applications.resume"] }));

    expect(await rowOf("Agent de quai").findByText(words["message.refused_tab_closed"])).toBeTruthy();
    expect(rowOf("Agent de quai").queryByText("refused_tab_closed")).toBeNull();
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

    fireEvent.click(await screen.findByRole("button", { name: `${fr["applications.toggle.sent"]} 1` }));
    expect(screen.getByRole("button", { name: "Chef de quai" })).toBeTruthy();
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
