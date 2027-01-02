import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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
const stepFailed = { code: "step_failed", count: null } as const;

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

  it("shows the running agent, not where it stands, while an agent works on a waiting row", async () => {
    const row = aRow({ state: "drafted", running: "drafting_judge" });
    await openScreen(applicationsRoutes({ waiting: [row] }));

    expect(rowOf("Chef de quai").getByRole("status").textContent).toBe(fr["applications.running.drafting_judge"]);
    expect(screen.queryByText(fr["applications.where.drafted"])).toBeNull();
  });

  it("keeps the words on a row whose fill_error the row does not show, past answers_checked", async () => {
    const reviewed = aRow({ state: "reviewed", fill_error: "fill_again_not_loaded" });
    await openScreen(applicationsRoutes({ waiting: [reviewed] }));

    expect(rowOf("Chef de quai").getByText(fr["applications.where.filled"])).toBeTruthy();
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

describe("resuming an application whose stage failed", () => {
  const stages = [
    ["draft", "form_captured", { draft_error: "drafting_failed" }],
    ["fill", "answers_checked", { fill_error: "fill_not_loaded" }],
    ["review", "filled", { review_error: "review_failed" }],
  ] as const;
  const rowOf = (title: string) => within(screen.getByRole("heading", { name: title }).closest("li") as HTMLElement);
  const boardOf = (groups: Parameters<typeof applicationsRoutes>[0]) => applicationsRoutes(groups)["GET /api/applications"];

  it.each(stages)("asks for the tab after a failed %s, never the stage's own route", async (_, state, error) => {
    const row = aRow({ id: 4, offer_id: 4, title: "Agent de quai", state, ...error, cause: stepFailed });
    const calls = await openScreen({ ...applicationsRoutes({ in_progress: [row] }), "POST /api/applications/4/resume": new Response(null, { status: 202 }) });
    fireEvent.click(rowOf("Agent de quai").getByRole("button", { name: fr["applications.resume"] }));

    await waitFor(() => expect(calls.filter((call) => call.method === "POST")).toEqual([
      { method: "POST", path: "/api/applications/4/resume", body: undefined },
    ]));
  });

  it("loads the board again on a 409, and shows where the row stands with the refusal", async () => {
    const row = aRow({ id: 4, offer_id: 4, state: "form_captured", draft_error: "drafting_failed", cause: stepFailed });
    let board = boardOf({ in_progress: [row] });
    await openScreen({
      ...applicationsRoutes(),
      "GET /api/applications": () => board,
      "POST /api/applications/4/resume": () => {
        board = boardOf({ waiting: [aRow({ id: 4, offer_id: 4, state: "validated" })] });
        return Response.json({ detail: "refused_validated" }, { status: 409 });
      },
    });
    fireEvent.click(rowOf("Chef de quai").getByRole("button", { name: fr["applications.resume"] }));

    expect(await screen.findByText(fr["applications.state.validated"])).toBeTruthy();
    expect(screen.getByText(fr["message.refused_validated"])).toBeTruthy();
    expect(screen.queryByRole("button", { name: fr["applications.resume"] })).toBeNull();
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
    return openScreen({ ...applicationsRoutes(), ...routes }, language);
  }

  it.each(codes.flatMap((code) => [["fr", fr, code] as const, ["en", en, code] as const]))(
    "says a step failed, not why, with Resume on the row, in %s: %s",
    async (language, words, code) => {
      await openBoard(applicationsRoutes({ in_progress: [failed({ form_agent_error: code })] }), language);

      const row = rowOf("Agent de quai");
      expect(row.getAllByRole("alert").map((alert) => alert.textContent)).toEqual([words["applications.cause.step_failed"]]);
      expect(row.queryByText((words as Record<string, string>)[`message.${code}`] as string)).toBeNull(); // the Trace's
      expect(row.getByRole("button", { name: words["applications.resume"] })).toBeTruthy();
    },
  );

  it.each(["form_not_allowed", "form_not_read"])(
    "shows the agent's reason as the row's only line, with Resume, and Drop in the menu: %s",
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
      expect(row.getByRole("button", { name: fr["validation.drop"] }).closest("details")).not.toBeNull();
      expect(row.getByRole("button", { name: fr["applications.resume"] })).toBeTruthy();
    },
  );

  it("shows the field to paste a form URL on a row whose form the reader did not find, and a paste clears the line", async () => {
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

  it("offers no Resume on a row whose offer the site closed", async () => {
    const row = failed({ form_agent_error: "form_agent_failed", form_agent_reason: "La page dit que l'offre est fermée", offer_closed: true, cause: { code: "closed", count: null } });
    await openBoard(applicationsRoutes({ in_progress: [row] }));

    expect(rowOf("Agent de quai").queryByRole("button", { name: fr["applications.resume"] })).toBeNull();
  });

  it.each([
    ["fr", fr, "form_agent_sign_in", "sign_in"],
    ["en", en, "form_agent_sign_in", "sign_in"],
    ["fr", fr, "form_agent_captcha", "captcha"],
    ["en", en, "form_agent_captcha", "captcha"],
  ] as const)("offers Resume at once at a stop, in %s: %s", async (language, words, code, cause) => {
    await openBoard(applicationsRoutes({ in_progress: [stopped(code)] }), language);

    const row = rowOf("Agent de quai");
    expect(row.getAllByRole("alert").map((alert) => alert.textContent)).toEqual([words[`applications.cause.${cause}`]]);
    expect(row.getByRole("button", { name: words["applications.resume"] })).toBeTruthy();
  });
});

describe("a send that failed", () => {
  const form = "https://jobs.lever.co/brindille/1/apply";
  const failed = aRow({ state: "validated", form_url: form, send_error: "send_not_confirmed", cause: stepFailed });
  const boardOf = (row: ReturnType<typeof aRow>) => applicationsRoutes({ waiting: [row] })["GET /api/applications"];
  const rowOf = () => within(screen.getByRole("heading", { name: "Chef de quai" }).closest("li") as HTMLElement);
  const posts = (calls: { method: string; path: string }[]) => calls.filter((call) => call.method === "POST").map((call) => call.path);

  async function openBoard(routes: Record<string, unknown>, language: "fr" | "en" = "fr") {
    return openScreen({ ...applicationsRoutes(), ...routes }, language);
  }

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("shows on the row, in place of its words, with the form and I applied, in %s", async (language, words) => {
    await openBoard({ "GET /api/applications": boardOf(failed) }, language);

    const row = rowOf();
    expect(row.getByRole("alert").textContent).toBe(words["applications.cause.step_failed"]);
    expect(row.queryByText(words["message.send_not_confirmed"])).toBeNull(); // the Trace says why
    expect(row.queryByText(words["applications.state.validated"])).toBeNull();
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

  it("shows the state again and no failure once the send is authorized again", async () => {
    let board = boardOf(failed);
    const calls = await openBoard({
      "GET /api/applications": () => board,
      "GET /api/applications/1/review": aFormReview({ state: "validated", form_url: form, send_error: "send_not_confirmed" }),
      "POST /api/applications/1/validate-and-authorize": () => {
        board = boardOf({ ...failed, send_error: null, send_authorized: true, cause: null });
        return new Response(null, { status: 204 });
      },
    });
    fireEvent.click(rowOf().getByRole("button", { name: fr["validation.open"] }));
    fireEvent.click(await screen.findByRole("button", { name: fr["validation.all_good"] }));
    fireEvent.click(await screen.findByRole("button", { name: fr["correct.back"] }));

    await waitFor(() => expect(rowOf().getByText(fr["applications.where.send_queued"])).toBeTruthy());
    expect(screen.queryByRole("alert")).toBeNull();
    expect(posts(calls)).toEqual(["/api/applications/1/validate-and-authorize"]);
  });

  it("shows no failure on a row that is not validated", async () => {
    await openBoard({ "GET /api/applications": boardOf({ ...failed, state: "form_checked", cause: null }) });

    expect(screen.queryByRole("alert")).toBeNull();
    expect(rowOf().getByText(fr["applications.where.filled"])).toBeTruthy();
  });
});
