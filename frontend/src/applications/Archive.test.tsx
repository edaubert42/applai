import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { Row } from "../api";
import { aFormReview, aRound, aRow, applicationsRoutes, aTrainingQuestion, fakeApi, reviewRoutes, type Call } from "../fake-api";
import fr from "../locales/fr.json";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const AT = "2026-12-16T09:30:00Z";
const ARCHIVE = "/api/applications/4/archive";
const done = () => new Response(null, { status: 204 });

/** The board with one sent application, which the server moves as it is archived. */
async function openBoard(start: Partial<Row> = {}, routes: Parameters<typeof fakeApi>[0] = {}, toggle = "sent") {
  const now = { row: aRow({ id: 4, offer_id: 4, title: "Agent de transit", state: "sent", sent_at: AT, ...start }) };
  const group = () => (now.row.archived_at ? "archived" : now.row.interview_at ? "interviews" : now.row.state === "refused" ? "refused" : "sent");
  const calls = fakeApi({
    ...reviewRoutes(),
    ...applicationsRoutes(),
    "GET /api/applications": () => applicationsRoutes({ [group()]: [now.row] })["GET /api/applications"],
    "GET /api/applications/4/review": aFormReview({ application_id: 4, state: "sent", title: "Agent de transit" }),
    [`POST ${ARCHIVE}`]: ({ body }: Call) => {
      const { reasons, note } = body as { reasons: Row["reasons"]; note?: string };
      now.row = { ...now.row, archived_at: AT, reasons, note: note ?? null };
      return done();
    },
    [`DELETE ${ARCHIVE}`]: () => {
      now.row = { ...now.row, archived_at: null, reasons: [], note: null };
      return done();
    },
    ...routes,
  });
  localStorage.setItem("applai.toggle", toggle);
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));
  await screen.findAllByRole("region");
  const sent = () => calls.filter((call) => call.path === ARCHIVE).map(({ method, body }) => [method, body]);
  return { now, calls, sent };
}

const button = (name: string) => screen.getByRole("button", { name });
const ended = () => screen.findByRole("button", { name: `${fr["applications.toggle.ended"]} 1` });
const press = (key: string, on: Element = document.body) => fireEvent.keyDown(on, { key });
const note = () => screen.getByRole<HTMLTextAreaElement>("textbox", { name: fr["decline.note"] });
const openPanel = async () => {
  fireEvent.click(button("Agent de transit"));
  return screen.findByRole("complementary");
};

describe("archiving a sent application", () => {
  it("is Archive then Enter, with no reason, to Ended, and one click back", async () => {
    const { sent } = await openBoard();

    fireEvent.click(button(fr["applications.archive"]));
    expect(screen.getByText(fr["archive.hint_sent"])).toBeTruthy();
    press("Enter");

    fireEvent.click(await ended());
    expect(sent()).toEqual([["POST", { reasons: [] }]]);
    expect(screen.queryByRole("button", { name: fr["applications.interview"] })).toBeNull();
    fireEvent.click(button(fr["applications.archive_undo"]));
    await screen.findByRole("button", { name: `${fr["applications.toggle.sent"]} 1` });
    expect(sent()).toHaveLength(2);
  });

  it("shows the reason on the row, and it with the note in the panel, which offers only the undo and Refused", async () => {
    await openBoard({ interview_at: AT, rounds: [aRound()], round_position: 1, round_count: 1 }, {}, "in_process");

    const panel = await openPanel();
    fireEvent.click(within(panel).getByRole("button", { name: fr["applications.archive"] }));
    expect(screen.getByText(fr["archive.hint"])).toBeTruthy();
    press("7");
    press("6");
    fireEvent.change(note(), { target: { value: "Plus rien depuis la visio." } });
    fireEvent.click(button(fr["decline.save"]));

    await ended();
    const reasons = `${fr["reason.no_news"]}, ${fr["reason.other"]}`;
    expect(screen.getByTitle(reasons).textContent).toBe(reasons);
    const side = within(screen.getByRole("complementary"));
    expect(side.getByText("Plus rien depuis la visio.")).toBeTruthy();
    expect(side.getByText(new RegExp(`${fr["reason.no_news"]} · ${fr["reason.other"]}$`))).toBeTruthy();
    expect(side.getByRole("button", { name: fr["applications.archive_undo"] })).toBeTruthy();
    expect(side.getByRole("button", { name: fr["applications.refuse"] })).toBeTruthy();
    for (const name of [fr["applications.exchange"], fr["rounds.add"], fr["rounds.change"]])
      expect(side.queryByRole("button", { name })).toBeNull();
  });

  it("keeps what was typed when it fails, and loads the board again on a 409", async () => {
    let status = 500;
    const { calls } = await openBoard({}, { [`POST ${ARCHIVE}`]: () => new Response(null, { status }) });
    fireEvent.click(button(fr["applications.archive"]));
    fireEvent.change(note(), { target: { value: "À revoir." } });

    fireEvent.click(button(fr["decline.save"]));
    expect((await screen.findByRole("alert")).textContent).toBe(fr["applications.archive_failed"]);
    expect(note().value).toBe("À revoir.");
    expect(button(`${fr["applications.toggle.sent"]} 1`)).toBeTruthy();

    status = 409;
    const loads = () => calls.filter((call) => call.path === "/api/applications").length;
    const before = loads();
    fireEvent.click(button(fr["decline.save"]));
    await waitFor(() => expect(loads()).toBeGreaterThan(before));
    expect(screen.queryByRole("textbox", { name: fr["decline.note"] })).toBeNull();
  });

  it("says the undo failed in its own words, the row kept", async () => {
    await openBoard({ archived_at: AT }, { [`DELETE ${ARCHIVE}`]: new Response(null, { status: 500 }) }, "ended");

    fireEvent.click(button(fr["applications.archive_undo"]));

    expect((await screen.findByRole("alert")).textContent).toBe(fr["applications.archive_undo_failed"]);
    expect(button(`${fr["applications.toggle.ended"]} 1`)).toBeTruthy();
  });

  it("has one panel at a time, saved by no key meant for another control; Escape closes it alone", async () => {
    const { sent } = await openBoard();
    fireEvent.click(button(fr["applications.archive"]));
    const panel = await openPanel();

    fireEvent.click(within(panel).getByRole("button", { name: fr["applications.archive"] }));
    expect(screen.getAllByRole("textbox", { name: fr["decline.note"] })).toHaveLength(1);
    press("Enter", within(panel).getByRole("tab", { name: fr["validation.sent.tab.rounds"] }));
    press("Escape");

    expect(screen.queryByRole("textbox", { name: fr["decline.note"] })).toBeNull();
    expect(screen.getByRole("complementary")).toBeTruthy();
    expect(sent()).toEqual([]);
    // Closed with the side panel, its question does not come back with it.
    fireEvent.click(within(screen.getByRole("complementary")).getByRole("button", { name: fr["applications.archive"] }));
    press("Escape", document.body);
    fireEvent.click(within(screen.getByRole("complementary")).getByRole("button", { name: fr["applications.archive"] }));
    fireEvent.click(button(fr["validation.preview.close"]));
    await openPanel();
    expect(screen.queryByRole("textbox", { name: fr["decline.note"] })).toBeNull();
  });

  it("drops its question once refused meanwhile: Escape closes the side panel, and the undo does not ask again", async () => {
    const refusal = "/api/applications/4/refusal";
    const { now } = await openBoard({}, {
      [`POST ${refusal}`]: () => {
        now.row = { ...now.row, state: "refused" };
        return done();
      },
      [`DELETE ${refusal}`]: () => {
        now.row = { ...now.row, state: "sent" };
        return done();
      },
    });
    const side = within(await openPanel());
    const click = async (name: string) => fireEvent.click(await side.findByRole("button", { name }));

    await click(fr["applications.archive"]);
    await click(fr["applications.refuse"]);
    await click(fr["applications.refuse_undo"]);
    await side.findByRole("button", { name: fr["applications.refuse"] });
    expect(screen.queryByRole("textbox", { name: fr["decline.note"] })).toBeNull();

    await click(fr["applications.archive"]);
    await click(fr["applications.refuse"]);
    await side.findByRole("button", { name: fr["applications.refuse_undo"] });
    press("Escape");
    expect(screen.queryByRole("complementary")).toBeNull();
  });

  it("records the refusal a debrief asked to try again, the application archived meanwhile", async () => {
    let refusals = 0;
    const { calls } = await openBoard(
      { interview_at: AT, rounds: [aRound({ status: "done" })], round_position: 1, round_count: 1 },
      {
        "PUT /api/applications/4/rounds/1/debrief": { version: 1 },
        "POST /api/applications/4/refusal": () => (refusals++ === 0 ? new Response(null, { status: 500 }) : done()),
      },
      "in_process",
    );
    const side = within(await openPanel());
    const click = async (name: string) => fireEvent.click(await side.findByRole("button", { name }));

    await click(fr["debrief.title"]);
    fireEvent.click(within(side.getByRole("group", { name: fr["debrief.next"] })).getByRole("button", { name: fr["debrief.next.refusal"] }));
    await click(fr["correct.save"]);
    await side.findByText(fr["debrief.problem.refusal"]);
    await click(fr["applications.archive"]);
    await click(fr["decline.save"]);
    await side.findByRole("button", { name: fr["applications.archive_undo"] });
    await click(fr["correct.save"]);

    await waitFor(() => expect(side.queryByRole("button", { name: fr["correct.save"] })).toBeNull());
    expect(refusals).toBe(2);
    expect(calls.filter((call) => call.method === "PUT")).toHaveLength(1);
  });

  it("is said by a round form, a debrief and a training left open, never as a refusal", async () => {
    const refused = new Response(JSON.stringify({ detail: "application_archived" }), { status: 409 });
    const training = "/api/applications/4/rounds/1/training";
    const { now } = await openBoard(
      { interview_at: AT, rounds: [aRound()], round_position: 1, round_count: 1 },
      {
        "POST /api/applications/4/rounds": () => {
          now.row = { ...now.row, archived_at: AT };
          return refused.clone();
        },
        [`GET ${training}`]: { questions: [aTrainingQuestion()], next: 11 },
        [`POST ${training}/questions/11/attempts`]: refused.clone(),
      },
      "in_process",
    );
    const side = within(await openPanel());

    fireEvent.click(side.getByRole("button", { name: fr["training.title"] }));
    fireEvent.change(await side.findByRole("textbox", { name: fr["training.your_answer"] }), { target: { value: "Une réponse." } });
    fireEvent.click(side.getByRole("button", { name: fr["training.send"] }));
    expect(await side.findByText(fr["training.problem.archived"])).toBeTruthy();
    fireEvent.click(side.getByRole("button", { name: fr["training.back"] }));

    fireEvent.click(side.getByRole("button", { name: fr["rounds.add"] }));
    fireEvent.click(side.getByRole("button", { name: fr["correct.save"] }));
    expect(await side.findByText(fr["rounds.archived"])).toBeTruthy();
    expect(side.queryByText(fr["rounds.refused"])).toBeNull();
  });

  it("is said by a debrief saved with a next step from a page that did not know", async () => {
    const debrief = "PUT /api/applications/4/rounds/1/debrief";
    await openBoard(
      { interview_at: AT, rounds: [aRound({ status: "done" })], round_position: 1, round_count: 1 },
      { [debrief]: new Response(JSON.stringify({ detail: "debrief_archived" }), { status: 409 }) },
      "in_process",
    );
    const side = within(await openPanel());

    fireEvent.click(side.getByRole("button", { name: fr["debrief.title"] }));
    fireEvent.click(side.getByRole("button", { name: fr["debrief.next.waiting"] }));
    fireEvent.click(side.getByRole("button", { name: fr["correct.save"] }));

    expect((await side.findByRole("alert")).textContent).toContain(fr["debrief.problem.archived"]);
  });

  it("stays counted in the strip, as an interview or as unanswered", async () => {
    const row = (id: number, values: Partial<Row>) => aRow({ id, offer_id: id, state: "sent", sent_at: AT, archived_at: AT, ...values });
    fakeApi({ ...reviewRoutes(), ...applicationsRoutes({ archived: [row(4, { interview_at: AT }), row(5, {})] }) });
    localStorage.setItem("applai.period", "all");
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));

    const strip = within(await screen.findByRole("region", { name: fr["applications.strip.label"] }));

    expect(strip.getByRole("img", { name: /2 envois, 1 entretien, 0 refus, 0 échange, 1 sans réponse$/ })).toBeTruthy();
  });
});
