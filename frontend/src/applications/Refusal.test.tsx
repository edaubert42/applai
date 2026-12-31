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

const fill = (template: string, n: number) => template.replace("{n}", String(n));
const group = (key: "sent" | "refused", n: number) =>
  within(screen.getByRole("region", { name: key === "sent" ? fr["applications.toggle.sent"] : fill(fr["applications.group.refused"], n) }));
const choose = async (name: "sent" | "ended") =>
  fireEvent.click(await screen.findByRole("button", { name: `${fr[`applications.toggle.${name}`]} 1` }));

/** The board with Camille's sent application, which the server moves on each refusal or undo. */
async function openBoard() {
  let row: Row = aRow({ id: 4, offer_id: 4, title: "Agent de transit", state: "sent" });
  const board = () => applicationsRoutes(row.state === "sent" ? { sent: [row] } : { refused: [row] })["GET /api/applications"];
  const calls = fakeApi({
    ...reviewRoutes(),
    ...applicationsRoutes(),
    "GET /api/applications": board,
    "GET /api/applications/4/review": aFormReview({ application_id: 4, state: "sent", title: "Agent de transit" }),
    "POST /api/applications/4/refusal": () => {
      row = { ...row, state: "refused" };
      return new Response(null, { status: 204 });
    },
    "DELETE /api/applications/4/refusal": () => {
      row = { ...row, state: "sent" };
      return new Response(null, { status: 204 });
    },
  });
  localStorage.setItem("applai.toggle", "sent");
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));
  await screen.findAllByRole("region");
  return calls;
}

describe("a refusal", () => {
  it("is one click on a sent row, which moves to « Refus » and offers the undo", async () => {
    const calls = await openBoard();

    fireEvent.click(group("sent", 1).getByRole("button", { name: fr["applications.refuse"] }));

    await choose("ended");
    const undo = screen.getByRole("button", { name: fr["applications.refuse_undo"] });
    expect(group("refused", 1).getByRole("heading", { name: "Agent de transit" })).toBeTruthy();
    expect(screen.getByRole("button", { name: `${fr["applications.toggle.sent"]} 0` })).toBeTruthy();
    expect(calls.filter((c) => c.path === "/api/applications/4/refusal").map((c) => c.method)).toEqual(["POST"]);

    fireEvent.click(undo);

    await choose("sent");
    expect(group("sent", 1).getByRole("button", { name: fr["applications.refuse"] })).toBeTruthy();
    expect(calls.filter((c) => c.path === "/api/applications/4/refusal").map((c) => c.method)).toEqual(["POST", "DELETE"]);
  });

  it("is one click in the panel of a sent application, which then offers the undo", async () => {
    const calls = await openBoard();
    fireEvent.click(screen.getByRole("button", { name: "Agent de transit" }));
    const side = within(await screen.findByRole("complementary"));

    fireEvent.click(side.getByRole("button", { name: fr["applications.refuse"] }));

    expect(await side.findByRole("button", { name: fr["applications.refuse_undo"] })).toBeTruthy();
    await choose("ended");
    expect(group("refused", 1).getByRole("heading", { name: "Agent de transit" })).toBeTruthy();
    expect(calls.some((c) => c.method === "POST" && c.path === "/api/applications/4/refusal")).toBe(true);
  });

  it("read in a mail, shows in the refused one's panel with its date and quote", async () => {
    const quote = "nous ne donnerons pas suite à votre candidature";
    fakeApi({
      ...reviewRoutes(),
      ...applicationsRoutes({
        refused: [aRow({ id: 4, offer_id: 4, title: "Agent de transit", state: "refused", refusal_quote: quote, refusal_received_at: "2026-12-10T08:00:00Z" })],
      }),
    });
    localStorage.setItem("applai.toggle", "ended");
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));
    await screen.findAllByRole("region");

    const day = new Date("2026-12-10T08:00:00Z").toLocaleDateString("fr", { day: "numeric", month: "short" });
    const said = fr["applications.refusal.received"].replace("{day}", day).replace("{quote}", quote);
    fireEvent.click(group("refused", 1).getByRole("button", { name: "Agent de transit" }));
    expect(within(await screen.findByRole("complementary")).getByText(said)).toBeTruthy();
    expect(screen.queryByRole("button", { name: fr["applications.refusal.confirm"] })).toBeNull();
  });

  it("probable, shows on the sent row, and « Confirmer » refuses it", async () => {
    const quote = "nous ne donnerons pas suite à votre candidature";
    let row: Row = aRow({ id: 4, offer_id: 4, title: "Agent de transit", state: "sent", refusal_quote: quote, refusal_received_at: "2026-12-10T08:00:00Z" });
    const calls = fakeApi({
      ...reviewRoutes(),
      ...applicationsRoutes(),
      "GET /api/applications": () => applicationsRoutes(row.state === "sent" ? { sent: [row] } : { refused: [row] })["GET /api/applications"],
      "POST /api/applications/4/refusal": () => {
        row = { ...row, state: "refused" };
        return new Response(null, { status: 204 });
      },
    });
    localStorage.setItem("applai.toggle", "sent");
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));
    await screen.findAllByRole("region");

    expect(group("sent", 1).getByText(fr["applications.refusal.probable"].replace("{quote}", quote))).toBeTruthy();
    fireEvent.click(group("sent", 1).getByRole("button", { name: fr["applications.refusal.confirm"] }));

    await choose("ended");
    expect(group("refused", 1).getByRole("heading", { name: "Agent de transit" })).toBeTruthy();
    expect(calls.filter((c) => c.path === "/api/applications/4/refusal").map((c) => c.method)).toEqual(["POST"]);
  });

  it("says so when the server does not record it, and the row stays sent", async () => {
    const calls = fakeApi({
      ...reviewRoutes(),
      ...applicationsRoutes({ sent: [aRow({ id: 4, offer_id: 4, title: "Agent de transit", state: "sent" })] }),
      "POST /api/applications/4/refusal": new Response("boom", { status: 500 }),
    });
    localStorage.setItem("applai.toggle", "sent");
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));
    await screen.findAllByRole("region");

    fireEvent.click(group("sent", 1).getByRole("button", { name: fr["applications.refuse"] }));

    expect((await screen.findByRole("alert")).textContent).toBe(fr["applications.refuse_failed"]);
    expect(group("sent", 1).getByRole("button", { name: fr["applications.refuse"] })).toBeTruthy();
    expect(calls.filter((c) => c.method === "POST")).toHaveLength(1);
  });
});
