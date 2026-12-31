import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { Row } from "../api";
import { aFormReview, aRow, applicationsRoutes, fakeApi, reviewRoutes } from "../fake-api";
import fr from "../locales/fr.json";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const AT = "2026-12-16T09:30:00Z";
const day = new Date(AT).toLocaleDateString("fr", { day: "numeric", month: "short" });
const said = `Échange avec la société depuis le ${day}`;
const since = `Depuis le ${day}`; // the line's words; the panel says said
type Key = "interviews" | "exchanges" | "sent" | "refused";
const groupName = (key: Exclude<Key, "sent">, n: number) => fr[`applications.group.${key}`].replace("{n}", String(n));
const TOGGLE = { sent: "sent", interviews: "in_process", exchanges: "in_process", refused: "ended" } as const;
/** The group's rows, once its toggle holds the one application; the toggle is chosen. */
const found = async (key: Key) => {
  fireEvent.click(await screen.findByRole("button", { name: `${fr[`applications.toggle.${TOGGLE[key]}`]} 1` }));
  return within(await screen.findByRole("region", { name: key === "sent" ? fr["applications.toggle.sent"] : groupName(key, 1) }));
};
const has = (where: ReturnType<typeof within>, name: string) => where.queryByRole("button", { name }) !== null;

const NOTE = "Échange";
const UNDO = "Annuler l’échange";
const ROUTE = "/api/applications/4/exchange";

/** The board with one application sent today, which the server moves on each record or undo. */
function server(row: Row = aRow({ id: 4, offer_id: 4, title: "Agent de transit", state: "sent", sent_at: new Date().toISOString() })) {
  const set = (change: Partial<Row>) => () => {
    row = { ...row, ...change };
    return new Response(null, { status: 204 });
  };
  const key = (): Key => (row.state === "refused" ? "refused" : row.interview_at ? "interviews" : row.exchange_at ? "exchanges" : "sent");
  return {
    "GET /api/applications": () => applicationsRoutes({ [key()]: [row] })["GET /api/applications"],
    [`POST ${ROUTE}`]: set({ exchange_at: AT }),
    [`DELETE ${ROUTE}`]: set({ exchange_at: null }),
    "POST /api/applications/4/interview": set({ interview_at: AT }),
    "DELETE /api/applications/4/interview": set({ interview_at: null }),
    "POST /api/applications/4/refusal": set({ state: "refused" }),
  };
}

async function openBoard(routes: Parameters<typeof fakeApi>[0]) {
  const calls = fakeApi({
    ...reviewRoutes(),
    ...applicationsRoutes(),
    "GET /api/applications/4/review": aFormReview({ application_id: 4, state: "sent", title: "Agent de transit" }),
    ...routes,
  });
  localStorage.setItem("applai.toggle", "sent");
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));
  await screen.findAllByRole("region");
  return () => calls.filter((c) => c.path === ROUTE).map((c) => c.method);
}

/** The sends, then the responses, as the strip words them. */
function strip() {
  const figures = within(screen.getByRole("region", { name: fr["applications.strip.label"] }));
  return (["sent", "return_rate"] as const).map((key) => [
    ...figures.getByText(fr[`applications.strip.${key}`]).parentElement!.children,
  ][key === "sent" ? 1 : 2]!.textContent);
}

describe("an exchange with the company", () => {
  it("is one click on a sent row, which moves to « Échanges » and counts as a response, and the undo moves it back", async () => {
    const methods = await openBoard(server());
    expect(strip()).toEqual(["1", "0 réponse"]);

    fireEvent.click((await found("sent")).getByRole("button", { name: NOTE }));

    const exchanges = await found("exchanges");
    expect(exchanges.getByText(since)).toBeTruthy();
    expect(exchanges.getByText(NOTE)).toBeTruthy(); // in the contract type's place
    expect(exchanges.queryByText(fr["applications.state.sent"])).toBeNull();
    expect([has(exchanges, NOTE), has(exchanges, fr["applications.interview"]), has(exchanges, fr["applications.refuse"])]).toEqual([false, true, true]);
    expect(screen.getByRole("button", { name: `${fr["applications.toggle.sent"]} 0` })).toBeTruthy();
    expect(strip()).toEqual(["1", "1 réponse"]);

    fireEvent.click(exchanges.getByRole("button", { name: UNDO }));

    const sent = await found("sent");
    expect(has(sent, NOTE)).toBe(true);
    expect(sent.queryByText(since)).toBeNull();
    expect(strip()).toEqual(["1", "0 réponse"]);
    expect(methods()).toEqual(["POST", "DELETE"]);
  });

  it("sits after « Entretiens » in « En process »", async () => {
    const row = (id: number) => aRow({ id, offer_id: id, state: "sent", exchange_at: AT });
    await openBoard({ "GET /api/applications": applicationsRoutes({ exchanges: [row(4)], interviews: [row(5)] })["GET /api/applications"] });
    fireEvent.click(screen.getByRole("button", { name: `${fr["applications.toggle.in_process"]} 2` }));

    const groups = screen.getAllByRole("region").map((region) => region.getAttribute("aria-labelledby"));
    expect(groups.filter(Boolean)).toEqual(["group-interviews", "group-exchanges"]);
  });

  it("is one click in the panel of a sent application, which then offers the undo", async () => {
    const methods = await openBoard(server());
    fireEvent.click(screen.getByRole("button", { name: "Agent de transit" }));
    const side = within(await screen.findByRole("complementary"));

    fireEvent.click(side.getByRole("button", { name: NOTE }));

    expect(await side.findByRole("button", { name: UNDO })).toBeTruthy();
    expect(has(side, fr["applications.interview"])).toBe(true);
    expect(methods()).toEqual(["POST"]);
  });

  it.each([
    ["interview", "interviews"],
    ["refuse", "refused"],
  ] as const)("keeps its line after « %s », without its button in the row and the panel", async (next, key) => {
    await openBoard(server(aRow({ id: 4, offer_id: 4, title: "Agent de transit", state: "sent", exchange_at: AT })));
    fireEvent.click((await found("exchanges")).getByRole("button", { name: "Agent de transit" }));
    const side = within(await screen.findByRole("complementary"));

    fireEvent.click((await found("exchanges")).getByRole("button", { name: fr[`applications.${next}`] }));

    await side.findByRole("button", { name: fr[`applications.${next}_undo`] });
    expect([has(side, NOTE), has(side, UNDO)]).toEqual([false, false]); // before another toggle closes it
    const row = await found(key);
    expect(side.getByText(said)).toBeTruthy();
    expect([has(row, NOTE), has(row, UNDO)]).toEqual([false, false]);
    if (next !== "interview") return;
    fireEvent.click(row.getByRole("button", { name: fr["applications.interview_undo"] }));
    expect(has(await found("exchanges"), UNDO)).toBe(true);
  });

  it.each([
    ["POST", "sent", null, NOTE, "Échange non enregistré : réessayez."],
    ["DELETE", "exchanges", AT, UNDO, "Échange non annulé : réessayez."],
  ] as const)("says so when the server fails a %s, and the row stays where it is", async (method, key, exchange_at, name, failure) => {
    const methods = await openBoard({
      ...server(aRow({ id: 4, offer_id: 4, state: "sent", exchange_at })),
      [`${method} ${ROUTE}`]: new Response("boom", { status: 500 }),
    });

    fireEvent.click((await found(key)).getByRole("button", { name }));

    expect((await screen.findByRole("alert")).textContent).toBe(failure);
    expect(has(await found(key), name)).toBe(true);
    expect(methods()).toEqual([method]);
  });
});
