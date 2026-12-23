import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { DECISION, REVIEW, REVIEW_COUNTS, aCard, fakeApi, reviewRoutes } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const fill = (template: string, n: number) => template.replace("{n}", String(n));
const offers = (n: number, from = 1, state = "triaged") =>
  Array.from({ length: n }, (_, at) => aCard({ id: from + at, title: `Offre ${from + at}`, state, logo: null }));
// By text, not by role: a role is slow to compute on a page of 50 offers.
const tab = (view: "to_review" | "later" | "screened_out", n: number) =>
  screen.findByText(fill(fr[`review.tab.${view}`], n), { selector: "[role=tab]" });
const rows = () => document.querySelectorAll("[data-row-id]");
const more = (n: number, words = fr) => screen.queryByText(fill(words["review.more"], n), { selector: "button" });
const rescues = () => screen.queryAllByText(fr["screened.rescue"], { selector: "button" });

/** Opens the screen, and keeps the search of each request: the view it asks for. */
function open(routes: Record<string, unknown>) {
  const asked: string[] = [];
  const spied = Object.entries(routes).map(([route, reply]) => [
    route,
    () => {
      if (route.includes("?view=")) asked.push(route.split("=")[1]!);
      return typeof reply === "function" ? (reply as () => unknown)() : reply;
    },
  ]);
  fakeApi(Object.fromEntries(spied) as Record<string, () => unknown>);
  render(<App />);
  return asked;
}

describe("a view's offers", () => {
  it("are asked for when its tab is clicked, once, its count shown before", async () => {
    let answer: (cards: unknown) => void = () => {};
    const asked = open({
      ...reviewRoutes({ to_review: offers(2), later: offers(1, 10, "later"), screened_out: offers(3, 20, "screened_out") }),
      [REVIEW("screened_out")]: () => new Promise((resolve) => (answer = resolve)),
    });
    const screenedOut = await tab("screened_out", 3);
    await tab("later", 1);
    expect(asked).toEqual(["to_review"]);

    fireEvent.click(screenedOut);
    expect(screen.getByRole("status").textContent).toBe(fr["screen.loading"]);
    await act(async () => answer(offers(3, 20, "screened_out")));
    expect(rescues()).toHaveLength(3);
    expect(screen.queryByText(fr["screen.loading"])).toBeNull();

    fireEvent.click(await tab("to_review", 2));
    expect(rows()).toHaveLength(2);
    fireEvent.click(await tab("screened_out", 3));
    expect(rescues()).toHaveLength(3);
    expect(asked).toEqual(["to_review", "screened_out"]);
  });

  it("that cannot be read say so, leave the other views usable, and are asked for again at the next click", async () => {
    let broken = true;
    open({
      ...reviewRoutes({ to_review: offers(2), screened_out: offers(1, 20, "screened_out") }),
      [REVIEW("screened_out")]: () => (broken ? new Response("boom", { status: 500 }) : offers(1, 20, "screened_out")),
    });
    fireEvent.click(await tab("screened_out", 1));
    expect((await screen.findByRole("alert")).textContent).toBe(fr["review.error"]);

    fireEvent.click(await tab("to_review", 2));
    expect(screen.queryByRole("alert")).toBeNull();
    expect(rows()).toHaveLength(2);

    broken = false;
    fireEvent.click(await tab("screened_out", 1));
    expect(await screen.findByRole("button", { name: fr["screened.rescue"] })).toBeTruthy();
  });

  it("that could not be read are asked for again when their own tab, still selected, is clicked", async () => {
    let broken = true;
    open({
      ...reviewRoutes({ to_review: offers(2), screened_out: offers(1, 20, "screened_out") }),
      [REVIEW("screened_out")]: () => (broken ? new Response("boom", { status: 500 }) : offers(1, 20, "screened_out")),
    });
    fireEvent.click(await tab("screened_out", 1));
    await screen.findByRole("alert");

    broken = false;
    fireEvent.click(await tab("screened_out", 1));

    await waitFor(() => expect(rescues()).toHaveLength(1));
    expect(screen.queryByText(fr["screen.loading"])).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("are not asked for again and again while an offer of To review is read again, which goes on back there", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const asked = open(
      reviewRoutes({ to_review: [aCard({ can_reread: true, rereading: true })], screened_out: offers(1, 20, "screened_out") }),
    );
    fireEvent.click(await tab("screened_out", 1));
    await waitFor(() => expect(rescues()).toHaveLength(1));

    await act(() => vi.advanceTimersByTimeAsync(16_000));
    expect(asked).toEqual(["to_review", "screened_out"]);

    fireEvent.click(await tab("to_review", 1));
    await act(() => vi.advanceTimersByTimeAsync(6_000));
    expect(asked).toEqual(["to_review", "screened_out", "to_review"]);
  });

  it.each([
    ["answered with the offer before the decision was", true],
    ["asked before the decision and answered after it", false],
  ])("hold an offer put in Later once, when that view was %s", async (_, first) => {
    const kept: unknown[] = [];
    let decided: (answer: unknown) => void = () => {};
    const held: (() => void)[] = [];
    open({
      ...reviewRoutes(),
      [REVIEW("to_review")]: () => offers(2).slice(kept.length),
      // What the database holds when asked; the answer itself may take its time.
      [REVIEW("later")]: () => {
        const cards = [...kept];
        return new Promise((resolve) => held.push(() => resolve(cards)));
      },
      [REVIEW_COUNTS]: () => ({ to_review: 2 - kept.length, later: kept.length, screened_out: 0 }),
      [DECISION(1)]: () => new Promise((resolve) => (decided = resolve)),
    });
    const commit = () => kept.push(aCard({ id: 1, title: "Offre 1", state: "later" }));
    fireEvent.click(await screen.findByRole("button", { name: fr["card.later"] }));
    if (first) commit();
    fireEvent.click(await tab("later", 0));
    await waitFor(() => expect(held).toHaveLength(1));
    if (first) await act(async () => held[0]!());
    else commit();
    await act(async () => decided({}));
    if (!first) await act(async () => held[0]!());

    await waitFor(() => expect(held).toHaveLength(2)); // asked again, now that both are known
    await act(async () => held[1]!());
    expect(screen.getAllByRole("heading", { name: "Offre 1" })).toHaveLength(1);
    await tab("later", 1);
    fireEvent.click(await tab("to_review", 1));
    await waitFor(() => expect(rows()).toHaveLength(1));
  });

  it("put in Later count there, whether that view was opened before or not", async () => {
    const later: unknown[] = [];
    const keep = (id: number) => () => (later.push(aCard({ id, title: `Offre ${id}`, state: "later" })), {});
    open({
      ...reviewRoutes({ to_review: offers(3) }),
      [REVIEW("later")]: () => [...later],
      [REVIEW_COUNTS]: () => ({ to_review: 3 - later.length, later: later.length, screened_out: 0 }),
      [DECISION(1)]: keep(1),
      [DECISION(2)]: keep(2),
    });
    fireEvent.click(await screen.findByRole("button", { name: fr["card.later"] }));
    fireEvent.click(await tab("later", 1));
    await screen.findByRole("heading", { name: "Offre 1" });

    fireEvent.click(await tab("to_review", 2));
    fireEvent.click(await screen.findByRole("button", { name: fr["card.later"] }));
    fireEvent.click(await tab("later", 2));
    expect(screen.getByRole("heading", { name: "Offre 2" })).toBeTruthy();
  });

  it("count what a scan or an added offer changed, in a view opened before too", async () => {
    let aside = 1;
    const asked = open({
      ...reviewRoutes({ to_review: offers(1) }),
      [REVIEW("screened_out")]: () => offers(aside, 20, "screened_out"),
      [REVIEW_COUNTS]: () => ({ to_review: 1, later: 0, screened_out: aside }),
      "POST /api/offers": { added: true },
    });
    fireEvent.click(await tab("screened_out", 1));
    await waitFor(() => expect(rescues()).toHaveLength(1));
    fireEvent.click(await tab("to_review", 1));

    aside = 2;
    fireEvent.click(screen.getByRole("button", { name: fr["review.add.open"] }));
    fireEvent.change(screen.getByRole("textbox", { name: fr["review.add.label"] }), { target: { value: "https://jobs.example.org/acme/cariste" } });
    fireEvent.click(screen.getByRole("button", { name: fr["review.add.submit"] }));

    fireEvent.click(await tab("screened_out", 2));
    await waitFor(() => expect(rescues()).toHaveLength(2));
    expect(asked).toEqual(["to_review", "screened_out", "to_review", "screened_out"]);
  });
});

describe("a long view", () => {
  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("shows 50 offers, then 50 more at each click, in %s", async (language, words) => {
    localStorage.setItem("applai.language", language);
    open(reviewRoutes({ to_review: offers(105) }));
    await waitFor(() => expect(rows()).toHaveLength(50));

    fireEvent.click(more(55, words)!);
    expect(rows()).toHaveLength(100);
    fireEvent.click(more(5, words)!);
    expect(rows()).toHaveLength(105);
    expect(more(0, words)).toBeNull();
  });

  it("counts and filters every offer, those not shown yet included", async () => {
    const contract = (name: string, n: number) => fr["review.contract.option"].replace("{name}", name).replace("{n}", String(n));
    open(reviewRoutes({ to_review: [...offers(55), aCard({ id: 99, title: "Stage data", contract_type: "internship", seen_at: "2020-01-01T09:00:00Z" })] }));
    await tab("to_review", 56);
    expect(screen.queryByText("Stage data")).toBeNull();

    fireEvent.click(screen.getByText(contract(fr["review.contract.all"], 56), { selector: "button" }));
    fireEvent.click(screen.getByText(contract(fr["contract.internship"], 1), { selector: "button" }));

    expect(screen.getAllByText("Stage data").length).toBeGreaterThan(0);
    expect(rows()).toHaveLength(1);
  });

  it("limits Later and the screened-out offers too, and each view opens on its first 50", async () => {
    open(reviewRoutes({ to_review: offers(60), later: offers(60, 100, "later"), screened_out: offers(60, 200, "screened_out") }));
    await tab("to_review", 60);
    fireEvent.click(more(10)!);
    expect(rows()).toHaveLength(60);

    fireEvent.click(await tab("later", 60));
    await waitFor(() => expect(document.querySelectorAll("article")).toHaveLength(50));
    fireEvent.click(await tab("screened_out", 60));
    await waitFor(() => expect(rescues()).toHaveLength(50));
    fireEvent.click(more(10)!);
    expect(rescues()).toHaveLength(60);
  });

  it("opens the next offer after a decision on the last one shown", async () => {
    open({ ...reviewRoutes({ to_review: offers(52) }), [DECISION(50)]: {} });
    await tab("to_review", 52);
    fireEvent.click(document.querySelector('[data-row-id="50"]')!);

    fireEvent.keyDown(document, { key: "ArrowRight" });

    await waitFor(() => expect(document.querySelector("article")?.id).toBe("offer-51"));
    expect(rows()).toHaveLength(50);
  });
});
