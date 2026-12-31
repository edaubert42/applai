import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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
const said = fr["applications.interviewed"].replace("{day}", day);
const noted = fr["applications.noted_on"].replace("{day}", day); // the line's words; the panel says said
const groupName = (key: "interviews", n: number) => fr[`applications.group.${key}`].replace("{n}", String(n));
const TOGGLE = { interviews: "in_process", sent: "sent" } as const;
const group = (key: "interviews" | "sent", n: number) =>
  within(screen.getByRole("region", { name: key === "sent" ? fr["applications.toggle.sent"] : groupName(key, n) }));
/** The group's rows, once its toggle holds n applications; the toggle is chosen. */
const found = async (key: "interviews" | "sent", n: number) => {
  fireEvent.click(await screen.findByRole("button", { name: `${fr[`applications.toggle.${TOGGLE[key]}`]} ${n}` }));
  return group(key, n);
};
const chosen = (name: "sent" | "in_process" | "ended") => localStorage.setItem("applai.toggle", name);

const sentRow = () => aRow({ id: 4, offer_id: 4, title: "Agent de transit", state: "sent" });

async function openBoard(routes: Parameters<typeof fakeApi>[0]) {
  const calls = fakeApi({
    ...reviewRoutes(),
    ...applicationsRoutes(),
    "GET /api/applications/4/review": aFormReview({ application_id: 4, state: "sent", title: "Agent de transit" }),
    ...routes,
  });
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));
  await screen.findAllByRole("region");
  return calls;
}

/** The board with Camille's sent application, which the server moves on each record or undo. */
function server() {
  let row: Row = sentRow();
  const set = (interview_at: string | null) => () => {
    row = { ...row, interview_at };
    return new Response(null, { status: 204 });
  };
  return {
    "GET /api/applications": () =>
      applicationsRoutes(row.interview_at ? { interviews: [row] } : { sent: [row] })["GET /api/applications"],
    "POST /api/applications/4/interview": set(AT),
    "DELETE /api/applications/4/interview": set(null),
  };
}

const methods = (calls: { method: string; path: string }[]) =>
  calls.filter((c) => c.path === "/api/applications/4/interview").map((c) => c.method);

describe("an interview", () => {
  it("is one click on a sent row, which moves to « Entretiens », and the undo moves it back", async () => {
    chosen("sent");
    const calls = await openBoard(server());

    fireEvent.click(group("sent", 1).getByRole("button", { name: fr["applications.interview"] }));

    const interviews = await found("interviews", 1);
    expect(interviews.getByText(noted)).toBeTruthy();
    expect(interviews.getByText(fr["applications.interview"])).toBeTruthy(); // in the contract type's place
    expect(interviews.queryByText(fr["applications.state.sent"])).toBeNull();
    expect(interviews.queryByRole("button", { name: fr["applications.interview"] })).toBeNull();
    expect(interviews.getByRole("button", { name: fr["applications.refuse"] })).toBeTruthy();
    expect(screen.getByRole("button", { name: `${fr["applications.toggle.sent"]} 0` })).toBeTruthy();

    fireEvent.click(interviews.getByRole("button", { name: fr["applications.interview_undo"] }));

    const sent = await found("sent", 1);
    expect(sent.getByRole("button", { name: fr["applications.interview"] })).toBeTruthy();
    expect(sent.queryByText(noted)).toBeNull();
    expect(methods(calls)).toEqual(["POST", "DELETE"]);
  });

  it("is one click in the panel of a sent application, which then offers the undo", async () => {
    chosen("sent");
    const calls = await openBoard(server());
    fireEvent.click(screen.getByRole("button", { name: "Agent de transit" }));
    const side = within(await screen.findByRole("complementary"));

    fireEvent.click(side.getByRole("button", { name: fr["applications.interview"] }));

    expect(await side.findByRole("button", { name: fr["applications.interview_undo"] })).toBeTruthy();
    expect(side.getByRole("button", { name: fr["applications.refuse"] })).toBeTruthy();
    expect(methods(calls)).toEqual(["POST"]);
  });

  it("stays noted on a refused row, which offers neither the record nor its undo", async () => {
    chosen("ended");
    await openBoard({
      "GET /api/applications": applicationsRoutes({
        refused: [aRow({ id: 4, offer_id: 4, title: "Agent de transit", state: "refused", interview_at: AT })],
      })["GET /api/applications"],
    });
    const card = within(screen.getByRole("heading", { name: "Agent de transit" }).closest("li") as HTMLElement);

    expect(card.getByRole("button", { name: fr["applications.refuse_undo"] })).toBeTruthy();
    expect(card.queryByRole("button", { name: fr["applications.interview"] })).toBeNull();
    expect(card.queryByRole("button", { name: fr["applications.interview_undo"] })).toBeNull();

    fireEvent.click(card.getByRole("button", { name: "Agent de transit" }));
    const side = within(await screen.findByRole("complementary"));
    expect(side.getByText(said)).toBeTruthy();
    expect(side.queryByRole("button", { name: fr["applications.interview"] })).toBeNull();
    expect(side.queryByRole("button", { name: fr["applications.interview_undo"] })).toBeNull();
  });

  it.each([
    ["POST", "sent", null, "applications.interview"],
    ["DELETE", "interviews", AT, "applications.interview_undo"],
  ] as const)("says so when the server fails a %s, and the row stays where it is", async (method, key, interview_at, name) => {
    chosen(TOGGLE[key]);
    const calls = await openBoard({
      "GET /api/applications": applicationsRoutes({ [key]: [{ ...sentRow(), interview_at }] })["GET /api/applications"],
      [`${method} /api/applications/4/interview`]: new Response("boom", { status: 500 }),
    });

    fireEvent.click(group(key, 1).getByRole("button", { name: fr[name] }));

    expect((await screen.findByRole("alert")).textContent).toBe(fr["applications.interview_failed"]);
    expect(group(key, 1).getByRole("button", { name: fr[name] })).toBeTruthy();
    expect(methods(calls)).toEqual([method]);
  });

  it.each([
    ["POST", null, "applications.interview", "applications.interview_undo"],
    ["DELETE", AT, "applications.interview_undo", "applications.interview"],
  ] as const)("drops the panel's failed %s once the board row makes the change", async (method, interview_at, name, next) => {
    const routes = server();
    const route = `${method} /api/applications/4/interview` as const;
    if (interview_at) routes["POST /api/applications/4/interview"]();
    let tries = 0;
    chosen(interview_at ? "in_process" : "sent");
    await openBoard({ ...routes, [route]: () => (tries++ === 0 ? new Response("boom", { status: 500 }) : routes[route]()) });
    const card = () => within(screen.getByRole("heading", { level: 3, name: "Agent de transit" }).closest("li") as HTMLElement);
    fireEvent.click(card().getByRole("button", { name: "Agent de transit" }));
    const side = within(await screen.findByRole("complementary"));
    fireEvent.click(side.getByRole("button", { name: fr[name] }));
    expect(await side.findByText(fr["applications.interview_failed"])).toBeTruthy();

    fireEvent.click(card().getByRole("button", { name: fr[name] }));

    expect(await side.findByRole("button", { name: fr[next] })).toBeTruthy();
    expect(side.queryByText(fr["applications.interview_failed"])).toBeNull();
  });

  it.each([
    ["POST", null, "applications.interview", "applications.interview_undo"],
    ["DELETE", AT, "applications.interview_undo", "applications.interview"],
  ] as const)("shows no failure when the panel's %s fails after the board row made the change", async (method, interview_at, name, next) => {
    const routes = server();
    const route = `${method} /api/applications/4/interview` as const;
    if (interview_at) routes["POST /api/applications/4/interview"]();
    let fail = () => {};
    const pending = new Promise<Response>((resolve) => (fail = () => resolve(new Response("boom", { status: 500 }))));
    let tries = 0;
    chosen(interview_at ? "in_process" : "sent");
    await openBoard({ ...routes, [route]: () => (tries++ === 0 ? pending : routes[route]()) });
    const card = () => within(screen.getByRole("heading", { level: 3, name: "Agent de transit" }).closest("li") as HTMLElement);
    fireEvent.click(card().getByRole("button", { name: "Agent de transit" }));
    const side = within(await screen.findByRole("complementary"));
    fireEvent.click(side.getByRole("button", { name: fr[name] }));
    fireEvent.click(card().getByRole("button", { name: fr[name] }));
    const button = await side.findByRole<HTMLButtonElement>("button", { name: fr[next] });
    expect(button.disabled).toBe(true); // the panel's call is still on its way

    fail();

    await waitFor(() => expect(button.disabled).toBe(false));
    expect(side.queryByText(fr["applications.interview_failed"])).toBeNull();
  });

  it("loads the board again on a 409, with no failure shown", async () => {
    let loads = 0;
    chosen("sent");
    await openBoard({
      "GET /api/applications": () => // recorded elsewhere after the first load
        applicationsRoutes(loads++ === 0 ? { sent: [sentRow()] } : { interviews: [{ ...sentRow(), interview_at: AT }] })["GET /api/applications"],
      "POST /api/applications/4/interview": new Response("{}", { status: 409 }),
    });

    fireEvent.click(group("sent", 1).getByRole("button", { name: fr["applications.interview"] }));

    expect((await found("interviews", 1)).getByText(noted)).toBeTruthy();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
