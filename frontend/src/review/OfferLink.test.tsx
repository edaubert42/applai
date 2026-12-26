import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { DECISION, REVIEW, REVIEW_COUNTS, aCard, fakeApi, reviewRoutes } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

const PLACE = (id: number) => `GET /api/offers/${id}/place`;
const many = Array.from({ length: 60 }, (_, index) =>
  aCard({ id: index + 1, title: `Offre ${index + 1}`, company: `Société ${index + 1}`, logo: null }),
);
let scrolled: (string | undefined)[] = [];

beforeEach(() => {
  scrolled = [];
  Element.prototype.scrollIntoView = function (this: HTMLElement) {
    scrolled.push(this.dataset.rowId ?? this.id);
  };
});

afterEach(() => {
  delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
  window.history.replaceState(null, "", "/");
  vi.unstubAllGlobals();
});

function open(address: string, routes: Record<string, unknown>) {
  window.history.replaceState(null, "", address);
  const calls = fakeApi(routes);
  render(<App />);
  return calls;
}

const routesFor = (id: number, place: string, views: Parameters<typeof reviewRoutes>[0] = { to_review: many }) => ({
  ...reviewRoutes(views),
  [PLACE(id)]: { place },
});
const article = (title: string) => screen.findByRole("article", { name: title });
const selectedRow = () => document.querySelector('[data-row-id][aria-current="true"]')?.getAttribute("data-row-id");
const nav = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const tab = (view: "to_review" | "later", n: number) =>
  fireEvent.click(screen.getByRole("tab", { name: fr[`review.tab.${view}`].replace("{n}", String(n)) }));

describe("a link to one offer", () => {
  it("opens To review on its card, marked and in view, past the first page and the contract filter", async () => {
    localStorage.setItem("applai.contract", "internship");
    const calls = open("/?offer=55", { ...routesFor(55, "to_review"), [DECISION(55)]: {} });

    const card = await article("Offre 55");
    expect(within(card).getByText(fr["offerLink.mark"])).toBeTruthy();
    expect(selectedRow()).toBe("55");
    await waitFor(() => expect(scrolled).toContain("55"));
    expect(calls.filter((call) => call.method !== "GET")).toEqual([]);
    expect(localStorage.getItem("applai.contract")).toBe("internship");
    localStorage.removeItem("applai.contract");
  });

  it("keeps the next offer selected once the asked one, past the first page, is decided", async () => {
    open("/?offer=55", { ...routesFor(55, "to_review"), [DECISION(55)]: {} });
    await article("Offre 55");

    fireEvent.keyDown(document, { key: "ArrowRight" });

    await article("Offre 56");
    expect(screen.queryByText(fr["offerLink.mark"])).toBeNull();
  });

  it("shows an offer kept for later in Later, marked", async () => {
    const kept = aCard({ id: 12, title: "Data engineer", state: "later" });
    open("/?offer=12", routesFor(12, "later", { to_review: [aCard()], later: [kept] }));

    expect(within(await article("Data engineer")).getByText(fr["offerLink.mark"])).toBeTruthy();
    expect(screen.getByRole("tab", { selected: true }).textContent).toContain("Plus tard");
    await waitFor(() => expect(scrolled).toContain("offer-12"));
    expect(window.location.search).toBe("");
  });

  const gone = ["accepted", "declined", "set_aside", "closed", "not_triaged"] as const;
  it.each(gone.flatMap((place) => [["fr", fr, place] as const, ["en", en, place] as const]))(
    "says in %s why an offer no longer waits (%#), and shows the usual list",
    async (language, words, place) => {
      localStorage.setItem("applai.language", language);
      open("/?offer=12", routesFor(12, place, { to_review: [aCard()] }));

      expect(await screen.findByText(words[`offerLink.${place}`])).toBeTruthy();
      expect(await article("Ingénieur logiciel")).toBeTruthy();
      expect(screen.queryByText(words["offerLink.mark"])).toBeNull();
      expect(window.location.search).toBe("");
      localStorage.removeItem("applai.language");
    },
  );

  it.each(["99", "abc", "", "-1", "1.5", "99999999999999999999"])(
    "opens as usual and says offer « %s » was not found",
    async (id) => {
      const calls = open(`/?offer=${id}`, reviewRoutes({ to_review: [aCard()] }));

      expect(await screen.findByText(fr["offerLink.unknown"])).toBeTruthy();
      expect(await article("Ingénieur logiciel")).toBeTruthy();
      expect(calls.filter((call) => call.path.endsWith("/place")).length).toBe(id === "99" ? 1 : 0);
    },
  );

  it("is dropped from the address once shown: a reload, a tab or a page back open the usual list", async () => {
    open("/?offer=55&x=1", routesFor(55, "to_review"));
    await article("Offre 55");
    expect(window.location.search).toBe("?x=1");

    tab("later", 0);
    tab("to_review", 60);
    await article("Offre 1");
    expect(screen.queryByText(fr["offerLink.mark"])).toBeNull();

    nav(fr["nav.applications"]);
    nav(fr["nav.review"]);
    await article("Offre 1");
    cleanup(); // a reload
    render(<App />);
    await article("Offre 1");
    expect(screen.queryByText(fr["offerLink.mark"])).toBeNull();
  });

  it("keeps the mark when the cards load again, without asking where the offer stands", async () => {
    const calls = open("/?offer=12", {
      ...routesFor(12, "to_review", { to_review: [aCard({ id: 12, can_reread: true })] }),
      "POST /api/offers/12/reread": {},
    });
    await article("Ingénieur logiciel");
    const loads = () => calls.filter((call) => call.path === "/api/review").length;
    const before = loads();

    fireEvent.click(screen.getByRole("button", { name: fr["card.reread"] }));

    await waitFor(() => expect(loads()).toBeGreaterThan(before));
    expect(screen.getByText(fr["offerLink.mark"])).toBeTruthy();
    expect(calls.filter((call) => call.path.endsWith("/place")).length).toBe(1);
  });

  it("drops the mark when another contract type is chosen", async () => {
    open("/?offer=12", routesFor(12, "to_review", { to_review: [aCard({ id: 12 })] }));
    await article("Ingénieur logiciel");

    fireEvent.click(screen.getByRole("button", { name: new RegExp(`^${fr["review.contract.label"]}`) }));
    fireEvent.click(screen.getByRole("menuitemradio", { name: new RegExp(`^${fr["contract.internship"]}`) }));

    expect(screen.queryByRole("article")).toBeNull();
    localStorage.removeItem("applai.contract");
  });

  it("drops why the offer does not show once another tab is opened", async () => {
    open("/?offer=12", routesFor(12, "declined", { to_review: [aCard()] }));
    await screen.findByText(fr["offerLink.declined"]);

    tab("later", 0);

    expect(screen.queryByText(fr["offerLink.declined"])).toBeNull();
  });

  it.each([REVIEW("to_review"), REVIEW_COUNTS, PLACE(55)])(
    "shows the usual error when %s fails, and a retry still opens the card",
    async (failing) => {
      const routes: Record<string, unknown> = routesFor(55, "to_review");
      const working = routes[failing];
      routes[failing] = () => new Response("down", { status: 500 });
      open("/?offer=55", routes);

      expect(await screen.findByText(fr["review.error"])).toBeTruthy();
      expect(window.location.search).toBe("?offer=55");
      expect(screen.queryByText(fr["offerLink.unknown"])).toBeNull();

      routes[failing] = working;
      nav(fr["nav.applications"]);
      nav(fr["nav.review"]);
      expect(within(await article("Offre 55")).getByText(fr["offerLink.mark"])).toBeTruthy();
      expect(screen.queryByText(fr["review.error"])).toBeNull();
    },
  );

  it("opens the card kept for later when its tab is clicked again after its cards did not load", async () => {
    const kept = aCard({ id: 12, title: "Data engineer", state: "later" });
    const routes: Record<string, unknown> = routesFor(12, "later", { to_review: [aCard()], later: [kept] });
    routes[REVIEW("later")] = () => new Response("down", { status: 500 });
    open("/?offer=12", routes);
    expect(await screen.findByText(fr["review.error"])).toBeTruthy();

    routes[REVIEW("later")] = [kept];
    tab("later", 1);

    expect(within(await article("Data engineer")).getByText(fr["offerLink.mark"])).toBeTruthy();
  });
});
