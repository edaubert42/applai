import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { aDraft, aRow, anAnswer, applicationsRoutes, fakeApi, reviewRoutes, servicesRoutes, type Call } from "../fake-api";
import fr from "../locales/fr.json";

const CHECK = "POST /api/applications/7/check";
const GENERATE = "POST /api/applications/7/generate";
const CHOICE = { title: "Data engineer", contract: "permanent", lang: "fr", photo: false };
const KEPT_CV = `GET /api/applications/7/cv?${new URLSearchParams({ ...CHOICE, photo: "false" })}`;
const WRONG_FIGURE = { severity: "blocking", field: "Lettre", message: "Les 120 entrepôts sont liés au mauvais fait." };
const LONG_TITLE = { severity: "warning", field: "CV", message: "Le titre est long." };
const letter = anAnswer({ id: 1, kind: "cover_letter", field_index: 0, label: "Lettre de motivation", text: "J’ai prévu 120 entrepôts.", sentences: [] });

let downloads: string[];

beforeEach(() => {
  downloads = [];
  Object.assign(URL, { createObjectURL: () => "blob:http://localhost/cv", revokeObjectURL: () => {} });
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
    downloads.push(this.download);
  });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  Reflect.deleteProperty(URL, "createObjectURL");
  Reflect.deleteProperty(URL, "revokeObjectURL");
});

/** Opens the page of a fictional by-hand application whose letter is generated. */
async function openPage(routes: Record<string, unknown>) {
  const calls = fakeApi({
    ...reviewRoutes(),
    ...servicesRoutes(),
    ...applicationsRoutes({
      in_progress: [aRow({ id: 7, offer_id: 7, title: "Data engineer", company: "Pivoine Analytics", by_hand_at: "2026-12-05T09:30:00Z", language: "fr", cv_title: "Data engineer" })],
    }),
    "GET /api/applications/7/draft": aDraft([letter]),
    ...routes,
  });
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: fr["nav.generate"] }));
  fireEvent.click(await screen.findByRole("button", { name: /Data engineer/ }));
  await screen.findByText("J’ai prévu 120 entrepôts.");
  return calls;
}

const verify = () => fireEvent.click(screen.getByRole("button", { name: fr["generate.check"] }));
const checks = (calls: Call[]) => calls.filter((call) => call.method === "POST" && call.path.endsWith("/check")).map((call) => call.body);
const letterCard = () => within(screen.getByRole("article", { name: "Lettre de motivation" }));
const cvBlock = () => within(screen.getByRole("button", { name: fr["settings.cv.download"] }).closest("form")!);
/** What the server answers: the problems, and the CV choice and letter text it checked. */
const checked = (problems: unknown[], text = letter.text) => ({ problems, cv: CHOICE, letter: text });
const problem = (message: string) => fr["generate.check_blocking"].replace("{message}", message);
const warning = (message: string) => fr["generate.check_warning"].replace("{message}", message);

describe("« Vérifier » on a by-hand application's page", () => {
  it("checks the CV block's choice and shows a blocking problem in red beside the letter, a warning beside the CV", async () => {
    const calls = await openPage({ [CHECK]: checked([WRONG_FIGURE, LONG_TITLE]) });

    verify();

    const blocking = await letterCard().findByText(problem(WRONG_FIGURE.message));
    expect(checks(calls)).toEqual([CHOICE]);
    expect(blocking.className).toContain("text-minus");
    const cvWarning = cvBlock().getByText(warning(LONG_TITLE.message));
    expect(cvWarning.className).not.toContain("text-minus");
    expect(cvBlock().queryByText(problem(WRONG_FIGURE.message))).toBeNull();
    expect(screen.queryByText(fr["generate.checked"])).toBeNull();
    expect(letterCard().getByRole("link", { name: fr["generate.pdf"] })).toBeTruthy(); // the download stays
  });

  it("says a check with no blocking problem passed, and downloads the CV checked", async () => {
    await openPage({ [CHECK]: checked([]), [KEPT_CV]: () => new Response(new Blob(["%PDF-1.7"])) });

    verify();
    expect(await screen.findByText(fr["generate.checked"])).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: fr["settings.cv.download"] }));

    await waitFor(() => expect(downloads).toHaveLength(1));
  });

  it("says a failed check failed, shows nothing as checked, and checks again on a retry", async () => {
    const answers = [Response.json({ detail: "agent review failed: timeout" }, { status: 502 }), Response.json(checked([]))];
    const calls = await openPage({ [CHECK]: () => answers.shift()! });

    verify();
    expect((await screen.findByRole("alert")).textContent).toBe(fr["generate.check_failed"]);
    expect(screen.queryByText(fr["generate.checked"])).toBeNull();
    verify();

    expect(await screen.findByText(fr["generate.checked"])).toBeTruthy();
    expect(checks(calls)).toEqual([CHOICE, CHOICE]);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("asks for a new check once the letter is generated again or the CV choice changes", async () => {
    const edited = { ...letter, text: "J’ai prévu 80 entrepôts." };
    const answers = [checked([WRONG_FIGURE]), checked([WRONG_FIGURE], edited.text)];
    await openPage({ [CHECK]: () => answers.shift()!, [GENERATE]: aDraft([edited]) });
    verify();
    await letterCard().findByText(problem(WRONG_FIGURE.message));

    fireEvent.click(within(screen.getByRole("region", { name: fr["generate.letter"] })).getByRole("button", { name: fr["generate.generate"] }));

    expect(await screen.findByText(fr["generate.check_again"])).toBeTruthy();
    expect(screen.queryByText(problem(WRONG_FIGURE.message))).toBeNull();
    verify();
    await letterCard().findByText(problem(WRONG_FIGURE.message));
    expect(screen.queryByText(fr["generate.check_again"])).toBeNull();
    fireEvent.change(screen.getByRole("combobox", { name: fr["settings.cv.title"] }), { target: { value: "AI Engineer" } });
    expect(screen.getByText(fr["generate.check_again"])).toBeTruthy();
  });
});
