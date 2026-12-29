import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { Applications, Row } from "../api";
import { aRow, applicationsRoutes, fakeApi, reviewRoutes } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

// 20 December 2026, noon in New York: local days and UTC days differ in the evening.
beforeEach(() => {
  vi.stubEnv("TZ", "America/New_York");
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-12-20T17:00:00Z"));
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

let ids = 0;
const sent = (sent_at: string | null, overrides: Partial<Row> = {}) =>
  aRow({ id: ++ids, offer_id: ids, state: "sent", sent_at, ...overrides });
const refused = (sent_at: string, overrides: Partial<Row> = {}) => sent(sent_at, { state: "refused", ...overrides });
const INTERVIEW = "2026-12-18T15:00:00Z";
const TODAY = "2026-12-20T14:00:00Z";

async function openBoard(groups: Partial<Applications>, routes: Parameters<typeof fakeApi>[0] = {}, words = fr) {
  const calls = fakeApi({ ...reviewRoutes(), ...applicationsRoutes(groups), ...routes });
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: words["nav.applications"] }));
  await screen.findAllByRole("region");
  return calls;
}

const strip = () => within(screen.getByRole("region", { name: fr["applications.strip.label"] }));
const pill = (period: "week" | "month" | "all") => strip().getByRole("button", { name: fr[`applications.strip.${period}`] });
const choose = (period: "week" | "month" | "all") => fireEvent.click(pill(period));

/** The value and the line under each of the four figures. */
function figures(words = fr) {
  const within_ = within(screen.getByRole("region", { name: words["applications.strip.label"] }));
  return (["sent", "return_rate", "refusal_rate", "interview_rate"] as const).map((key) => {
    const [, ...rest] = within_.getByText(words[`applications.strip.${key}`]).parentElement!.children;
    return rest.map((part) => part.textContent!.replace(/\s/g, " "));
  });
}

describe("the strip of the sends", () => {
  it("gives each period its four figures and its first day, in whole local days", async () => {
    await openBoard({
      sent: [
        sent(TODAY),
        sent("2026-11-21T15:00:00Z"), // 29 days ago: the last day of the month
        sent("2026-10-03T15:00:00Z"), // the first send
      ],
      refused: [
        refused("2026-12-15T04:30:00Z"), // 14 December, 23:30 local: 6 days ago
        refused("2026-11-21T04:30:00Z"), // 20 November, 23:30 local: 30 days ago
      ],
      interviews: [sent("2026-12-14T04:30:00Z", { interview_at: INTERVIEW })], // 13 December, 23:30 local: 7 days ago
    });

    expect(figures()).toEqual([
      ["2", "depuis le 14 déc."],
      ["50 %", "1 réponse"],
      ["50 %", "1 refus"],
      ["0 %", "0 entretien"],
    ]);
    choose("month");
    expect(figures()).toEqual([
      ["4", "depuis le 21 nov."],
      ["50 %", "2 réponses"],
      ["25 %", "1 refus"],
      ["25 %", "1 entretien"],
    ]);
    choose("all");
    expect(figures()).toEqual([
      ["6", "depuis le 3 oct."],
      ["50 %", "3 réponses"],
      ["33 %", "2 refus"],
      ["16,7 %", "1 entretien"],
    ]);
  });

  it("counts an application refused after an interview as an interview, and once", async () => {
    await openBoard({ sent: [sent(TODAY)], refused: [refused(TODAY, { interview_at: INTERVIEW })] });

    expect(figures().slice(1)).toEqual([
      ["50 %", "1 réponse"],
      ["0 %", "0 refus"],
      ["50 %", "1 entretien"],
    ]);
  });

  it("counts an exchange as a response, unless the send went further: a refusal or an interview", async () => {
    const exchange_at = INTERVIEW;
    await openBoard({
      sent: [sent(TODAY)],
      exchanges: [sent(TODAY, { exchange_at }), sent(TODAY, { exchange_at })],
      refused: [refused(TODAY, { exchange_at })],
      interviews: [sent(TODAY, { exchange_at, interview_at: INTERVIEW })],
    });

    expect(figures()).toEqual([
      ["5", "depuis le 14 déc."],
      ["80 %", "4 réponses"],
      ["20 %", "1 refus"],
      ["20 %", "1 entretien"],
    ]);
    for (const part of ["Entretien 1", "Refus 1", "Échange 2", "Sans réponse 1"]) expect(strip().getByText(part)).toBeTruthy();
    expect(columns().at(-1)).toBe("dim. 20 : 5 envois, 1 entretien, 1 refus, 2 échanges, 1 sans réponse");
  });

  it("counts an acknowledged application as sent without a response", async () => {
    await openBoard({ sent: [sent(TODAY, { acknowledged_at: INTERVIEW })] });

    expect(figures().slice(0, 2)).toEqual([
      ["1", "depuis le 14 déc."],
      ["0 %", "0 réponse"],
    ]);
  });

  it("shows 0 and no rate for a period without a send", async () => {
    await openBoard({ sent: [sent("2026-10-03T15:00:00Z")] });

    expect(figures()).toEqual([
      ["0", "depuis le 14 déc."],
      ["–", "0 réponse"],
      ["–", "0 refus"],
      ["–", "0 entretien"],
    ]);
  });

  it("is not there with no send at all", async () => {
    await openBoard({ sent: [sent(null, { id: null, origin: "old_workflow" })] });

    expect(screen.queryByRole("region", { name: fr["applications.strip.label"] })).toBeNull();
  });

  it("follows the contract filter, and its period leaves the rows below as they are", async () => {
    localStorage.setItem("applai.toggle", "sent");
    await openBoard({ sent: [sent(TODAY, { contract_type: "permanent" }), sent("2026-10-03T15:00:00Z", { contract_type: "internship" })] });
    expect(figures()[0]).toEqual(["1", "depuis le 14 déc."]);

    choose("all");
    expect(figures()[0]).toEqual(["2", "depuis le 3 oct."]);
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
    choose("week");
    expect(screen.getAllByRole("listitem")).toHaveLength(2);

    fireEvent.click(screen.getByRole("button", { name: new RegExp(fr["review.contract.label"]) }));
    fireEvent.click(screen.getByRole("menuitemradio", { name: new RegExp(fr["contract.internship"]) }));
    expect(figures()[0]).toEqual(["0", "depuis le 14 déc."]);
  });

  it("changes at once on a click on « Refus »", async () => {
    let row = sent(TODAY);
    localStorage.setItem("applai.toggle", "sent");
    await openBoard({}, {
      "GET /api/applications": () =>
        applicationsRoutes(row.state === "refused" ? { refused: [row] } : { sent: [row] })["GET /api/applications"],
      [`POST /api/applications/${ids}/refusal`]: () => {
        row = { ...row, state: "refused" };
        return new Response(null, { status: 204 });
      },
    });

    fireEvent.click(screen.getByRole("button", { name: fr["applications.refuse"] }));

    await screen.findByRole("button", { name: `${fr["applications.toggle.ended"]} 1` });
    expect(figures()[2]).toEqual(["100 %", "1 refus"]);
  });

  it("is on the last 7 days until a period is chosen, which is kept after a reload", async () => {
    await openBoard({ sent: [sent(TODAY)] });
    expect(pill("week").getAttribute("aria-pressed")).toBe("true");

    choose("month");
    cleanup();
    await openBoard({ sent: [sent(TODAY)] });

    expect(pill("month").getAttribute("aria-pressed")).toBe("true");
    expect(pill("week").getAttribute("aria-pressed")).toBe("false");
  });

  it("is on « Depuis le début » in the demo until a period is chosen", async () => {
    const demo = { "GET /api/health": { status: "ok", database_revision: "0001", demo: true } };
    await openBoard({ sent: [sent(TODAY)] }, demo);
    await screen.findByRole("note"); // the demo banner: health has answered
    expect(pill("all").getAttribute("aria-pressed")).toBe("true");

    choose("week");
    cleanup();
    await openBoard({ sent: [sent(TODAY)] }, demo);
    await screen.findByRole("note");

    expect(pill("week").getAttribute("aria-pressed")).toBe("true");
  });

  it("says its counts in the singular or the plural in English", async () => {
    localStorage.setItem("applai.language", "en");
    await openBoard(
      { refused: [refused(TODAY)], interviews: [sent(TODAY, { interview_at: INTERVIEW }), sent(TODAY, { interview_at: INTERVIEW })] },
      {},
      en,
    );

    expect(figures(en).map(([, line]) => line)).toEqual(["since Dec 14", "3 responses", "1 refusal", "2 interviews"]);
    cleanup();

    await openBoard({ sent: [sent(TODAY)], refused: [refused(TODAY)] }, {}, en);
    expect(figures(en).map(([, line]) => line)).toEqual(["since Dec 14", "1 response", "1 refusal", "0 interviews"]);
  });
});

/** Each column's accessible name, left to right. */
const columns = (words = fr) =>
  within(screen.getByRole("region", { name: words["applications.strip.label"] }))
    .getAllByRole("img")
    .map((column) => column.getAttribute("aria-label")!);
/** The day, week or month of each column, with its number of sends. */
const totals = () => columns().map((name) => name.split(", ")[0]!);
const title = (unit: "day" | "week" | "month") => strip().queryByRole("heading", { name: fr[`applications.strip.per_${unit}`] });
const older = () => strip().queryByText(/autres? refus reçus?/);

describe("the columns of the sends", () => {
  it("has a column for each of the last 7 days, whose totals add up to the sends", async () => {
    await openBoard({
      sent: [sent("2026-12-14T15:00:00Z"), sent("2026-12-14T16:00:00Z"), sent(TODAY), sent("2026-12-13T15:00:00Z")],
      refused: [refused("2026-12-17T15:00:00Z")],
    });

    expect(title("day")).not.toBeNull();
    expect(totals()).toEqual([
      "lun. 14 : 2 envois",
      "mar. 15 : 0 envoi",
      "mer. 16 : 0 envoi",
      "jeu. 17 : 1 envoi",
      "ven. 18 : 0 envoi",
      "sam. 19 : 0 envoi",
      "dim. 20 : 1 envoi",
    ]);
    expect(figures()[0]![0]).toBe("4");
  });

  it("has a column for each week from Monday over 1 month, and counts only the period's sends", async () => {
    await openBoard({
      sent: [
        sent("2026-11-20T15:00:00Z"), // Friday of the first week, 30 days ago: out
        sent("2026-11-21T15:00:00Z"),
        sent("2026-11-25T15:00:00Z"),
        sent("2026-12-07T15:00:00Z"),
        sent(TODAY),
      ],
    });
    choose("month");

    expect(title("week")).not.toBeNull();
    expect(totals()).toEqual(["16 nov. : 1 envoi", "23 nov. : 1 envoi", "30 nov. : 0 envoi", "7 déc. : 1 envoi", "14 déc. : 1 envoi"]);
    expect(figures()[0]![0]).toBe("4");
  });

  it("shows weeks since the start up to 12 of them, and months beyond", async () => {
    await openBoard({ sent: [sent("2026-09-28T15:00:00Z"), sent(TODAY)] });
    choose("all");

    expect(title("week")).not.toBeNull();
    expect(totals()).toHaveLength(12);
    expect(totals()[0]).toBe("28 sept. : 1 envoi");
    cleanup();

    await openBoard({ sent: [sent("2026-09-27T15:00:00Z"), sent(TODAY)] });

    expect(title("month")).not.toBeNull();
    expect(totals()).toEqual(["sept. : 1 envoi", "oct. : 0 envoi", "nov. : 0 envoi", "déc. : 1 envoi"]);
  });

  it("keeps each send in its own column across the change of year", async () => {
    vi.setSystemTime(new Date("2027-01-02T17:00:00Z"));
    await openBoard({ sent: [sent("2027-01-01T04:30:00Z"), sent("2027-01-01T05:30:00Z"), sent("2026-12-27T15:00:00Z")] });

    expect(totals().slice(4)).toEqual(["jeu. 31 : 1 envoi", "ven. 1 : 1 envoi", "sam. 2 : 0 envoi"]);
    choose("month");
    expect(totals().slice(-2)).toEqual(["21 déc. : 1 envoi", "28 déc. : 2 envois"]);
  });

  it("keeps each send in its own column across the change to summer time", async () => {
    vi.setSystemTime(new Date("2027-03-18T16:00:00Z")); // New York moved its clocks on 14 March
    await openBoard({
      sent: [
        sent("2027-03-15T03:30:00Z"), // Sunday 14, 23:30 local
        sent("2027-03-15T04:30:00Z"), // Monday 15, 00:30 local
      ],
    });

    expect(totals().slice(0, 4)).toEqual(["ven. 12 : 0 envoi", "sam. 13 : 0 envoi", "dim. 14 : 1 envoi", "lun. 15 : 1 envoi"]);
    choose("month");
    expect(totals().slice(-2)).toEqual(["8 mars : 1 envoi", "15 mars : 1 envoi"]);
  });

  it("gives in the legend the counts of the figures, an interview refused since as an interview", async () => {
    await openBoard({
      sent: [sent(TODAY)],
      refused: [refused(TODAY), refused(TODAY, { interview_at: INTERVIEW })],
      interviews: [sent(TODAY, { interview_at: INTERVIEW })],
    });

    expect(strip().getByText("Entretien 2")).toBeTruthy();
    expect(strip().getByText("Refus 1")).toBeTruthy();
    expect(strip().getByText("Sans réponse 1")).toBeTruthy();
    expect(figures().map(([, line]) => line).slice(2)).toEqual(["1 refus", "2 entretiens"]);
  });

  it("says in a line the refusals received in the period for older sends, which no column holds", async () => {
    const before = "2026-11-10T15:00:00Z";
    const mail = refused(before, { refusal_received_at: TODAY });
    const byHand = refused(before, { changed_at: TODAY });
    const others = [
      refused(before, { refusal_received_at: before, changed_at: TODAY }), // its mail is older than the period
      refused(before, { changed_at: TODAY, interview_at: INTERVIEW }),
    ];
    const probable = sent(before, { refusal_received_at: TODAY }); // still to confirm: not a refusal yet

    await openBoard({ sent: [probable], refused: [mail, ...others] });
    expect(older()!.textContent).toBe("1 autre refus reçu sur la période, pour un envoi plus ancien.");
    cleanup();

    await openBoard({ refused: [mail, byHand, ...others] });
    expect(older()!.textContent).toBe("2 autres refus reçus sur la période, pour des envois plus anciens.");
    expect(totals().every((total) => total.endsWith(" : 0 envoi"))).toBe(true);
    expect(figures()[2]).toEqual(["–", "0 refus"]);
    choose("all");
    expect(older()).toBeNull();
  });

  it("says the older refusals in English, and nothing when there is none", async () => {
    localStorage.setItem("applai.language", "en");
    const before = "2026-11-10T15:00:00Z";
    const line = () => screen.queryByText(/more refusals? received/)?.textContent;

    await openBoard({ sent: [sent(TODAY)] }, {}, en);
    expect(line()).toBeUndefined();
    cleanup();

    await openBoard({ refused: [refused(before, { changed_at: TODAY })] }, {}, en);
    expect(line()).toBe("1 more refusal received in this period, for an older send.");
    cleanup();

    await openBoard({ refused: [refused(before, { changed_at: TODAY }), refused(before, { changed_at: TODAY })] }, {}, en);
    expect(line()).toBe("2 more refusals received in this period, for older sends.");
  });

  it("names each column with all it holds", async () => {
    const groups = {
      sent: [sent("2026-12-14T15:00:00Z"), sent("2026-12-14T15:00:00Z")],
      refused: [refused("2026-12-14T15:00:00Z")],
    };
    await openBoard(groups);
    expect(columns()[0]).toBe("lun. 14 : 3 envois, 0 entretien, 1 refus, 0 échange, 2 sans réponse");
    cleanup();

    localStorage.setItem("applai.language", "en");
    await openBoard(groups, {}, en);
    expect(columns(en)[0]).toBe("Mon 14: 3 sends, 0 interviews, 1 refusal, 0 exchanges, 2 without a response");
  });
});
