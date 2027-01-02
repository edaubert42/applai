import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { Row } from "../api";
import { aRow, applicationsRoutes, fakeApi, reviewRoutes } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

const LANGUAGES = [["fr", fr], ["en", en]] as const;
const FORM = "https://jobs.lever.co/brindille-logistique/chef-de-quai";
const stepFailed = { code: "step_failed", count: null } as const;
const li = (title = "Chef de quai") => screen.getByRole("heading", { name: title }).closest("li") as HTMLElement;
const row = (title?: string) => within(li(title));
const inMenu = (element: HTMLElement) => element.closest("details") !== null;
const board = (...rows: Row[]) => applicationsRoutes({ in_progress: rows });

async function open(routes: Record<string, unknown>, language: "fr" | "en" = "fr") {
  const calls = fakeApi({ ...reviewRoutes(), ...routes });
  localStorage.setItem("applai.language", language);
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: (language === "en" ? en : fr)["nav.applications"] }));
  await screen.findAllByRole("region");
  return calls;
}

const posts = (calls: { method: string; path: string }[]) => calls.filter((call) => call.method === "POST").map((call) => call.path);
const segments = () => Array.from(li().querySelectorAll<HTMLElement>("[data-step]")).map((segment) => segment.dataset.step);

describe("a row of To finalize", () => {
  it.each(LANGUAGES)("shows its logo, company, title, step, gauge, time, Resume and More actions, in %s", async (language, words) => {
    await open(board(aRow({ state: "drafted", contract_type: "permanent", tab_open: true, fast_apply_at: "2026-11-20T09:00:00Z" })), language);

    expect(li().querySelector("[aria-hidden='true']")).toBeTruthy(); // the logo's initials
    expect(row().getByText("Brindille Logistique")).toBeTruthy();
    expect(row().getByText(words["applications.where.drafted"])).toBeTruthy();
    const step = words["applications.gauge"].replace("{n}", "2").replace("{step}", words["applications.step.texts"]);
    expect(row().getByRole("img", { name: step })).toBeTruthy();
    expect(segments()).toEqual(["done", "current", "next", "next"]);
    expect(li().querySelector("time")?.getAttribute("datetime")).toBe("2026-11-20T09:30:00Z");
    expect(inMenu(row().getByRole("button", { name: words["applications.resume"] }))).toBe(false);
    expect(row().getByLabelText(words["applications.more"])).toBeTruthy();
    for (const gone of [words["contract.permanent"], words["card.fastApply"]]) expect(row().queryByText(gone)).toBeNull();
  });

  it.each(LANGUAGES)("says where each application stands in words, in %s", async (language, words) => {
    const cases: [Partial<Row>, string, string[]][] = [
      [{ state: "created" }, words["applications.where.created"], ["next", "next", "next", "next"]],
      [{ state: "created", by_hand_at: "2026-12-01T09:00:00Z" }, words["applications.where.created"], ["next", "next", "next", "next"]],
      [{ state: "created", running: "form_reader" }, words["applications.running.form_reader"], ["current", "next", "next", "next"]],
      [{ state: "answers_checked", running: "form_filler", agent_state: "running" }, words["applications.agent.running"], ["done", "done", "current", "next"]],
      [{ state: "form_captured" }, words["applications.state.form_captured"], ["current", "next", "next", "next"]],
      [{ state: "drafted" }, words["applications.where.drafted"], ["done", "current", "next", "next"]],
      [{ state: "answers_checked" }, words["applications.state.answers_checked"], ["done", "done", "current", "next"]],
      [{ state: "filled" }, words["applications.where.filled"], ["done", "done", "done", "current"]],
      [{ state: "reviewed", agent_state: "to_validate" }, words["applications.where.filled"], ["done", "done", "done", "current"]],
      [{ state: "form_checked" }, words["applications.where.filled"], ["done", "done", "done", "current"]],
      [{ state: "validated" }, words["applications.state.validated"], ["done", "done", "done", "current"]],
    ];
    const rows = cases.map(([fields], i) => aRow({ id: i + 1, offer_id: i + 1, title: `Poste ${i}`, ...fields }));
    await open(board(...rows), language);

    for (const [i, [, text, gauge]] of cases.entries()) {
      expect(row(`Poste ${i}`).getByText(text)).toBeTruthy();
      expect(Array.from(li(`Poste ${i}`).querySelectorAll<HTMLElement>("[data-step]")).map((s) => s.dataset.step)).toEqual(gauge);
    }
  });

  it.each(LANGUAGES)("puts the cause that blocks it in the step's place, in red, with Resume, in %s", async (language, words) => {
    await open(board(aRow({ state: "drafted", cause: { code: "questions_missing", count: 2 } })), language);

    const cause = row().getByRole("alert");
    expect(cause.textContent).toBe(words["applications.cause.questions_missing.other"].replace("{n}", "2"));
    expect(cause.className).toContain("text-minus");
    expect(row().queryByText(words["applications.where.drafted"])).toBeNull();
    expect(segments()).toEqual(["done", "blocked", "next", "next"]);
    expect(row().getByRole("button", { name: words["applications.resume"] })).toBeTruthy();
  });

  it.each(LANGUAGES)("has no Resume but Drop application once the site closed the offer, in %s", async (language, words) => {
    await open(board(aRow({ state: "drafted", offer_closed: true, cause: { code: "questions_missing", count: 2 } })), language);

    expect(row().getByRole("alert").textContent).toBe(words["applications.offer_closed"]);
    expect(row().queryByRole("button", { name: words["applications.resume"] })).toBeNull();
    expect(inMenu(row().getByRole("button", { name: words["validation.drop"] }))).toBe(false);
  });

  it.each(LANGUAGES)("says the offer closed rather than an older reason of the form reader, in %s", async (language, words) => {
    const reason = "Le site demande de créer un compte candidat";
    await open(board(aRow({ state: "created", offer_closed: true, form_agent_reason: reason, cause: { code: "closed", count: null } })), language);

    expect(row().getByRole("alert").textContent).toBe(words["applications.offer_closed"]);
    expect(row().queryByText(reason)).toBeNull();
  });

  it.each(LANGUAGES)("has no Resume once validated:a queued send says so, a failed one keeps its buttons, in %s", async (language, words) => {
    const queued = aRow({ state: "validated", form_url: FORM, send_authorized: true });
    const failed = aRow({ id: 2, offer_id: 2, title: "Magasinier", state: "validated", form_url: FORM, send_error: "send_not_confirmed", cause: stepFailed });
    await open(applicationsRoutes({ waiting: [queued, failed] }), language);

    expect(screen.queryByRole("button", { name: words["applications.resume"] })).toBeNull();
    expect(row().getByText(words["applications.where.send_queued"])).toBeTruthy();
    expect(inMenu(row().getByRole("link", { name: words["applications.form"] }))).toBe(true);
    expect(inMenu(row("Magasinier").getByRole("link", { name: words["applications.form"] }))).toBe(false);
    expect(inMenu(row("Magasinier").getByRole("button", { name: words["applications.sent_outside.open"] }))).toBe(false);
    expect(row("Magasinier").getByRole("alert").textContent).toBe(words["applications.cause.step_failed"]);
  });

  it("keeps Correct and final validation behind More actions, and neither on a copilot application", async () => {
    const copilot = { copilot_at: "2026-12-04T09:30:00Z" };
    const rows = (["drafted", "reviewed", "drafted", "reviewed"] as const).map((state, i) =>
      aRow({ id: i + 1, offer_id: i + 1, title: `Poste ${i}`, state, ...(i > 1 ? copilot : {}) }),
    );
    await open(board(...rows));

    expect(inMenu(row("Poste 0").getByRole("button", { name: fr["correct.open"] }))).toBe(true);
    expect(row("Poste 0").queryByRole("button", { name: fr["validation.open"] })).toBeNull();
    expect(inMenu(row("Poste 1").getByRole("button", { name: fr["validation.open"] }))).toBe(true);
    expect(row("Poste 1").queryByRole("button", { name: fr["correct.open"] })).toBeNull();
    for (const title of ["Poste 2", "Poste 3"]) {
      expect(row(title).queryByRole("button", { name: fr["correct.open"] })).toBeNull();
      expect(row(title).queryByRole("button", { name: fr["validation.open"] })).toBeNull();
    }
  });

  it.each(LANGUAGES)("holds every other action behind More actions, and no Retry, in %s", async (language, words) => {
    const blocked = aRow({
      state: "drafted", form_url: FORM, fast_apply_at: "2026-11-20T09:00:00Z", draft_error: "drafting_failed", cause: stepFailed,
    });
    await open(board(blocked), language);

    for (const name of ["applications.sent_outside.open", "trace.open", "applications.read_again.open", "applications.fast_apply.cancel", "validation.drop"] as const) {
      expect(inMenu(row().getByRole("button", { name: words[name] }))).toBe(true);
    }
    for (const name of ["applications.offer", "applications.form"] as const) {
      expect(inMenu(row().getByRole("link", { name: words[name] }))).toBe(true);
    }
    const outside = Array.from(li().querySelectorAll("button, a")).filter((element) => !element.closest("details"));
    expect(outside.map((element) => element.textContent)).toEqual([words["applications.resume"]]);
  });

  it("keeps the form's URL to paste, outside the menu, when no form was found", async () => {
    await open(board(aRow({ state: "created", form_url_error: "click_no_form", cause: { code: "no_form", count: null } })));

    expect(inMenu(row().getByLabelText(fr["applications.form_url.label"]))).toBe(false);
    expect(row().getByRole("button", { name: fr["applications.resume"] })).toBeTruthy();
  });

  it.each(LANGUAGES)("asks no Resume, and has no gauge, on a sent application, in %s", async (language, words) => {
    await open(applicationsRoutes({ sent: [aRow({ state: "sent" })] }), language);
    fireEvent.click(screen.getByRole("button", { name: `${words["applications.toggle.sent"]} 1` }));

    expect(screen.queryByRole("button", { name: words["applications.resume"] })).toBeNull();
    expect(segments()).toEqual([]);
  });
});

describe("Resume on a row", () => {
  const filled = aRow({ id: 4, offer_id: 4, state: "filled" });
  const button = (words: typeof fr = fr) => row().getByRole("button", { name: words["applications.resume"] }) as HTMLButtonElement;

  it("opens the panel in the click, asks, then wakes the extension, and stays on the board", async () => {
    const order: string[] = [];
    vi.spyOn(window, "postMessage").mockImplementation((message) => void order.push((message as { type: string }).type));
    await open({ ...board(filled), "POST /api/applications/4/resume": () => (order.push("request"), new Response(null, { status: 202 })) });

    fireEvent.click(button());
    expect(order).toEqual(["applai-panel"]); // before any await

    await waitFor(() => expect(order).toEqual(["applai-panel", "request", "applai-wake"]));
    expect(screen.getByRole("group", { name: fr["applications.toggle.label"] })).toBeTruthy();
    expect(screen.queryByRole("button", { name: fr["correct.back"] })).toBeNull();
  });

  it("asks once on two quick clicks", async () => {
    let answer: (response: Response) => void = () => {};
    const calls = await open({
      ...board(filled),
      "POST /api/applications/4/resume": () => new Promise<Response>((resolve) => (answer = resolve)),
    });

    fireEvent.click(button());
    fireEvent.click(button());

    expect(button().disabled).toBe(true);
    await waitFor(() => expect(posts(calls)).toEqual(["/api/applications/4/resume"]));
    await act(async () => answer(new Response(null, { status: 202 })));
    await waitFor(() => expect(button().disabled).toBe(false));
    expect(posts(calls)).toHaveLength(1);
  });

  const codes = [
    [403, "refused_demo"], [503, "refused_watch_off"], [409, "refused_sent"], [409, "refused_by_company"], [409, "refused_dropped"],
    [409, "refused_validated"], [409, "refused_offer_closed"], [409, "refused_no_cv:fr"], [409, "refused_no_cv:en"],
  ] as const;

  it.each(LANGUAGES.flatMap(([language, words]) => codes.map(([status, code]) => [language, status, code, words] as const)))(
    "says a refusal in words on the row, in %s: %i %s",
    async (language, status, code, words) => {
      const calls = await open(
        { ...board(filled), "POST /api/applications/4/resume": () => Response.json({ detail: code }, { status }) },
        language,
      );
      const posted = vi.spyOn(window, "postMessage");

      fireEvent.click(button(words));

      const key = `message.${code.replace(":", ".")}` as keyof typeof fr;
      expect(await row().findByText(words[key])).toBeTruthy();
      expect(row().queryByText(code)).toBeNull();
      expect(row().getByText(words["applications.where.filled"])).toBeTruthy(); // the row does not move
      expect(posted.mock.calls.map(([message]) => (message as { type: string }).type)).toEqual(["applai-panel"]);
      await waitFor(() => expect(button(words).disabled).toBe(false));
      fireEvent.click(button(words));
      await waitFor(() => expect(posts(calls)).toHaveLength(2));
    },
  );

  it.each([
    ["an error", () => new Response("boom", { status: 500 })],
    ["no answer", () => Promise.reject(new TypeError("offline"))],
    ["an unknown application", () => Response.json({ detail: "no such application" }, { status: 404 })],
  ])("says it did not resume after %s, and a new click goes through", async (_, failure) => {
    let fails = true;
    const calls = await open({
      ...board(filled),
      "POST /api/applications/4/resume": () => (fails ? failure() : new Response(null, { status: 202 })),
    });

    fireEvent.click(button());
    expect(await row().findByText(fr["applications.resume_failed"])).toBeTruthy();

    fails = false;
    await waitFor(() => expect(button().disabled).toBe(false));
    fireEvent.click(button());
    await waitFor(() => expect(posts(calls)).toHaveLength(2));
    expect(row().queryByText(fr["applications.resume_failed"])).toBeNull();
  });

  it.each(LANGUAGES)("says the extension is not connected, offers Reload and asks nothing; it works once back, in %s", async (language, words) => {
    let connected = false;
    const posted = vi.spyOn(window, "postMessage");
    const calls = await open(
      {
        ...board(filled),
        "GET /api/browser/status": () => ({ connected, last_asked_at: null }),
        "POST /api/applications/4/resume": () => new Response(null, { status: 202 }),
      },
      language,
    );

    fireEvent.click(button(words));
    expect(await row().findByText(words["applications.extension_off"])).toBeTruthy();
    expect(posts(calls)).toEqual([]);
    fireEvent.click(row().getByRole("button", { name: words["services.reload"] }));
    expect(posted).toHaveBeenLastCalledWith({ type: "applai-reload" }, window.location.origin);
    expect(row().queryByText(words["applications.extension_off"])).toBeNull();

    connected = true;
    fireEvent.click(button(words));
    await waitFor(() => expect(posts(calls)).toEqual(["/api/applications/4/resume"]));
    expect(row().queryByText(words["applications.extension_off"])).toBeNull();
  });
});
