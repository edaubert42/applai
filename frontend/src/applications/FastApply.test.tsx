import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { DECISION, aCard, aFormReview, aRow, applicationsRoutes, fakeApi, reviewRoutes } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

const fill = (template: string, values: Record<string, string | number>) =>
  template.replace(/\{(\w+)\}/g, (_, name: string) => String(values[name]));

const STOP_CODES = [
  "judge_warning", "answer_missing", "cv_photo", "cv_warning", "review_problem",
  "required_empty", "stage_error", "handed_over", "fill_again", "taken_over",
  "company_contact", "contact_not_checked",
] as const;

const second = aCard({ id: 2, title: "Développeuse web", company: "Globex Studio", logo: null, score: 74 });
const CANCEL = "DELETE /api/applications/1/fast-apply";

/** À revoir with two offers, the first one opened. */
async function openOffer(decision: unknown = {}) {
  const calls = fakeApi({ ...reviewRoutes({ to_review: [aCard(), second] }), [DECISION(1)]: decision });
  render(<App />);
  fireEvent.click(await screen.findByRole("button", { name: /Ingénieur logiciel/ }));
  return calls;
}

/** The Applications board with this one row waiting. */
async function openBoard(row = aRow({ fast_apply_at: "2026-12-03T09:30:00Z" }), routes: Record<string, unknown> = {}) {
  const calls = fakeApi({ ...reviewRoutes(), ...applicationsRoutes({ waiting: [row] }), ...routes });
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));
  const card = await screen.findByRole("listitem");
  return { calls, card: within(card) };
}

const decisions = (calls: { path: string; body: unknown }[]) =>
  calls.filter((call) => call.path.endsWith("/decision")).map((call) => [call.path, call.body]);
const cancels = (calls: { method: string; path: string }[]) =>
  calls.filter((call) => `${call.method} ${call.path}` === CANCEL);

describe("Candidature express on an offer", () => {
  it("sits next to « Intéressé » with a lightning mark, and sends fast_apply; the offer leaves as an accepted one", async () => {
    expect(fr["card.fastApply"]).toBe("Candidature express");
    const calls = await openOffer();
    const card = within(screen.getByRole("article", { name: /Ingénieur logiciel/ }));
    const button = card.getByRole("button", { name: fr["card.fastApply"] });
    expect(button.querySelector("svg[data-icon='lightning']")).toBeTruthy();
    expect(button.textContent).not.toMatch(/\p{Extended_Pictographic}/u); // an SVG, no emoji
    expect(button.nextElementSibling).toBe(card.getByRole("button", { name: fr["card.interested"] }));

    fireEvent.click(button);

    await waitFor(() => expect(screen.queryByRole("heading", { name: "Ingénieur logiciel" })).toBeNull());
    expect(decisions(calls)).toEqual([["/api/offers/1/decision", { decision: "fast_apply" }]]);
    expect(screen.getByRole("heading", { name: "Développeuse web" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: fill(fr["review.tab.to_review"], { n: 1 }) })).toBeTruthy();
  });

  it("is sent once when clicked twice", async () => {
    const calls = await openOffer();
    const button = screen.getByRole("button", { name: fr["card.fastApply"] });
    fireEvent.click(button);
    fireEvent.click(button);

    await waitFor(() => expect(screen.queryByRole("heading", { name: "Ingénieur logiciel" })).toBeNull());
    expect(decisions(calls)).toHaveLength(1);
  });

  it("keeps the offer and shows the decision error when the API refuses, and a retry is one more decision", async () => {
    let refuse = true;
    const calls = await openOffer(() => (refuse ? new Response("no", { status: 500 }) : {}));
    fireEvent.click(screen.getByRole("button", { name: fr["card.fastApply"] }));

    expect((await screen.findByRole("alert")).textContent).toBe(fr["decision.error"]);
    expect(screen.getByRole("heading", { name: "Ingénieur logiciel" })).toBeTruthy();
    expect(screen.getByRole("button", { name: fr["card.fastApply"] })).toBeTruthy();
    expect(screen.getByRole("button", { name: fr["card.interested"] })).toBeTruthy();

    refuse = false;
    fireEvent.click(screen.getByRole("button", { name: fr["card.fastApply"] }));
    await waitFor(() => expect(screen.queryByRole("heading", { name: "Ingénieur logiciel" })).toBeNull());
    expect(decisions(calls)).toHaveLength(2);
  });

  it("is not offered in the demo, which refuses it as it sends nothing", async () => {
    fakeApi({
      ...reviewRoutes({ to_review: [aCard()] }),
      ...applicationsRoutes(),
      "GET /api/health": { status: "ok", database_revision: "0001", demo: true },
    });
    render(<App />);
    await screen.findByRole("note"); // the demo banner: health has answered
    fireEvent.click(screen.getByRole("button", { name: fr["nav.review"] }));
    fireEvent.click(await screen.findByRole("button", { name: /Ingénieur logiciel/ }));

    expect(screen.getByRole("button", { name: fr["card.interested"] })).toBeTruthy();
    expect(screen.queryByRole("button", { name: fr["card.fastApply"] })).toBeNull();
  });
});

describe("a fast-apply application's card", () => {
  it("shows the mark and « Annuler l’express », which turns fast apply off", async () => {
    const row = aRow({ fast_apply_at: "2026-12-03T09:30:00Z" });
    let off = false;
    const board = () => applicationsRoutes({ waiting: [off ? { ...row, fast_apply_at: null } : row] })["GET /api/applications"];
    const { calls, card } = await openBoard(row, {
      [CANCEL]: () => {
        off = true;
        return new Response(null, { status: 204 });
      },
      "GET /api/applications": board,
    });
    const mark = card.getByText(fr["applications.fast_apply.mark"]).closest("span");
    expect(mark?.querySelector("svg[data-icon='lightning']")).toBeTruthy();

    fireEvent.click(card.getByRole("button", { name: fr["applications.fast_apply.cancel"] }));

    await waitFor(() => expect(screen.queryByText(fr["applications.fast_apply.mark"])).toBeNull());
    expect(cancels(calls)).toHaveLength(1);
    expect(screen.queryByRole("button", { name: fr["applications.fast_apply.cancel"] })).toBeNull();
  });

  it.each([
    ["validated with its send authorized", { state: "validated", send_authorized: true }],
    ["sent", { state: "sent" }],
  ])("hides the cancel once %s", async (_, overrides) => {
    const row = aRow({ fast_apply_at: "2026-12-03T09:30:00Z", ...overrides });
    fakeApi({ ...reviewRoutes(), ...applicationsRoutes(row.state === "sent" ? { sent: [row] } : { waiting: [row] }) });
    if (row.state === "sent") localStorage.setItem("applai.toggle", "sent");
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));
    const card = within(await screen.findByRole("listitem"));

    expect(card.queryByText(fr["applications.fast_apply.mark"]) === null).toBe(row.state === "sent"); // a line has no mark
    expect(card.queryByRole("button", { name: fr["applications.fast_apply.cancel"] })).toBeNull();
  });

  it("keeps the cancel on a validated application filled again, whose send is not authorized", async () => {
    const { card } = await openBoard(aRow({ fast_apply_at: "2026-12-03T09:30:00Z", state: "validated" }));
    expect(card.getByRole("button", { name: fr["applications.fast_apply.cancel"] })).toBeTruthy();
  });

  it("shows no mark nor cancel without fast apply", async () => {
    const { card } = await openBoard(aRow());
    expect(card.queryByText(fr["applications.fast_apply.mark"])).toBeNull();
    expect(card.queryByRole("button", { name: fr["applications.fast_apply.cancel"] })).toBeNull();
  });

  it("keeps the card and shows the decision error when the cancel fails, and a retry is one more cancel", async () => {
    let refuse = true;
    const { calls, card } = await openBoard(undefined, {
      [CANCEL]: () => (refuse ? new Response("no", { status: 500 }) : new Response(null, { status: 204 })),
    });
    fireEvent.click(card.getByRole("button", { name: fr["applications.fast_apply.cancel"] }));

    expect((await card.findByRole("alert")).textContent).toBe(fr["decision.error"]);
    expect(card.getByText(fr["applications.fast_apply.mark"])).toBeTruthy();
    expect(card.getByRole("button", { name: fr["applications.fast_apply.cancel"] })).toBeTruthy();

    refuse = false;
    fireEvent.click(card.getByRole("button", { name: fr["applications.fast_apply.cancel"] }));
    await waitFor(() => expect(card.queryByRole("alert")).toBeNull());
    expect(cancels(calls)).toHaveLength(2);
  });

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("says why fast apply stopped, for every code, in %s", async (language, words) => {
    expect(fr["applications.fast_apply.stopped"]).toBe("Candidature express arrêtée : {reason}");
    if (language === "en") localStorage.setItem("applai.language", "en");
    const rows = STOP_CODES.map((code, index) =>
      aRow({ id: index + 1, offer_id: index + 1, title: `Poste ${index + 1}`, fast_apply_at: "2026-12-03T09:30:00Z", fast_apply_stopped: code }),
    );
    fakeApi({ ...reviewRoutes(), ...applicationsRoutes({ waiting: rows }) });
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: words["nav.applications"] }));
    const cards = await screen.findAllByRole("listitem");

    STOP_CODES.forEach((code, index) => {
      const reason = words[`fast_apply.stopped.${code}`];
      expect(reason).toBeTruthy();
      expect(within(cards[index] as HTMLElement).getByText(fill(words["applications.fast_apply.stopped"], { reason }))).toBeTruthy();
    });
  });
});

describe("a sent fast-apply application", () => {
  it("shows in the sent-application panel as sent by fast apply", async () => {
    const sent = (fast_apply_at: string | null) => aFormReview({
      application_id: 1, state: "sent", fields: [], problems: null, has_screenshot: false, fast_apply_at,
    });
    const row = aRow({ state: "sent", fast_apply_at: "2026-12-03T09:30:00Z" });
    fakeApi({
      ...reviewRoutes(),
      ...applicationsRoutes({ sent: [row, aRow({ id: 2, offer_id: 2, title: "Agent de transit", state: "sent" })] }),
      "GET /api/applications/1/review": sent("2026-12-03T09:30:00Z"),
      "GET /api/applications/2/review": { ...sent(null), application_id: 2, title: "Agent de transit" },
    });
    localStorage.setItem("applai.toggle", "sent");
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));
    const open = async (name: string) => fireEvent.click(await screen.findByRole("button", { name }));

    await open("Chef de quai");
    const panel = within(await screen.findByRole("complementary"));
    expect(panel.getByRole("heading", { name: "Chef de quai" })).toBeTruthy();
    const note = (await panel.findByText(fr["validation.sent_by_fast_apply"])).closest("p");
    expect(note?.querySelector("svg[data-icon='lightning']")).toBeTruthy();

    await open("Agent de transit");
    await screen.findByRole("heading", { name: "Agent de transit", level: 2 });
    expect(screen.queryByText(fr["validation.sent_by_fast_apply"])).toBeNull();
  });

  it("is not said sent by fast apply once the candidate took its form over", async () => {
    const taken = { fast_apply_at: "2026-12-03T09:30:00Z", fast_apply_stopped: "taken_over" };
    fakeApi({
      ...reviewRoutes(),
      ...applicationsRoutes({ sent: [aRow({ state: "sent", ...taken })] }),
      "GET /api/applications/1/review": aFormReview({ application_id: 1, state: "sent", send_read_error: "send_not_read", ...taken }),
    });
    localStorage.setItem("applai.toggle", "sent");
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));
    fireEvent.click(await screen.findByRole("button", { name: "Chef de quai" }));

    const panel = within(await screen.findByRole("complementary"));
    await panel.findByText(fr["message.send_not_read"]); // the review is read
    expect(panel.queryByText(fr["validation.sent_by_fast_apply"])).toBeNull();
  });
});
