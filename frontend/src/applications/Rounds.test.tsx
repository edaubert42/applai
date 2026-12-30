import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { Round, RoundValues, Row } from "../api";
import { aFormReview, aRound, aRow, applicationsRoutes, fakeApi, reviewRoutes, type Call } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

const ROUNDS = "/api/applications/4/rounds";
const RECORDED = "2026-12-16T09:30:00Z";
// 10:00 to 11:00 in Paris.
const TO_COME = { starts_at: "2027-01-14T09:00:00Z", ends_at: "2027-01-14T10:00:00Z" };
const PASSED = { starts_at: "2026-12-29T13:00:00Z", ends_at: "2026-12-29T13:30:00Z" };

beforeEach(() => {
  vi.stubEnv("TZ", "Europe/Paris");
  localStorage.setItem("applai.toggle", "in_process");
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

/** The row as the server serves it with these rounds: ranks, current round and process. */
function served(row: Row, rounds: Round[]): Row {
  let rank = 0;
  const ranked = rounds.map((r) => ({ ...r, position: r.status === "cancelled" ? null : ++rank }));
  const kept = ranked.filter((r) => r.position !== null);
  const current = kept.find((r) => r.status === "planned") ?? kept.at(-1);
  const date = current?.ends_at ?? current?.starts_at;
  const process =
    row.state !== "sent" || rounds.length === 0 ? null
      : current?.status !== "planned" ? "waiting"
        : !date ? "to_schedule"
          : date === PASSED.ends_at ? "to_record" : "upcoming";
  return { ...row, process, round_position: current?.position ?? null, round_count: kept.length, rounds: ranked };
}

const interviewed = (id: number, title: string, rounds: Round[], overrides: Partial<Row> = {}) =>
  served(aRow({ id, offer_id: id, title, state: "sent", interview_at: RECORDED, ...overrides }), rounds);

/** The server with one application, « Agent de transit », and its rounds, which each call changes. */
function server(rounds: Round[] = [], state: "sent" | "refused" = "sent") {
  const now = { rounds, state };
  const group = () => (now.state === "refused" ? "refused" : "interviews");
  const done = () => new Response(null, { status: 204 });
  const routes: Parameters<typeof fakeApi>[0] = {
    "GET /api/applications": () =>
      applicationsRoutes({ [group()]: [interviewed(4, "Agent de transit", now.rounds, { state: now.state })] })["GET /api/applications"],
    "GET /api/applications/4/review": aFormReview({ application_id: 4, state: "sent", title: "Agent de transit" }),
    [`GET ${ROUNDS}`]: () => now.rounds,
    [`POST ${ROUNDS}`]: ({ body }: Call) => {
      now.rounds = [...now.rounds, aRound({ ...(body as RoundValues), id: 90 + now.rounds.length, position: null })];
      return done();
    },
    ...Object.fromEntries([1, 2, 3].flatMap((id) => [
      [`PATCH ${ROUNDS}/${id}`, ({ body }: Call) => {
        if (!now.rounds.some((r) => r.id === id)) return new Response("{}", { status: 404 });
        now.rounds = now.rounds.map((r) => (r.id === id ? { ...r, ...(body as Partial<RoundValues>) } : r));
        return done();
      }],
      [`DELETE ${ROUNDS}/${id}`, () => {
        now.rounds = now.rounds.filter((r) => r.id !== id);
        return done();
      }],
    ])),
  };
  return { now, routes };
}

async function openBoard(routes: Parameters<typeof fakeApi>[0]) {
  const calls = fakeApi({ ...reviewRoutes(), ...applicationsRoutes(), ...routes });
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: /^(Candidatures|Applications)$/ }));
  await screen.findAllByRole("region");
  return calls;
}

const card = (title = "Agent de transit") =>
  screen.getByRole("heading", { level: 3, name: title }).closest("li") as HTMLElement;
const click = (within_: HTMLElement, name: string) => fireEvent.click(within(within_).getByRole("button", { name }));
/** The panel of « Agent de transit », on its interviews tab. */
async function openPanel() {
  click(card(), fr["validation.open_sent"]);
  const side = await screen.findByRole("complementary");
  fireEvent.click(await within(side).findByRole("tab", { name: fr["validation.sent.tab.rounds"] }));
  return side;
}
const items = (side: HTMLElement) => within(side).queryAllByRole("listitem");
const sent = (calls: Call[]) => calls.filter((c) => c.path.startsWith(ROUNDS) && c.method !== "GET");
const type = (label: "kind" | "starts_at" | "ends_at" | "person" | "link", value: string) =>
  fireEvent.change(screen.getByLabelText(fr[`rounds.field.${label}`]), { target: { value } });
const typed = (label: "starts_at" | "person") => (screen.getByLabelText(fr[`rounds.field.${label}`]) as HTMLInputElement).value;
const segments = (row: HTMLElement) => Array.from(row.querySelectorAll("[data-segment]")).map((s) => s.getAttribute("data-segment"));

describe("a row with rounds", () => {
  const first = aRound({ status: "done" });

  it.each([
    ["the date and time, in the candidate's time zone", [first, aRound({ id: 2, kind: "technical", ...TO_COME }), aRound({ id: 3 })],
      "Étape 2 sur 3", /^jeudi 14 janv\.\D+10:00\D+11:00 · Entretien technique · 1 étape faite$/, ["done", "current", "to_come"]],
    ["a deadline", [aRound({ kind: "exercise", ends_at: TO_COME.ends_at })],
      "Étape 1 sur 1", /^jusqu’au jeudi 14 janv\.\D+11:00 · Exercice à présenter$/, ["current"]],
    ["to schedule", [first, aRound({ id: 2, kind: "exercise" })],
      "Étape 2 sur 2", /^À planifier · Exercice à présenter · 1 étape faite$/, ["done", "current"]],
    ["to record", [aRound(PASSED), aRound({ id: 2 })],
      "Étape 1 sur 2", /^À noter · cliquez sur « Fait » si l’étape a eu lieu · Premier appel · mardi 29 déc\.\D+14:00\D+14:30$/, ["current", "to_come"]],
    ["waiting for the company", [first, aRound({ id: 2, kind: "team", status: "done" }), aRound({ id: 3, status: "cancelled" })],
      "Étape 2 sur 2", /^En attente · réponse de la société attendue · Entretien avec l’équipe · 2 étapes faites$/, ["done", "done"]],
    ["waiting past the date the company gave", [aRound({ status: "done" })],
      "Étape 1 sur 1", /^En attente · la date donnée pour leur réponse est passée \(12 janvier 2027\) · Premier appel · 1 étape faite$/, ["done"], "2027-01-12"],
    ["a round done after the current one", [aRound(), aRound({ id: 2, status: "done" })],
      "Étape 1 sur 2", /^À planifier · Premier appel · 1 étape faite$/, ["current", "done"]],
    ["every round cancelled", [aRound({ status: "cancelled" })], null, /^En attente · réponse de la société attendue$/, []],
  ] as [string, Round[], string | null, RegExp, string[], string?][])("says where the process stands: %s", async (_, rounds, position, line, bar, late) => {
    await openBoard(applicationsRoutes({ interviews: [interviewed(4, "Agent de transit", rounds, { answer_late: late ?? null })] }));

    const row = within(card());
    expect(row.getByText((_text, node) => node?.tagName === "P" && line.test(node.textContent ?? ""))).toBeTruthy();
    if (position) expect(row.getByText(position)).toBeTruthy();
    expect(row.queryAllByText(/^Étape \d/)).toHaveLength(position ? 1 : 0);
    expect(segments(card())).toEqual(bar);
    // the undo would hide the rounds; « Fait » is there only for the line that names it
    expect(row.queryByRole("button", { name: fr["applications.interview_undo"] })).toBeNull();
    expect(row.queryAllByRole("button", { name: fr["rounds.status.done"] })).toHaveLength(line.source.includes("À noter") ? 1 : 0);
  });

  it("without a round is as before: its pill, its line and the undo", async () => {
    await openBoard(server().routes);

    const row = within(card());
    expect(row.getByText(fr["applications.interview"])).toBeTruthy();
    expect(row.getByText(/^Entretien noté le/)).toBeTruthy();
    expect(row.getByRole("button", { name: fr["applications.interview_undo"] })).toBeTruthy();
    expect(row.queryByText(/^Étape/)).toBeNull();
    expect(segments(card())).toEqual([]);
  });

  it("comes in the order of what it needs: to come, the nearest first, to record, to schedule, waiting, no round", async () => {
    const rows = [
      interviewed(1, "Sans étape", []),
      interviewed(2, "En attente", [first]),
      interviewed(3, "À planifier", [aRound()]),
      interviewed(5, "Plus tard", [aRound(TO_COME)]),
      interviewed(6, "À noter", [aRound(PASSED)]),
      interviewed(7, "Rendu", [aRound({ ends_at: "2027-01-10T10:00:00Z" })]),
      interviewed(8, "Bientôt", [aRound({ starts_at: "2027-01-05T09:00:00Z" })]),
    ];
    await openBoard(applicationsRoutes({ interviews: rows }));

    const titles = screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent);
    expect(titles).toEqual(["Bientôt", "Rendu", "Plus tard", "À noter", "À planifier", "En attente", "Sans étape"]);
  });

  it("marks the round to record done with the button it names, and no other value, even changed since", async () => {
    const { now, routes } = server([aRound(PASSED), aRound({ id: 2 })]);
    const calls = await openBoard(routes);
    now.rounds = [aRound({ ...PASSED, person: "Alix Exemple" }), aRound({ id: 2 })]; // in another tab

    click(card(), fr["rounds.status.done"]);

    expect(await within(card()).findByText("Étape 2 sur 2")).toBeTruthy();
    expect(sent(calls)).toEqual([{ method: "PATCH", path: `${ROUNDS}/1`, body: { status: "done" } }]);
    expect(now.rounds[0]?.person).toBe("Alix Exemple");
  });

  it("says so when « Fait » fails, and stays to record; the next click works", async () => {
    const { routes } = server([aRound(PASSED)]);
    const patch = routes[`PATCH ${ROUNDS}/1`] as (call: Call) => unknown;
    let tries = 0;
    await openBoard({ ...routes, [`PATCH ${ROUNDS}/1`]: (call: Call) => (tries++ === 0 ? new Response("boom", { status: 500 }) : patch(call)) });

    click(card(), fr["rounds.status.done"]);

    expect((await within(card()).findByRole("alert")).textContent).toBe(fr["rounds.failed"]);
    expect(within(card()).getByText(/À noter/)).toBeTruthy();
    click(card(), fr["rounds.status.done"]);
    expect(await within(card()).findByText(/En attente/)).toBeTruthy();
  });

  it("in English says the same", async () => {
    localStorage.setItem("applai.language", "en");
    await openBoard(server([aRound(PASSED), aRound({ id: 2 })]).routes);

    expect(within(card()).getByText("Round 1 of 2")).toBeTruthy();
    expect(card().textContent).toMatch(/To record · click “Done” if the round took place · First call · /);
    expect(within(card()).getByRole("button", { name: en["rounds.status.done"] })).toBeTruthy();
  });
});

describe("the interviews tab of the panel", () => {
  const link = "https://meet.example.org/a";

  it("opens first when there are rounds, and lists each with its kind, date, person, link and status", async () => {
    await openBoard(server([
      aRound({ status: "done", starts_at: "2027-01-06T13:00:00Z" }),
      aRound({ id: 2, kind: "technical", ...TO_COME, person: "Alix Exemple", link }),
      aRound({ id: 3, kind: "exercise" }),
      aRound({ id: 5, kind: "final", status: "cancelled" }),
    ]).routes);
    click(card(), fr["validation.open_sent"]);
    const side = await screen.findByRole("complementary");

    expect((await within(side).findAllByRole("tab"))[0]?.getAttribute("aria-selected")).toBe("true");
    const texts = items(side).map((item) => item.textContent);
    expect(texts).toHaveLength(4);
    expect(texts[0]).toMatch(/Premier appelFaitmercredi 6 janv\.\D+14:00/);
    expect(texts[1]).toMatch(/Entretien techniquePrévujeudi 14 janv\.\D+10:00\D+11:00Alix Exemple/);
    expect(texts[2]).toMatch(/Exercice à présenterÀ planifier/);
    expect(texts[3]).toMatch(/Entretien finalAnnulé/);
    const opened = within(side).getByRole("link", { name: fr["rounds.link"] });
    expect(["href", "target", "rel"].map((name) => opened.getAttribute(name))).toEqual([link, "_blank", "noopener noreferrer"]);
    expect(within(side).queryByRole("button", { name: fr["applications.interview_undo"] })).toBeNull();
  });

  it("adds a round typed in the candidate's time zone, and gives the focus back to the button", async () => {
    const calls = await openBoard(server().routes);
    const side = await openPanel();
    expect(within(side).getByText(fr["rounds.none"])).toBeTruthy();

    click(side, fr["rounds.add"]);
    expect(document.activeElement).toBe(screen.getByLabelText(fr["rounds.field.kind"]));
    type("kind", "team");
    type("starts_at", "2027-01-14T10:00");
    type("person", " Alix Exemple ");
    click(side, fr["correct.save"]);

    await waitFor(() => expect(items(side)).toHaveLength(1));
    expect(sent(calls)).toEqual([{
      method: "POST", path: ROUNDS,
      body: { kind: "team", starts_at: "2027-01-14T09:00:00.000Z", ends_at: null, person: "Alix Exemple", link: null, status: "planned" },
    }]);
    expect(screen.queryByLabelText(fr["rounds.field.kind"])).toBeNull();
    expect(document.activeElement).toBe(within(side).getByRole("button", { name: fr["rounds.add"] }));
    expect(within(card()).getByText("Étape 1 sur 1")).toBeTruthy(); // the row follows
  });

  it("changes the values typed of the round asked for, and keeps those changed elsewhere meanwhile", async () => {
    const twins = [aRound({ ...TO_COME, link }), aRound({ id: 2, ...TO_COME, link })];
    const { now, routes } = server(twins);
    const calls = await openBoard(routes);
    const side = await openPanel();

    click(items(side)[1] as HTMLElement, fr["rounds.change"]);
    expect(typed("starts_at")).toBe("2027-01-14T10:00");
    now.rounds = [twins[0] as Round, { ...(twins[1] as Round), status: "done", ends_at: null }];
    type("person", "Noa Exemple");
    click(side, fr["correct.save"]);

    await waitFor(() => expect(items(side)[1]?.textContent).toContain("Noa Exemple"));
    expect(sent(calls)).toEqual([{ method: "PATCH", path: `${ROUNDS}/2`, body: { person: "Noa Exemple" } }]);
    expect(now.rounds[1]).toMatchObject({ status: "done", ends_at: null, starts_at: TO_COME.starts_at, link });
  });

  it.each(["done", "cancelled"] as const)("marks a round %s in one click, and one more undoes it", async (status) => {
    await openBoard(server([aRound({ id: 2, ...TO_COME })]).routes);
    const side = await openPanel();
    const [item] = items(side) as [HTMLElement];

    click(item, fr[`rounds.status.${status}`]);
    if (status === "done") fireEvent.click(await within(side).findByRole("button", { name: fr["debrief.later"] }));

    const undo = await within(item).findByRole("button", { name: fr["rounds.undo"] });
    expect(within(item).getByText(fr[`rounds.status.${status}`])).toBeTruthy(); // the status, no longer a button
    expect(within(item).queryByRole("button", { name: fr["rounds.status.done"] })).toBeNull();
    fireEvent.click(undo);
    expect(await within(item).findByRole("button", { name: fr[`rounds.status.${status}`] })).toBeTruthy();
    expect(within(item).getByText(fr["rounds.status.planned"])).toBeTruthy();
  });

  it("says a round is to record, and leaves the board to say it is gone when it was deleted elsewhere", async () => {
    const { now, routes } = server([aRound(PASSED)]);
    const calls = await openBoard(routes);
    const side = await openPanel();
    expect(within(side).getByText(fr["rounds.process.to_record"])).toBeTruthy();
    now.rounds = [];

    click(items(side)[0] as HTMLElement, fr["rounds.status.done"]);

    expect(await within(side).findByText(fr["rounds.none"])).toBeTruthy();
    expect(sent(calls)).toEqual([{ method: "PATCH", path: `${ROUNDS}/1`, body: { status: "done" } }]);
  });

  it("deletes a round once confirmed, and says so when that fails", async () => {
    const { routes } = server([aRound({ id: 1 }), aRound({ id: 2, kind: "final" })]);
    const remove = routes[`DELETE ${ROUNDS}/2`] as () => unknown;
    let tries = 0;
    const calls = await openBoard({ ...routes, [`DELETE ${ROUNDS}/2`]: () => (tries++ === 0 ? new Response("boom", { status: 500 }) : remove()) });
    const side = await openPanel();
    const last = items(side)[1] as HTMLElement;

    click(last, fr["rounds.delete"]);
    expect(within(last).getByText(fr["applications.delete_round.question"])).toBeTruthy();
    expect(sent(calls)).toEqual([]);
    click(last, fr["applications.delete_round.confirm"]);
    expect((await within(last).findByRole("alert")).textContent).toBe(fr["applications.delete_round.failed"]);
    click(last, fr["applications.delete_round.confirm"]);

    await waitFor(() => expect(items(side).map((item) => item.textContent)).toEqual([expect.stringContaining("Premier appel")]));
  });

  it.each([
    ["applAI fails", () => new Response("boom", { status: 500 }), "rounds.failed"],
    ["applAI does not answer", () => Promise.reject(new TypeError("Failed to fetch")), "rounds.unreachable"],
    ["a value is wrong", () => new Response("{}", { status: 422 }), "rounds.invalid"],
  ] as const)("keeps what was typed and says it was not saved when %s, then saves it once", async (_, failure, said) => {
    const { now, routes } = server();
    const post = routes[`POST ${ROUNDS}`] as (call: Call) => unknown;
    let tries = 0;
    await openBoard({ ...routes, [`POST ${ROUNDS}`]: (call: Call) => (tries++ === 0 ? failure() : post(call)) });
    const side = await openPanel();
    click(side, fr["rounds.add"]);
    type("person", "Alix Exemple");

    click(side, fr["correct.save"]);

    expect((await within(side).findByRole("alert")).textContent).toBe(fr[said]);
    expect(typed("person")).toBe("Alix Exemple");
    click(side, fr["correct.save"]);
    click(side, fr["correct.save"]); // clicked twice
    await waitFor(() => expect(items(side)).toHaveLength(1));
    expect(now.rounds).toHaveLength(1);
  });

  it("says a change applAI did not answer can be tried again, with no list to check", async () => {
    const { routes } = server([aRound()]);
    await openBoard({ ...routes, [`PATCH ${ROUNDS}/1`]: () => Promise.reject(new TypeError("Failed to fetch")) });
    const side = await openPanel();
    click(side, fr["rounds.change"]);
    type("person", "Alix Exemple");

    click(side, fr["correct.save"]);

    expect((await within(side).findByRole("alert")).textContent).toBe(fr["rounds.failed"]);
    expect(typed("person")).toBe("Alix Exemple");
  });

  it("on a 409 loads the board again: refused, with what was typed kept until the undo lets it be saved", async () => {
    const { now, routes } = server();
    const post = routes[`POST ${ROUNDS}`] as (call: Call) => unknown;
    await openBoard({
      ...routes,
      [`POST ${ROUNDS}`]: (call: Call) => (now.state === "refused" ? new Response("{}", { status: 409 }) : post(call)),
      "DELETE /api/applications/4/refusal": () => {
        now.state = "sent";
        return new Response(null, { status: 204 });
      },
    });
    const side = await openPanel();
    click(side, fr["rounds.add"]);
    type("person", "Alix Exemple");
    now.state = "refused"; // read in a mail meanwhile

    click(side, fr["correct.save"]);

    expect(await within(side).findByText(fr["rounds.refused"])).toBeTruthy();
    expect(typed("person")).toBe("Alix Exemple");
    const save = within(side).getByRole<HTMLButtonElement>("button", { name: fr["correct.save"] });
    expect(save.disabled).toBe(true);
    click(side, fr["applications.refuse_undo"]);
    await waitFor(() => expect(save.disabled).toBe(false));
    fireEvent.click(save);
    await waitFor(() => expect(items(side)[0]?.textContent).toContain("Alix Exemple"));
  });

  it("keeps what was typed and says the round is gone when it was deleted elsewhere", async () => {
    const { now, routes } = server([aRound()]);
    const calls = await openBoard(routes);
    const side = await openPanel();
    click(side, fr["rounds.change"]);
    type("person", "Alix Exemple");
    now.rounds = [];

    click(side, fr["correct.save"]);

    expect(await within(side).findByText(fr["rounds.gone"])).toBeTruthy();
    await waitFor(() => expect(items(side)).toHaveLength(0));
    expect(typed("person")).toBe("Alix Exemple");
    expect(sent(calls)).toEqual([{ method: "PATCH", path: `${ROUNDS}/1`, body: { person: "Alix Exemple" } }]);
  });

  it("keeps what is typed while another tab is read; Escape closes the form, not the panel", async () => {
    await openBoard(server().routes);
    const side = await openPanel();
    click(side, fr["rounds.add"]);
    type("person", "Alix Exemple");
    fireEvent.click(within(side).getByRole("tab", { name: "CV" }));
    fireEvent.click(within(side).getByRole("tab", { name: fr["validation.sent.tab.rounds"] }));
    expect(typed("person")).toBe("Alix Exemple");

    fireEvent.keyDown(screen.getByLabelText(fr["rounds.field.person"]), { key: "Escape" });

    expect(screen.queryByLabelText(fr["rounds.field.person"])).toBeNull();
    expect(screen.getByRole("complementary")).toBe(side);
  });

  const circles = (side: HTMLElement) => items(side).map((item) => {
    const circle = item.querySelector("[data-stage]");
    return `${circle?.getAttribute("data-stage")} ${circle?.textContent}`;
  });

  it("draws a timeline, each round done, current or to come, under where the process stands", async () => {
    await openBoard(server([
      aRound({ status: "done" }), aRound({ id: 2, ...TO_COME }), aRound({ id: 3 }), aRound({ id: 5, status: "cancelled" }),
    ]).routes);
    const side = await openPanel();

    expect(circles(side)).toEqual(["done ✓", "current 2", "to_come 3", "cancelled –"]);
    expect(side.querySelectorAll("[data-line]")).toHaveLength(3); // none under the last
    expect(within(side).getByText("En process · étape 2 sur 3")).toBeTruthy();
  });

  it.each([
    ["waiting for the company", [aRound({ status: "done" })], "sent", "En process · étape 1 sur 1", ["done ✓"]],
    ["every round cancelled", [aRound({ status: "cancelled" })], "sent", null, ["cancelled –"]],
    ["no round", [], "sent", null, []],
    ["refused", [aRound({ status: "done" }), aRound({ id: 2 })], "refused", null, ["done ✓", "to_come 2"]],
  ] as const)("says the process in its header only while there is one: %s", async (_, rounds, state, header, drawn) => {
    if (state === "refused") localStorage.setItem("applai.toggle", "ended");
    await openBoard(server([...rounds], state).routes);
    const side = await openPanel();

    expect(within(side).queryByText(/^En process ·/)?.textContent ?? null).toBe(header);
    expect(circles(side)).toEqual(drawn);
  });

  it("is read only once the application is refused, whose row keeps its rounds with no process", async () => {
    localStorage.setItem("applai.toggle", "ended");
    await openBoard(server([aRound({ status: "done" }), aRound({ id: 2, kind: "team" })], "refused").routes);
    expect(within(card()).getByText("Étape 2 sur 2")).toBeTruthy();
    expect(within(card()).getByText("Entretien avec l’équipe · 1 étape faite")).toBeTruthy();
    expect(within(card()).getByText(fr["applications.state.refused"])).toBeTruthy();

    const side = await openPanel();

    expect(items(side)).toHaveLength(2);
    expect(items(side)[1]?.textContent).toMatch(/Prévu$/); // not to schedule: the process is over
    // Only the debrief of the round held can still be written.
    const left = within(within(side).getByRole("tabpanel")).queryAllByRole("button");
    expect(left.map((one) => one.textContent)).toEqual([fr["debrief.title"]]);
    expect(items(side)[0]?.contains(left[0] as HTMLElement)).toBe(true);
  });
});
