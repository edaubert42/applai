import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { Debrief, DebriefValues, Round, RoundValues } from "../api";
import { aFormReview, aRound, aRow, applicationsRoutes, fakeApi, reviewRoutes, type Call } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

const APP = "/api/applications/4";
const PASSED = { starts_at: "2026-12-29T13:00:00Z", ends_at: "2026-12-29T13:30:00Z" };
const NIGHT = "Que faites-vous quand un pipeline casse la nuit ?";
const answer = (status: number, detail?: string) => new Response(JSON.stringify({ detail }), { status });
const lost = () => Promise.reject(new TypeError("Failed to fetch"));
const aDebrief = (overrides: Partial<Debrief> = {}): Debrief =>
  ({ version: 1, questions: [], went_well: "", was_hard: "", next: null, next_round: null, ...overrides });

beforeEach(() => {
  vi.stubEnv("TZ", "Europe/Paris");
  localStorage.setItem("applai.toggle", "in_process");
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

/** The server with « Agent de transit » and its rounds, whose debriefs it stores as applAI does. fails: what the
 * next calls of a route answer instead, one each. */
function server(rounds: Round[], state: "sent" | "refused" = "sent") {
  const now = { rounds, state, fails: { debrief: [], refusal: [], patch: [] } as Record<"debrief" | "refusal" | "patch", (() => unknown)[]> };
  const done = () => new Response(null, { status: 204 });
  const board = () => {
    let rank = 0;
    const ranked = now.rounds.map((one) => ({ ...one, position: one.status === "cancelled" ? null : ++rank }));
    const current = ranked.find((one) => one.status === "planned") ?? ranked.at(-1);
    const row = aRow({
      id: 4, title: "Agent de transit", state: now.state, interview_at: "2026-12-16T09:30:00Z", rounds: ranked, round_count: rank,
      round_position: current?.position ?? null,
      process: now.state === "refused" ? null : current?.status !== "planned" ? "waiting" : current.starts_at === PASSED.starts_at ? "to_record" : "to_schedule",
    });
    return applicationsRoutes({ [now.state === "refused" ? "refused" : "interviews"]: [row] })["GET /api/applications"];
  };
  const routes: Parameters<typeof fakeApi>[0] = {
    "GET /api/applications": board,
    [`GET ${APP}/review`]: aFormReview({ application_id: 4, title: "Agent de transit" }),
    [`POST ${APP}/refusal`]: () => {
      const fail = now.fails.refusal.shift();
      if (fail) return fail();
      if (now.state === "refused") return answer(409);
      now.state = "refused";
      return done();
    },
    ...Object.fromEntries([1, 2, 3].flatMap((id) => [
      [`PATCH ${APP}/rounds/${id}`, ({ body }: Call) => {
        const fail = now.fails.patch.shift();
        if (fail) return fail();
        now.rounds = now.rounds.map((one) => (one.id === id ? { ...one, ...(body as Partial<RoundValues>) } : one));
        return done();
      }],
      [`PUT ${APP}/rounds/${id}/debrief`, ({ body }: Call) => {
        const fail = now.fails.debrief.shift();
        if (fail) return fail();
        const { version, ...values } = body as DebriefValues;
        const stored = now.rounds.find((one) => one.id === id)?.debrief;
        if ((stored?.version ?? 0) !== version) {
          const same = stored && JSON.stringify(values) === JSON.stringify({ ...stored, version: undefined, next_round: undefined });
          return same ? { version: stored.version } : answer(409, "debrief_changed");
        }
        now.rounds = now.rounds.map((one) => (one.id === id ? { ...one, debrief: { ...values, version: version + 1, next_round: null } } : one));
        return { version: version + 1 };
      }],
    ])),
  };
  return { now, routes };
}

async function openBoard(routes: Parameters<typeof fakeApi>[0]) {
  const calls = fakeApi({ ...reviewRoutes(), ...applicationsRoutes(), ...routes });
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: /^(Candidatures|Applications)$/ }));
  await screen.findByRole("heading", { level: 3, name: "Agent de transit" });
  return calls;
}
const card = () => screen.getAllByRole("heading", { level: 3, name: "Agent de transit" })[0]?.closest("li") as HTMLElement;
const panel = () => within(screen.getByRole("complementary"));
const click = (name: string | RegExp) => fireEvent.click(panel().getByRole("button", { name }));
/** A choice of « La suite »: the panel's header has a « Refus » of its own. */
const step = (name: string) => panel().queryAllByRole("button", { name }).find((one) => one.hasAttribute("aria-pressed"));
const box = (name: string) => panel().getByRole<HTMLInputElement>("textbox", { name });
const type = (name: string, value: string) => fireEvent.change(box(name), { target: { value } });
const set = (label: "round.kind" | "round.date" | "pick" | "answer_on", value: string) =>
  fireEvent.change(panel().getByLabelText(fr[`debrief.${label}`]), { target: { value } });
const read = (label: "round.kind" | "round.date" | "pick") => (panel().getByLabelText(fr[`debrief.${label}`]) as HTMLInputElement).value;
const writes = (calls: Call[]) => calls.filter((call) => call.method !== "GET").map(({ method, path, body }) => ({ call: `${method} ${path.replace(APP, "")}`, body }));
const save = () => panel().getByRole<HTMLButtonElement>("button", { name: fr["correct.save"] });
const alerted = async () => (await panel().findByRole("alert")).textContent;

/** The panel, with the debrief of the first round held open from the list. */
async function openDebrief(rounds: Round[], state: "sent" | "refused" = "sent") {
  if (state === "refused") localStorage.setItem("applai.toggle", "ended");
  const { now, routes } = server(rounds, state);
  const calls = await openBoard(routes);
  fireEvent.click(within(card()).getByRole("button", { name: fr["validation.open_sent"] }));
  fireEvent.click((await panel().findAllByRole("button", { name: fr["debrief.title"] }))[0] as HTMLElement);
  return { now, calls };
}
const held = (overrides: Partial<Round> = {}) => aRound({ status: "done", ...PASSED, ...overrides });

describe("the way in", () => {
  it.each([["fr", fr], ["en", en]] as const)("marking the round to record done opens its debrief, and « Later » leaves it done, in %s", async (language, words) => {
    localStorage.setItem("applai.language", language);
    const { now, routes } = server([aRound(PASSED)]);
    const calls = await openBoard(routes);

    fireEvent.click(within(card()).getByRole("button", { name: words["rounds.status.done"] }));

    expect(await screen.findByRole("heading", { name: words["debrief.title"] })).toBeTruthy();
    for (const label of ["questions", "went_well", "was_hard", "next"] as const) expect(panel().getByRole("region", { name: words[`debrief.${label}`] })).toBeTruthy();
    for (const label of ["round", "waiting", "refusal"] as const) expect(step(words[`debrief.next.${label}`])).toBeTruthy();
    click(words["debrief.later"]);

    expect(panel().queryByRole("heading", { name: words["debrief.title"] })).toBeNull();
    expect(now.rounds[0]).toMatchObject({ status: "done", debrief: null });
    expect(writes(calls)).toEqual([{ call: "PATCH /rounds/1", body: { status: "done" } }]);
    // Not made yet, it can be later: the button that opens it has the focus.
    expect(document.activeElement).toBe(await panel().findByRole("button", { name: words["debrief.title"] }));
  });

  it.each([
    ["applAI fails", () => answer(500)], ["the application is refused meanwhile", () => answer(409)], ["the round is deleted meanwhile", () => answer(404)],
  ])("a round that could not be marked done opens none: %s", async (_, failure) => {
    const { now, routes } = server([aRound(PASSED)]);
    now.fails.patch.push(failure);
    const calls = await openBoard(routes);
    const loads = () => calls.filter((call) => call.path === "/api/applications").length;
    const before = loads();

    fireEvent.click(within(card()).getByRole("button", { name: fr["rounds.status.done"] }));

    await waitFor(() => expect(loads() > before || within(card()).queryByRole("alert")).toBeTruthy());
    expect(screen.queryByRole("complementary")).toBeNull();
  });

  it("from the row, keeps what is typed in the panel already open on the application", async () => {
    await openDebrief([held(), aRound({ id: 2, ...PASSED })]);
    type(fr["debrief.was_hard"], "La panne.");

    fireEvent.click(within(card()).getByRole("button", { name: fr["rounds.status.done"] }));

    await waitFor(() => expect(box(fr["debrief.was_hard"]).value).toBe("")); // the other round's
    click(fr["debrief.later"]);
    fireEvent.click((await panel().findAllByRole("button", { name: fr["debrief.title"] }))[0] as HTMLElement);
    expect(box(fr["debrief.was_hard"]).value).toBe("La panne.");
  });
});

describe("a debrief", () => {
  it("saves what was typed, each question marked to work on or not, and shows it to change it", async () => {
    const { calls } = await openDebrief([held()]);
    expect(document.activeElement).toBe(box("Question 1"));

    type("Question 1", "Votre prévision est fiable ?");
    fireEvent.keyDown(box("Question 1"), { key: "Enter" });
    expect(document.activeElement).toBe(box("Question 2"));
    type("Question 2", "Votre prévision est fiable ?"); // asked twice: two lines, one hard
    click("À travailler · Question 2");
    type("Question 2", ` ${NIGHT} `); // reworded, still hard
    type(fr["debrief.was_hard"], "Réponse trop longue.");
    expect(panel().getByRole("region", { name: fr["debrief.changes"] }).textContent).toContain(fr["debrief.changes.hard.one"].replace("{questions}", fr["training.quoted"].replace("{text}", NIGHT)));
    fireEvent.click(save());

    const button = await panel().findByRole("button", { name: fr["debrief.title"] });
    const questions = [{ text: "Votre prévision est fiable ?", hard: false }, { text: NIGHT, hard: true }];
    expect(writes(calls)).toEqual([
      { call: "PUT /rounds/1/debrief", body: { version: 0, questions, went_well: "", was_hard: "Réponse trop longue.", next: null } },
    ]);
    fireEvent.click(button);
    await waitFor(() => expect(box("Question 2").value).toBe(NIGHT));
    expect(panel().getByRole("button", { name: "À travailler · Question 2" }).getAttribute("aria-pressed")).toBe("true");
    expect(panel().getByRole("region", { name: fr["debrief.changes"] }).textContent).not.toContain("rejoint"); // it did
    type("Question 1", "");
    fireEvent.click(save());
    await waitFor(() => expect(writes(calls)).toHaveLength(2));
    expect(writes(calls)[1]?.body).toMatchObject({ version: 1, questions: [questions[1]] });
  });

  it("says which round of how many it is about", async () => {
    await openDebrief([held(), aRound({ id: 2 })]);

    expect(panel().getByText(fr["rounds.position"].replace("{n}", "1").replace("{count}", "2"))).toBeTruthy();
  });

  it("Escape closes it when nothing is typed, and never the panel", async () => {
    await openDebrief([held()]);
    type(fr["debrief.went_well"], "L’exemple.");
    fireEvent.keyDown(box(fr["debrief.went_well"]), { key: "Escape" });
    expect(box(fr["debrief.went_well"]).value).toBe("L’exemple.");

    fireEvent.click(save());
    fireEvent.click(await panel().findByRole("button", { name: fr["debrief.title"] }));
    fireEvent.keyDown(box("Question 1"), { key: "Escape" });

    expect(panel().getByRole("button", { name: fr["debrief.title"] })).toBeTruthy();
  });

  it.each([
    ["applAI fails", () => answer(500), "failed"],
    ["applAI does not answer", lost, "unreachable"],
    ["a date is wrong", () => answer(422), "invalid"],
    ["the planned rounds changed", () => answer(409, "debrief_pick"), "pick"],
    ["the application was refused", () => answer(409, "debrief_refused"), "refused"],
  ] as const)("keeps what was typed and says so when %s, then saves it", async (_, failure, said) => {
    const { now } = await openDebrief([held()]);
    now.fails.debrief.push(failure);
    type(fr["debrief.went_well"], "L’exemple.");

    fireEvent.click(save());

    expect(await alerted()).toBe(fr[`debrief.problem.${said}`]);
    expect(box(fr["debrief.went_well"]).value).toBe("L’exemple.");
    fireEvent.click(save());
    await panel().findByRole("button", { name: fr["debrief.title"] });
    expect(now.rounds[0]?.debrief).toMatchObject({ version: 1, went_well: "L’exemple." });
  });

  it("whose answer was lost once saved is no conflict with itself", async () => {
    const { now, calls } = await openDebrief([held()]);
    type(fr["debrief.went_well"], "L’exemple.");
    fireEvent.click(step(fr["debrief.next.round"]) as HTMLElement);
    set("round.kind", "team");
    const debrief = aDebrief({ went_well: "L’exemple.", next: { step: "round", pick: null, kind: "team" }, next_round: 2 });
    now.fails.debrief.push(() => {
      now.rounds = [held({ debrief }), aRound({ id: 2, kind: "team" })];
      return lost();
    });

    fireEvent.click(save());
    expect(await alerted()).toBe(fr["debrief.problem.unreachable"]);
    await waitFor(() => expect(read("pick")).toBe("2")); // the round it added
    expect(panel().queryByRole("region", { name: fr["debrief.other"] })).toBeNull();
    fireEvent.click(save());

    await panel().findByRole("button", { name: fr["debrief.title"] });
    expect(writes(calls).at(-1)?.body).toMatchObject({ version: 1, next: { step: "round", pick: 2 } });
  });

  it.each(["keep_mine", "take"] as const)("saved in another tab meanwhile, shows it and lets the candidate choose: %s", async (choice) => {
    const { now } = await openDebrief([held()]);
    type(fr["debrief.was_hard"], "Le mien.");
    now.rounds = [held({ debrief: aDebrief({ was_hard: "L’autre.", questions: [{ text: NIGHT, hard: true }] }) })];

    fireEvent.click(save());

    expect(await alerted()).toBe(fr["debrief.problem.changed"]);
    const other = await panel().findByRole("region", { name: fr["debrief.other"] });
    expect(other.textContent).toContain("L’autre.");
    expect(other.textContent).toContain(NIGHT);
    expect(save().disabled).toBe(true);
    expect(now.rounds[0]?.debrief?.was_hard).toBe("L’autre.");
    click(fr[`debrief.other.${choice}`]);
    expect(box(fr["debrief.was_hard"]).value).toBe(choice === "take" ? "L’autre." : "Le mien.");
    fireEvent.click(save());
    await panel().findByRole("button", { name: fr["debrief.title"] });
    expect(now.rounds[0]?.debrief).toMatchObject({ version: 2, was_hard: choice === "take" ? "L’autre." : "Le mien." });
  });

  it("of a round deleted meanwhile keeps what was typed and says it can no longer be saved", async () => {
    const { now } = await openDebrief([held()]);
    type(fr["debrief.was_hard"], "La panne.");
    now.rounds = [];
    now.fails.debrief.push(() => answer(404));

    fireEvent.click(save());

    expect(await panel().findByText(fr["debrief.problem.gone"])).toBeTruthy();
    expect(box(fr["debrief.was_hard"]).value).toBe("La panne.");
    expect(save().disabled).toBe(true);
  });
});

describe("the next step", () => {
  const next = (calls: Call[]) => (writes(calls).at(-1)?.body as DebriefValues).next;
  const chosen = async (calls: Call[]) => {
    fireEvent.click(save());
    await waitFor(() => expect(writes(calls)).toHaveLength(1));
    return next(calls);
  };

  it("adds a round when none is planned", async () => {
    const { calls } = await openDebrief([held(), aRound({ id: 2, status: "cancelled" })]);
    fireEvent.click(step(fr["debrief.next.round"]) as HTMLElement);
    expect(panel().queryByLabelText(fr["debrief.pick"])).toBeNull();
    set("round.kind", "exercise");
    set("round.date", "2027-01-21T14:00");

    expect(await chosen(calls)).toEqual({ step: "round", pick: null, kind: "exercise", starts_at: "2027-01-21T13:00:00.000Z" });
  });

  it("fills the only one planned after it, with only what was changed", async () => {
    const { calls } = await openDebrief([held(), aRound({ id: 2, kind: "team", starts_at: "2027-01-21T13:00:00Z" })]);
    fireEvent.click(step(fr["debrief.next.round"]) as HTMLElement);
    expect([read("pick"), read("round.kind"), read("round.date")]).toEqual(["2", "team", "2027-01-21T14:00"]);
    set("round.kind", "final");

    expect(await chosen(calls)).toEqual({ step: "round", pick: 2, kind: "final" });
  });

  it.each([
    ["several are planned", [held(), aRound({ id: 2 }), aRound({ id: 3 })]],
    ["the one planned comes before", [aRound({ id: 3 }), held()]],
  ])("is picked by the candidate when %s", async (_, rounds) => {
    const { calls } = await openDebrief(rounds);
    fireEvent.click(step(fr["debrief.next.round"]) as HTMLElement);
    expect(read("pick")).toBe("");
    expect(save().disabled).toBe(true);
    const options = Array.from((panel().getByLabelText(fr["debrief.pick"]) as HTMLSelectElement).options).map((option) => option.textContent);
    expect(new Set(options).size).toBe(options.length); // two alike are told apart by their rank

    set("pick", "3");
    expect(await chosen(calls)).toEqual({ step: "round", pick: 3 });
  });

  it("may be a new round beside one planned", async () => {
    const { calls } = await openDebrief([held(), aRound({ id: 2, kind: "final" })]);
    fireEvent.click(step(fr["debrief.next.round"]) as HTMLElement);
    set("pick", "new");

    expect(await chosen(calls)).toEqual({ step: "round", pick: "new", kind: "other" });
  });

  const gave = held({ debrief: aDebrief({ next: { step: "round", pick: null, kind: "team" }, next_round: 2 }) });

  it("noted before fills the round it gave", async () => {
    const { calls } = await openDebrief([gave, aRound({ id: 2, kind: "team" }), aRound({ id: 3 })]);
    expect(read("pick")).toBe("2");
    expect(within(panel().getByLabelText(fr["debrief.pick"])).queryByRole("option", { name: fr["debrief.pick.new"] })).toBeNull();

    expect(await chosen(calls)).toEqual({ step: "round", pick: 2 });
  });

  it.each([["held", [gave, held({ id: 2 })]], ["deleted", [gave]]])("noted before is no longer to come once its round is %s", async (_, rounds) => {
    const { calls } = await openDebrief(rounds);
    expect(step(fr["debrief.next.round"])?.getAttribute("aria-pressed")).toBe("false");

    expect(await chosen(calls)).toBeNull();
  });

  it("may be to wait, until the day the company gave", async () => {
    const { calls } = await openDebrief([held()]);
    fireEvent.click(step(fr["debrief.next.waiting"]) as HTMLElement);
    set("answer_on", "2027-01-12");

    expect(await chosen(calls)).toEqual({ step: "waiting", answer_on: "2027-01-12" });
  });
});

describe("a refusal", () => {
  const refuse = async (rounds = [held()]) => {
    const opened = await openDebrief(rounds);
    type(fr["debrief.was_hard"], "La panne.");
    fireEvent.click(step(fr["debrief.next.refusal"]) as HTMLElement);
    return opened;
  };
  const PUT = "PUT /rounds/1/debrief";
  const POST = "POST /refusal";
  const made = (calls: Call[]) => writes(calls).map(({ call }) => call);

  it("is recorded when the candidate saves, not before, and keeps the debrief and the rounds", async () => {
    const { now, calls } = await refuse();
    expect(made(calls)).toEqual([]);

    fireEvent.click(save());

    expect(await panel().findByRole("button", { name: fr["applications.refuse_undo"] })).toBeTruthy();
    expect(made(calls)).toEqual([PUT, POST]);
    expect(now.rounds[0]?.debrief).toMatchObject({ was_hard: "La panne.", next: null });
  });

  it.each([
    ["fails", () => answer(500), "refusal"], ["gets no answer", lost, "refusal_unreachable"],
  ] as const)("that %s once the debrief is saved says so, does not read as refused, and is tried again alone", async (_, failure, said) => {
    const { now, calls } = await refuse();
    now.fails.refusal.push(failure);

    fireEvent.click(save());

    expect(await alerted()).toBe(fr[`debrief.problem.${said}`]);
    expect(panel().queryByRole("button", { name: fr["applications.refuse_undo"] })).toBeNull();
    fireEvent.click(save());
    expect(await panel().findByRole("button", { name: fr["applications.refuse_undo"] })).toBeTruthy();
    expect(made(calls)).toEqual([PUT, POST, POST]);
    expect(now.rounds[0]?.debrief?.version).toBe(1);
  });

  it("that failed, then a debrief saved in another tab, still saves the candidate's own when kept", async () => {
    const { now, calls } = await refuse();
    now.fails.refusal.push(() => {
      now.rounds = [held({ debrief: aDebrief({ version: 2, was_hard: "L’autre." }) })];
      return answer(500);
    });
    fireEvent.click(save());
    await panel().findByRole("region", { name: fr["debrief.other"] });

    click(fr["debrief.other.keep_mine"]);
    fireEvent.click(save());

    expect(await panel().findByRole("button", { name: fr["applications.refuse_undo"] })).toBeTruthy();
    expect(made(calls)).toEqual([PUT, POST, PUT, POST]);
    expect(now.rounds[0]?.debrief).toMatchObject({ version: 3, was_hard: "La panne." });
  });

  it("recorded though its answer was lost no longer says all is saved once edited", async () => {
    const { now } = await refuse();
    now.fails.refusal.push(() => {
      now.state = "refused";
      return lost();
    });
    fireEvent.click(save());
    await panel().findByText(fr["debrief.all_saved"]);

    type(fr["debrief.went_well"], "L’exemple.");

    expect(panel().queryByText(fr["debrief.all_saved"])).toBeNull();
    expect(panel().queryByRole("alert")).toBeNull();
    fireEvent.click(save());
    await waitFor(() => expect(now.rounds[0]?.debrief).toMatchObject({ version: 2, went_well: "L’exemple." }));
  });

  it("recorded though its answer was lost does not say all is saved over another tab's debrief", async () => {
    const { now } = await refuse();
    now.fails.refusal.push(() => {
      now.state = "refused";
      now.rounds = [held({ debrief: aDebrief({ version: 2, was_hard: "L’autre." }) })];
      return lost();
    });

    fireEvent.click(save());

    await panel().findByRole("region", { name: fr["debrief.other"] });
    expect(panel().queryByText(fr["debrief.all_saved"])).toBeNull();
  });

  it("recorded though its answer was lost no longer reads as failed", async () => {
    const { now, calls } = await refuse();
    now.fails.refusal.push(() => {
      now.state = "refused";
      return lost();
    });

    fireEvent.click(save());

    expect(await panel().findByText(fr["debrief.all_saved"])).toBeTruthy();
    expect(panel().queryByRole("alert")).toBeNull();
    expect(step(fr["debrief.next.refusal"])).toBeUndefined();
    expect(made(calls)).toEqual([PUT, POST]);
  });

  it("is not recorded when the debrief is not saved, and both are at the next try", async () => {
    const { now, calls } = await refuse();
    now.fails.debrief.push(() => answer(500));

    fireEvent.click(save());

    expect(await alerted()).toBe(`${fr["debrief.problem.failed"]} ${fr["debrief.problem.nor_refusal"]}`);
    expect([made(calls), now.state]).toEqual([[PUT], "sent"]);
    fireEvent.click(save());
    await waitFor(() => expect(made(calls)).toEqual([PUT, PUT, POST]));
    expect(await panel().findByRole("button", { name: fr["applications.refuse_undo"] })).toBeTruthy();
  });

  it("read in a mail while the debrief failed is not recorded again: only the debrief is left to save", async () => {
    const { now, calls } = await refuse();
    now.fails.debrief.push(() => {
      now.state = "refused";
      return answer(500);
    });

    fireEvent.click(save());

    await waitFor(() => expect(step(fr["debrief.next.refusal"])).toBeUndefined());
    expect(await alerted()).toBe(fr["debrief.problem.failed"]);
    fireEvent.click(save());
    await waitFor(() => expect(now.rounds[0]?.debrief?.was_hard).toBe("La panne."));
    expect(made(calls)).toEqual([PUT, PUT]);
  });

  it("read in a mail just before the save is taken as recorded", async () => {
    const { now, calls } = await refuse();
    now.state = "refused";

    fireEvent.click(save());

    expect(await panel().findByRole("button", { name: fr["applications.refuse_undo"] })).toBeTruthy();
    expect(panel().queryByRole("alert")).toBeNull();
    expect(made(calls)).toEqual([PUT, POST]);
  });

  it("is not offered on an application already refused, whose debrief can still be written", async () => {
    const { now, calls } = await openDebrief([held()], "refused");
    expect(panel().queryByRole("region", { name: fr["debrief.next"] })).toBeNull();
    type(fr["debrief.was_hard"], "La panne.");

    fireEvent.click(save());

    await waitFor(() => expect(now.rounds[0]?.debrief).toMatchObject({ was_hard: "La panne.", next: null }));
    expect(made(calls)).toEqual([PUT]);
  });
});
