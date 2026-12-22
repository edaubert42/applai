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
    await openBoard({}, {
      "GET /api/applications": () =>
        applicationsRoutes(row.state === "refused" ? { refused: [row] } : { sent: [row] })["GET /api/applications"],
      [`POST /api/applications/${ids}/refusal`]: () => {
        row = { ...row, state: "refused" };
        return new Response(null, { status: 204 });
      },
    });

    fireEvent.click(screen.getByRole("button", { name: fr["applications.refuse"] }));

    await screen.findByRole("button", { name: fr["applications.refuse_undo"] });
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
