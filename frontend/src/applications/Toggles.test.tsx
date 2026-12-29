import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { Applications, Row } from "../api";
import { aFormReview, aRow, applicationsRoutes, fakeApi, reviewRoutes } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const TOGGLES = ["to_finalize", "sent", "in_process", "ended"] as const;
type Toggle = (typeof TOGGLES)[number];

const app = (id: number, title: string, state: string, more: Partial<Row> = {}) =>
  aRow({ id, offer_id: id, title, state, ...more });
const board = (groups: Partial<Applications>) => applicationsRoutes(groups)["GET /api/applications"];
const full: Partial<Applications> = {
  waiting: [app(1, "Chef de quai", "drafted", { contract_type: "permanent" })],
  in_progress: [app(2, "Cariste", "filled", { changed_at: "2026-11-21T09:30:00Z" })],
  sent: [app(3, "Agent de transit", "sent", { contract_type: "permanent", sent_at: "2026-11-19T09:30:00Z" })],
  interviews: [app(4, "Magasinier", "sent", { interview_at: "2026-11-20T09:30:00Z" })],
  refused: [app(5, "Planificateur", "refused"), app(6, "Gestionnaire de flotte", "refused")],
  archived: [app(7, "Affréteur", "Archivée")],
};

async function open(groups: Partial<Applications> = full, routes: Parameters<typeof fakeApi>[0] = {}, words = fr) {
  fakeApi({ ...reviewRoutes(), ...applicationsRoutes(groups), ...routes });
  if (words === en) localStorage.setItem("applai.language", "en");
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: words["nav.applications"] }));
  await screen.findByRole("group", { name: words["applications.toggle.label"] });
}

const bar = (words = fr) => within(screen.getByRole("group", { name: words["applications.toggle.label"] }));
const toggle = (name: Toggle, words = fr) =>
  bar(words).getByRole("button", { name: new RegExp(`^${words[`applications.toggle.${name}`]} \\d+$`) });
const choose = (name: Toggle) => fireEvent.click(toggle(name));
const pressed = (words = fr) => bar(words).getByRole("button", { pressed: true });
const counts = (words = fr) => bar(words).getAllByRole("button").map((button) => button.textContent);
const titles = () => [...document.querySelectorAll("li h3")].filter((title) => !title.closest("[hidden]")).map((heading) => heading.textContent);
const headings = () => screen.queryAllByRole("heading", { level: 2, name: / · \d+$/ }).map((heading) => heading.textContent);
const rowOf = (title: string) => within(screen.getByRole("heading", { level: 3, name: title }).closest("li") as HTMLElement);

describe("the toggles of the Applications screen", () => {
  it.each([
    [fr, ["À finaliser 2", "Envoyées 1", "En process 1", "Terminées 3"]],
    [en, ["To finalize 2", "Sent 1", "In process 1", "Ended 3"]],
  ])("stand in order under the strip, To finalize pressed, only its applications on screen", async (words, names) => {
    await open(full, {}, words);

    expect(counts(words)).toEqual(names);
    expect(pressed(words)).toBe(toggle("to_finalize", words));
    expect(bar(words).getAllByRole("button", { pressed: false })).toHaveLength(3);
    const strip = screen.getByRole("region", { name: words["applications.strip.label"] });
    expect(strip.compareDocumentPosition(toggle("sent", words))).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    expect(titles()).toEqual(["Cariste", "Chef de quai"]); // one list, the latest change first
    fireEvent.click(toggle("sent", words));
    expect(pressed(words)).toBe(toggle("sent", words));
    expect(titles()).toEqual(["Agent de transit"]);
  });

  it("count what they hold, following the Contract filter and each refresh of the board", async () => {
    let answer = board(full);
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await open(full, { "GET /api/applications": () => answer });

    answer = board({ ...full, sent: [] });
    await act(() => vi.advanceTimersByTimeAsync(5_000)); // the poll of a working row
    expect(counts()).toEqual(["À finaliser 2", "Envoyées 0", "En process 1", "Terminées 3"]);

    fireEvent.click(screen.getByRole("button", { name: new RegExp(`^${fr["review.contract.label"]} \\(`) }));
    fireEvent.click(screen.getByRole("menuitemradio", { name: "CDI (1)" }));
    expect(counts()).toEqual(["À finaliser 1", "Envoyées 0", "En process 0", "Terminées 0"]);
  });

  it.each([
    [fr, ["Entretiens · 1"], ["Refus · 2", "Archivées · 1"]],
    [en, ["Interviews · 1"], ["Refused · 2", "Archived · 1"]],
  ])("head each status of In process and Ended, leaving out the empty ones", async (words, inProcess, ended) => {
    await open(full, {}, words);

    for (const [name, expected] of [["to_finalize", []], ["sent", []], ["in_process", inProcess], ["ended", ended]] as const) {
      fireEvent.click(toggle(name, words));
      expect(headings()).toEqual(expected);
    }
    expect(screen.getByRole("heading", { level: 3, name: "Affréteur" }).closest("li details")).toBeNull();
    expect(screen.getByRole("heading", { level: 3, name: "Affréteur" }).closest("details")).toBeNull(); // not folded
  });

  it.each([
    [fr, "Aucune candidature ici."],
    [en, "No application here."],
  ])("say when they hold no application", async (words, text) => {
    await open({}, {}, words);

    for (const name of TOGGLES) {
      fireEvent.click(toggle(name, words));
      expect(screen.getByText(text)).toBeTruthy();
    }
  });

  it("keep the choice after the Trace, another tab and a reload; a stored stranger opens To finalize", async () => {
    await open();
    choose("ended");
    fireEvent.click(rowOf("Planificateur").getByRole("button", { name: fr["trace.open"] }));
    fireEvent.click(await screen.findByRole("button", { name: fr["correct.back"] }));
    expect(pressed()).toBe(toggle("ended"));
    fireEvent.click(screen.getByRole("button", { name: fr["nav.review"] }));
    fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));
    expect(pressed()).toBe(toggle("ended"));
    cleanup();
    await open();
    expect(pressed()).toBe(toggle("ended"));
    cleanup();
    localStorage.setItem("applai.toggle", "refused");
    await open();
    expect(pressed()).toBe(toggle("to_finalize"));
  });

  type Move = [string, Toggle, keyof Applications, Toggle, keyof Applications, (keyof typeof fr)[], string];
  const moves: Move[] = [
    ["sent", "to_finalize", "waiting", "sent", "sent", ["applications.sent_outside.open", "applications.sent_outside.confirm"], "POST sent-outside"],
    ["dropped", "to_finalize", "waiting", "ended", "dropped", ["validation.drop", "decline.save"], "POST drop"],
    ["taken back", "ended", "dropped", "to_finalize", "waiting", ["applications.rescue.open", "applications.rescue.confirm"], "POST rescue"],
    ["refused", "sent", "sent", "ended", "refused", ["applications.refuse"], "POST refusal"],
    ["refusal undone", "ended", "refused", "sent", "sent", ["applications.refuse_undo"], "DELETE refusal"],
    ["interview", "sent", "sent", "in_process", "interviews", ["applications.interview"], "POST interview"],
    ["interview undone", "in_process", "interviews", "sent", "sent", ["applications.interview_undo"], "DELETE interview"],
    ["exchange", "sent", "sent", "in_process", "exchanges", ["applications.exchange"], "POST exchange"],
    ["exchange undone", "in_process", "exchanges", "sent", "sent", ["applications.exchange_undo"], "DELETE exchange"],
  ];
  const STATE: Partial<Record<keyof Applications, string>> = { waiting: "drafted", dropped: "dropped", refused: "refused" };
  const rowIn = (group: keyof Applications) =>
    app(9, "Préparateur", STATE[group] ?? "sent", {
      interview_at: group === "interviews" ? "2026-11-20T09:30:00Z" : null,
      exchange_at: group === "exchanges" ? "2026-11-20T09:30:00Z" : null,
    });

  it.each(moves)("move an application once %s, without changing the choice", async (_, from, was, to, now, clicks, call) => {
    let answer = board({ [was]: [rowIn(was)] });
    const [method, action] = call.split(" ");
    await open({}, {
      "GET /api/applications": () => answer,
      [`${method} /api/applications/9/${action}`]: () => {
        answer = board({ [now]: [rowIn(now)] });
        return new Response(null, { status: 204 });
      },
    });
    choose(from);

    for (const key of clicks) {
      if (key === "decline.save") fireEvent.keyDown(document, { key: "8" }); // a reason first
      fireEvent.click(screen.getByRole("button", { name: fr[key] }));
    }

    expect(await screen.findByText(fr["applications.none"])).toBeTruthy();
    expect(pressed()).toBe(toggle(from));
    expect(toggle(from).textContent).toMatch(/ 0$/);
    expect(toggle(to).textContent).toMatch(/ 1$/);
  });

  it("keep the sent panel open when its row changes toggle, and close it on another choice", async () => {
    const row = rowIn("sent");
    let answer = board({ sent: [row] });
    await open({}, {
      "GET /api/applications": () => answer,
      "GET /api/applications/9/review": aFormReview({ application_id: 9, state: "sent" }),
      "POST /api/applications/9/interview": () => {
        answer = board({ interviews: [rowIn("interviews")] });
        return new Response(null, { status: 204 });
      },
    });
    choose("sent");
    fireEvent.click(screen.getByRole("button", { name: fr["validation.open_sent"] }));
    const side = within(await screen.findByRole("complementary"));

    fireEvent.click(side.getByRole("button", { name: fr["applications.interview"] }));

    expect(await side.findByRole("button", { name: fr["applications.interview_undo"] })).toBeTruthy();
    expect(titles()).toEqual([]);
    choose("sent"); // the one already chosen
    expect(screen.getByRole("complementary")).toBeTruthy();
    choose("in_process");
    expect(screen.queryByRole("complementary")).toBeNull();
  });

  it("close the drop panel on another choice, so its keys do not come back with the row", async () => {
    await open();
    fireEvent.click(rowOf("Chef de quai").getByRole("button", { name: fr["validation.drop"] }));
    expect(screen.getByText(fr["drop.title"])).toBeTruthy();

    choose("sent");
    choose("to_finalize");

    expect(screen.queryByText(fr["drop.title"])).toBeNull();
  });

  it.each([
    ["refusal", "sent", "refusal", ["applications.refuse"], "applications.refuse_failed"],
    ["interview", "sent", "interview", ["applications.interview"], "applications.interview_failed"],
    ["drop", "waiting", "drop", ["validation.drop", "decline.save"], "applications.drop_failed"],
  ] as const)("still say a %s failed once another toggle was chosen meanwhile", async (_, group, action, clicks, error) => {
    let fail = () => {};
    const answer = new Promise<Response>((done) => (fail = () => done(new Response(null, { status: 500 }))));
    let posts = 0;
    await open({ [group]: [rowIn(group)] }, { [`POST /api/applications/9/${action}`]: () => (posts++, answer) });
    const from = group === "sent" ? "sent" : "to_finalize";
    choose(from);
    for (const key of clicks) {
      if (key === "decline.save") fireEvent.keyDown(document, { key: "8" });
      fireEvent.click(screen.getByRole("button", { name: fr[key] }));
    }

    choose("ended");
    fireEvent.keyDown(document, { key: "Escape" }); // a panel off screen hears no key
    fireEvent.keyDown(document, { key: "Enter" });
    await act(async () => fail());
    fireEvent.keyDown(document, { key: "Enter" });
    choose(from);

    expect(screen.getByRole("alert").textContent).toBe(fr[error]);
    expect(toggle(from).textContent).toMatch(/ 1$/);
    expect(posts).toBe(1);
  });

  it("wrap two by two when the column is too narrow", async () => {
    await open();

    const group = screen.getByRole("group", { name: fr["applications.toggle.label"] });
    expect(group.className).toContain("@container");
    expect(group.firstElementChild?.className).toContain("grid-cols-2");
    expect(group.firstElementChild?.className).toContain("@xl:grid-cols-4");
  });

  it("are named in the glossary, and the headings no screen shows any more are gone", () => {
    const glossary = readFileSync(resolve(__dirname, "../../../GLOSSARY.md"), "utf8");
    for (const name of TOGGLES) expect(glossary).toContain(`**${en[`applications.toggle.${name}`]}** (« ${fr[`applications.toggle.${name}`]} »):`);
    for (const words of [fr, en]) {
      expect(Object.keys(words).filter((key) => /^applications\.group\.(in_progress|sent)$/.test(key))).toEqual([]);
    }
  });
});
