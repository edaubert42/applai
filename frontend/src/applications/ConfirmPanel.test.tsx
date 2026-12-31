import { fireEvent, render, screen, within } from "@testing-library/react";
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

/** Choose a toggle once it holds its one application. */
const choose = async (name: "to_finalize" | "sent" | "ended", words = fr) =>
  fireEvent.click(await screen.findByRole("button", { name: `${words[`applications.toggle.${name}`]} 1` }));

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
    const none = (title: string) => expect(rowOf(title).queryByRole("button", { name: words["applications.sent_outside.open"] })).toBeNull();
    none("Ancienne");
    await choose("sent", words);
    none("Envoyée");
    await choose("ended", words);
    none("Abandonnée");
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

    await choose("sent");
    const sentGroup = within(screen.getByRole("region", { name: fr["applications.toggle.sent"] }));
    expect(sentGroup.getByRole("heading", { name: "Agent de quai" })).toBeTruthy();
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
    await choose("sent");
    expect(screen.getByRole("region", { name: fr["applications.toggle.sent"] })).toBeTruthy();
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

    await choose("ended");
    expect(screen.getByRole("region", { name: fill(fr["applications.group.dropped"], { n: 1 }) })).toBeTruthy();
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
    localStorage.setItem("applai.toggle", "ended");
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
    for (const [toggle, title] of [["to_finalize", aRow().title], ["sent", "Envoyée"]] as const) {
      await choose(toggle, words);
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

    await choose("to_finalize");
    const inProgress = within(screen.getByRole("region", { name: fr["applications.toggle.to_finalize"] }));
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
    expect(screen.getByRole("region", { name: fill(fr["applications.group.dropped"], { n: 1 }) })).toBeTruthy();

    fails = false;
    fireEvent.click(screen.getByRole("button", { name: fr["applications.rescue.confirm"] }));
    await choose("to_finalize");
    expect(screen.getByText(fr["applications.state.drafted"])).toBeTruthy();
    expect(posts(calls)).toEqual(["/api/applications/21/rescue", "/api/applications/21/rescue"]);
  });

  it.each([
    ["fr", fr, false],
    ["fr", fr, true],
    ["en", en, false],
    ["en", en, true],
  ] as const)("names the application a duplicate was dropped for, and why its rescue is refused, in %s", async (language, words, sent) => {
    const kept = { title: "Agent de quai", company: "Brindille Logistique" };
    const duplicate = aRow({ ...dropped, reasons: ["duplicate"], duplicate_of: { id: 4, ...kept } });
    const calls = await openBoard(
      {
        ...applicationsRoutes({ dropped: [duplicate] }),
        "POST /api/applications/21/rescue": () => Response.json({ detail: { duplicate: { application_id: 4, sent, ...kept } } }, { status: 409 }),
      },
      language,
    );
    await choose("ended", words);
    expect(rowOf(dropped.title).getByText(words["reason.duplicate"])).toBeTruthy();
    expect(rowOf(dropped.title).getByText(fill(words["applications.duplicate_of"], kept))).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: words["applications.rescue.open"] }));
    fireEvent.click(screen.getByRole("button", { name: words["applications.rescue.confirm"] }));

    const why = words[sent ? "applications.rescue.duplicate_sent" : "applications.rescue.duplicate_open"];
    expect((await screen.findByRole("alert")).textContent).toBe(fill(why, kept));
    expect(screen.getByRole("region", { name: fill(words["applications.group.dropped"], { n: 1 }) })).toBeTruthy();
    expect(posts(calls)).toEqual(["/api/applications/21/rescue"]);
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

    await choose("to_finalize");
    expect(screen.getByText(fr["applications.state.drafted"])).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
