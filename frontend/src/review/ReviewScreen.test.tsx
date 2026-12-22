import { existsSync, readFileSync } from "node:fs";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { Decisions } from "../shared/ReviewCard";
import { DECISION, REVIEW, aCard, aScan, fakeApi, reviewRoutes } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";
import { SettingsProvider } from "../shared/lib/settings";

const indexCss = readFileSync(existsSync("src/index.css") ? "src/index.css" : "frontend/src/index.css", "utf8");

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const fill = (template: string, values: Record<string, string | number>) =>
  template.replace(/\{(\w+)\}/g, (_, name: string) => String(values[name]));

const bob = aCard({ id: 2, title: "Développeuse web", company: "Globex Studio", logo: null, score: 74 });

/** The screen with its offers as rows; the first one opened unless told not to. */
async function openScreen(
  routes: Record<string, unknown> = reviewRoutes({ to_review: [aCard(), bob] }),
  opened = true,
) {
  const calls = fakeApi({ ...routes, ...Object.fromEntries([1, 2, 3, 4].map((id) => [DECISION(id), {}])),
    "POST /api/scan": {},
  });
  render(<App />);
  await waitFor(() => expect(rows().length).toBeGreaterThan(0));
  if (opened) fireEvent.click(screen.getByRole("button", { name: /Ingénieur logiciel|Offre 1(?!\d)/ }));
  return calls;
}

const manyOffers = (n: number) =>
  Array.from({ length: n }, (_, index) =>
    aCard({ id: index + 1, title: `Offre ${index + 1}`, company: `Société ${index + 1}`, logo: null }),
  );
const rows = () => Array.from(document.querySelectorAll<HTMLElement>("[data-row-id]"));
const rowOf = (title: RegExp | string) => screen.getByRole("button", { name: title });
const menuName = (label: string) => new RegExp(`^${label} \\(`);
const selectedRow = () => rows().filter((row) => row.getAttribute("aria-current") === "true");

function decisions(calls: { method: string; path: string; body: unknown }[]) {
  return calls.filter((call) => call.path.endsWith("/decision")).map((c) => [c.path, c.body]);
}

describe("the scroll", () => {
  it("puts the top of the card back on screen when « Pas intéressé » opens in the Later view", async () => {
    const scrolls: [string, unknown][] = [];
    Element.prototype.scrollIntoView = function (this: Element, options?: unknown) {
      scrolls.push([this.id, options]);
    };
    try {
      fakeApi(reviewRoutes({ to_review: [], later: [{ ...bob, state: "later" }] }));
      render(<App />);
      fireEvent.click(await screen.findByRole("tab", { name: fill(fr["review.tab.later"], { n: 1 }) }));
      scrolls.length = 0;
      fireEvent.click(screen.getByRole("button", { name: fr["card.notInterested"] }));
      expect(scrolls).toEqual([["offer-2", { block: "start" }]]);
    } finally {
      delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
    }
  });

  it("shows each offer's card from its top in the panel: a new offer or the decline panel is a fresh scroll", async () => {
    await openScreen(reviewRoutes({ to_review: [aCard(), bob] }), false);
    const body = () => screen.getByRole("heading", { name: "Ingénieur logiciel" }).closest(".overflow-y-auto");
    const before = body();
    expect(before).toBeTruthy();

    fireEvent.keyDown(document, { key: "ArrowLeft" });
    expect(body()).not.toBe(before);
    fireEvent.keyDown(document, { key: "Escape" });
    fireEvent.click(rowOf(/Développeuse web/));

    expect(screen.getByRole("heading", { name: "Développeuse web" }).closest(".overflow-y-auto")).not.toBe(before);
  });
});

describe("a card", () => {
  it.each([
    ["fr", fr, "une alerte WTTJ"],
    ["en", en, "a WTTJ alert"],
  ] as const)("shows every field of the result, in %s", async (language, words, source) => {
    if (language === "en") localStorage.setItem("applai.language", "en"); // as chosen on Réglages
    await openScreen();
    const card = within(screen.getByRole("article", { name: /Ingénieur logiciel/ }));
    const lineOf = (text: string) => card.getByText(text).closest("li")?.textContent;

    expect(card.getByText("Acme Robotics")).toBeTruthy();
    expect(card.getByText(fill(words["card.score"], { n: 87 }))).toBeTruthy();
    for (const tag of ["Paris 11e", "Hybride", "CDI", "3 ans et plus"]) {
      expect(card.getByText(tag)).toBeTruthy();
    }
    expect(card.queryByText("Non indiqué")).toBeNull();
    expect(card.getByText("Acme Robotics fabrique des robots de cuisine.")).toBeTruthy();
    expect(card.getByText(words["card.about"])).toBeTruthy();
    expect(card.getByText(words["card.mission"])).toBeTruthy();
    expect(card.getByText("Écrire le service de commandes")).toBeTruthy();
    expect(lineOf("Le poste est en Python")).toMatch(/^\+/);
    expect(lineOf("Le salaire n’est pas indiqué")).toMatch(/^−/);
    expect(lineOf("L’équipe compte trois personnes")).toMatch(/^\?/);
    const seen = card.getByText(fill(words["card.seen"], { source }));
    expect(seen.parentElement!.querySelector('[data-logo="alert_wttj"]')).toBeTruthy();
    const original = card.getByRole("link", { name: words["card.original"] });
    expect(original.getAttribute("href")).toBe("https://jobs.example.org/acme/ingenieur-logiciel");
    expect(card.getByRole("img", { hidden: true }).getAttribute("src")).toBe(
      "/api/logos/acme-robotics.png",
    );
    for (const key of ["card.interested", "card.notInterested", "card.later"] as const) {
      expect(card.getByRole("button", { name: words[key] })).toBeTruthy();
    }
  });

  it("shows the company's initials when it has no logo, or its logo fails", async () => {
    await openScreen();
    expect(within(rowOf(/Développeuse web/)).getByText("GS")).toBeTruthy();

    const first = within(screen.getByRole("article", { name: /Ingénieur logiciel/ }));
    fireEvent.error(first.getByRole("img", { hidden: true }));

    expect(first.getByText("AR")).toBeTruthy();
    expect(first.queryByRole("img", { hidden: true })).toBeNull();
  });

  it("shows the raw source when it has no readable name", async () => {
    await openScreen(reviewRoutes({ to_review: [aCard({ source: "alert_unheard_of" })] }));
    expect(screen.getByText(fill(fr["card.seen"], { source: "alert_unheard_of" }))).toBeTruthy();
  });

  it("says when the offer's full text was not read, only its alert", async () => {
    await openScreen(reviewRoutes({ to_review: [aCard(), aCard({ id: 2, title: "Data engineer", full_text_read: false })] }));
    expect(screen.queryByText(fr["card.fullTextNotRead"])).toBeNull();
    fireEvent.click(rowOf(/Data engineer/));
    expect(screen.getAllByText(fr["card.fullTextNotRead"])).toHaveLength(1);
  });

  it("offers to read again only an offer that can be, then shows it is pending and why it failed", async () => {
    let cards = [aCard({ can_reread: true, full_text_read: false }), bob];
    const routes = { ...reviewRoutes(), [REVIEW("to_review")]: () => cards, "POST /api/offers/1/reread": {} };
    const calls = await openScreen(routes, false);
    fireEvent.click(rowOf(/Développeuse web/));
    expect(screen.queryByRole("button", { name: fr["card.reread"] })).toBeNull();
    fireEvent.click(rowOf(/Ingénieur logiciel/));

    cards = [aCard({ rereading: true, full_text_read: false }), bob];
    fireEvent.click(screen.getByRole("button", { name: fr["card.reread"] }));

    expect((await screen.findByRole("status")).textContent).toBe(fr["card.rereading"]);
    expect(calls.some((call) => call.method === "POST" && call.path === "/api/offers/1/reread")).toBe(true);
    expect(screen.queryByRole("button", { name: fr["card.reread"] })).toBeNull();
  });

  it("words a LinkedIn code of the last failed read in French", async () => {
    await openScreen(reviewRoutes({ to_review: [aCard({ can_reread: true, reread_error: "linkedin_stopped" })] }));

    expect(screen.getByRole("alert").textContent).toBe(
      fill(fr["card.rereadError"], { reason: fr["message.linkedin_stopped"] }),
    );
  });

  it("says why the last read failed, and that the extension is not connected when refused", async () => {
    const failed = aCard({ can_reread: true, reread_error: "the page answered HTTP 404" });
    await openScreen(reviewRoutes({ to_review: [failed] }));
    expect(screen.getByRole("alert").textContent).toBe(
      fill(fr["card.rereadError"], { reason: "the page answered HTTP 404" }),
    );

    fireEvent.click(screen.getByRole("button", { name: fr["card.reread"] })); // no route: refused

    await waitFor(() => expect(screen.getAllByRole("alert")).toHaveLength(2));
    expect(screen.getByText(fr["card.rereadRefused"])).toBeTruthy();
  });

  it("puts Pour over the whole width and Contre under it, and nothing is wider than the screen", async () => {
    await openScreen();
    const pour = screen.getAllByText(fr["card.pros"])[0]!.closest("section")!;
    const contre = screen.getAllByText(fr["card.cons"])[0]!.closest("section")!;

    expect(pour.parentElement).toBe(contre.parentElement);
    expect(pour.parentElement?.className).toMatch(/\bflex-col\b/);
    expect(pour.compareDocumentPosition(contre) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByRole("main").className).toMatch(/\bmin-w-0\b|\boverflow-x-clip\b/);
  });

  it("shows the key facts in a fixed order, each with its icon, whatever order they come in", async () => {
    const tags = {
      salary: { text: "45 000 € par an", verdict: "+" as const },
      contract: { text: "CDI", verdict: "+" as const },
      location: { text: "Lyon", verdict: "+" as const },
      experience: { text: "2 ans", verdict: "+" as const },
      work_mode: { text: "Hybride", verdict: "?" as const },
    };
    await openScreen(reviewRoutes({ to_review: [aCard({ tags }), bob] }), false);
    const facts = Array.from(screen.getByRole("article").querySelectorAll("[data-tag]"));

    expect(facts.map((fact) => fact.getAttribute("data-tag"))).toEqual(["location", "work_mode", "contract", "experience", "salary"]);
    expect(facts.map((fact) => fact.textContent)).toEqual([
      `Lyon${fr["card.fact.plus"]}`,
      `Hybride${fr["card.fact.unknown"]}`,
      `CDI${fr["card.fact.plus"]}`,
      `2 ans${fr["card.fact.plus"]}`,
      `45 000 € par an${fr["card.fact.plus"]}`,
    ]);
    for (const fact of facts) expect(fact.querySelector("svg[aria-hidden]")).toBeTruthy();
    expect(facts[0]!.className).toMatch(/\bbg-plus-bg\b/);
    expect(facts[1]!.className).toMatch(/\bbg-raised\b/);
  });

  it("leaves out a key fact the offer does not give", async () => {
    const tags = {
      location: { text: "Lyon", verdict: "+" as const },
      contract: { text: "Non précisé (temps plein)", verdict: "?" as const },
      experience: { text: "Non précisée", verdict: "?" as const },
      salary: { text: "Non indiqué", verdict: "?" as const },
      work_mode: { text: "Télétravail", verdict: "−" as const },
    };
    await openScreen(reviewRoutes({ to_review: [aCard({ tags }), bob] }), false);
    const facts = Array.from(screen.getByRole("article").querySelectorAll("[data-tag]"));

    expect(facts.map((fact) => fact.getAttribute("data-tag"))).toEqual(["location", "work_mode"]);
    expect(facts[1]!.className).toMatch(/\bbg-minus-bg\b/);
  });

  it("shows no line for a key fact served as null, and each pro's text with or without its topic", async () => {
    const tags = {
      location: { text: "Lyon", verdict: "+" as const },
      work_mode: null,
      contract: { text: "CDI", verdict: "+" as const },
      experience: null,
      salary: null,
    };
    const pros = [{ text: "Pipelines en Python", topic: "job" as const }, { text: "Carte d’avant les thèmes" }];
    await openScreen(reviewRoutes({ to_review: [aCard({ tags, pros }), bob] }), false);
    const article = screen.getByRole("article");
    const facts = Array.from(article.querySelectorAll("[data-tag]"));
    const pour = within(article).getByText(fr["card.pros"]).closest("section")!;

    expect(facts.map((fact) => fact.getAttribute("data-tag"))).toEqual(["location", "contract"]);
    expect(within(pour).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "+Pipelines en Python",
      "+Carte d’avant les thèmes",
    ]);
  });

  it("sorts Pour and Contre by topic, each point with its topic's icon", async () => {
    const pros = [
      { text: "Démarrage en janvier", topic: "start" as const },
      { text: "Python et revue de code", topic: "job" as const },
      { text: "Cinq ans de Python", topic: "profile" as const },
      { text: "Paris", topic: "place" as const },
      { text: "Prime annuelle", topic: "terms" as const },
    ];
    const cons = [
      { text: "Équipe d’une personne", verdict: "?" as const, topic: "profile" as const },
      { text: "Astreintes", verdict: "−" as const, topic: "job" as const },
      { text: "Déplacements", verdict: "−" as const, topic: "place" as const },
    ];
    await openScreen(reviewRoutes({ to_review: [aCard({ pros, cons }), bob] }), false);
    const article = within(screen.getByRole("article"));
    const pour = article.getByText(fr["card.pros"]).closest("section")!;
    const contre = article.getByText(fr["card.cons"]).closest("section")!;
    const topics = (section: HTMLElement) => within(section).getAllByRole("listitem").map((item) => item.getAttribute("data-topic"));

    expect(within(pour).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "+Python et revue de code",
      "+Paris",
      "+Prime annuelle",
      "+Cinq ans de Python",
      "+Démarrage en janvier",
    ]);
    expect(topics(pour)).toEqual(["job", "place", "terms", "profile", "start"]);
    expect(within(contre).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "−Astreintes",
      "−Déplacements",
      "?Équipe d’une personne",
    ]);
    expect(topics(contre)).toEqual(["job", "place", "profile"]);
    for (const item of [...within(pour).getAllByRole("listitem"), ...within(contre).getAllByRole("listitem")]) {
      expect(item.querySelector("svg[aria-hidden]")).toBeTruthy();
    }
    const icons = within(pour).getAllByRole("listitem").map((item) => item.querySelector("svg")!.innerHTML);
    expect(new Set(icons).size).toBe(5);
  });

  it("shows the points of a card without topics in their order, without icons", async () => {
    const pros = [{ text: "Zèbre" }, { text: "Abeille" }];
    const cons = [
      { text: "Yack", verdict: "−" as const },
      { text: "Chat", verdict: "?" as const },
    ];
    await openScreen(reviewRoutes({ to_review: [aCard({ pros, cons }), bob] }), false);
    const article = within(screen.getByRole("article"));
    const items = [
      ...within(article.getByText(fr["card.pros"]).closest("section")!).getAllByRole("listitem"),
      ...within(article.getByText(fr["card.cons"]).closest("section")!).getAllByRole("listitem"),
    ];

    expect(items.map((item) => item.textContent)).toEqual(["+Zèbre", "+Abeille", "−Yack", "?Chat"]);
    for (const item of items) {
      expect(item.querySelector("svg")).toBeNull();
      expect(item.hasAttribute("data-topic")).toBe(false);
    }
  });

  it("keeps the points of a card without topics after the ones with a topic", async () => {
    const pros = [{ text: "Ancien" }, { text: "Récent", topic: "start" as const }];
    await openScreen(reviewRoutes({ to_review: [aCard({ pros }), bob] }), false);
    const pour = within(screen.getByRole("article")).getByText(fr["card.pros"]).closest("section")!;

    expect(within(pour).getAllByRole("listitem").map((item) => item.textContent)).toEqual(["+Récent", "+Ancien"]);
  });

  it("keeps the decision buttons at the bottom of the panel, outside the part of the card that scrolls", async () => {
    await openScreen();
    const panel = screen.getByRole("article", { name: /Ingénieur logiciel/ });
    const scrolling = panel.querySelector(".overflow-y-auto");

    expect(panel.className).toMatch(/\bmax-h-/);
    expect(scrolling?.contains(screen.getByRole("heading", { name: "Ingénieur logiciel" }))).toBe(true);
    expect(scrolling?.contains(screen.getByText(fr["card.about"]))).toBe(true);
    for (const key of ["card.interested", "card.notInterested", "card.later", "card.alreadyApplied"] as const) {
      const button = within(panel).getByRole("button", { name: fr[key] });
      expect(scrolling?.contains(button)).toBe(false);
    }
  });

  it("gives the card's decision buttons cursor: pointer and a hover class", async () => {
    await openScreen();
    const card = within(screen.getByRole("article", { name: /Ingénieur logiciel/ }));

    for (const key of ["card.notInterested", "card.later", "card.interested"] as const) {
      const button = card.getByRole("button", { name: fr[key] });
      expect(button.className).toMatch(/\bcursor-pointer\b/);
      expect(button.className).toMatch(/\bhover:/);
    }
    expect(indexCss).toMatch(/button:not\(:disabled\)[\s\S]*cursor:\s*pointer/);
    expect(indexCss).toMatch(/button:disabled[\s\S]*cursor:\s*not-allowed/);
  });
});

describe("the list of offers", () => {
  it("selects the first row and shows its card in the panel, and opening an offer does not move the list", async () => {
    const more = manyOffers(18).map((card) => ({ ...card, id: card.id + 10, title: `Autre ${card.id}` }));
    await openScreen(reviewRoutes({ to_review: [aCard(), bob, ...more] }), false);
    const titles = () => rows().map((row) => row.textContent);
    const before = titles();

    expect(rows()).toHaveLength(20);
    expect(selectedRow()).toEqual([rowOf(/Ingénieur logiciel/)]);
    expect(within(screen.getByRole("article")).getByRole("heading", { name: "Ingénieur logiciel" })).toBeTruthy();

    fireEvent.click(rowOf(/Développeuse web/));

    expect(titles()).toEqual(before);
    expect(selectedRow()).toEqual([rowOf(/Développeuse web/)]);
    expect(screen.getAllByRole("article")).toHaveLength(1);
    expect(screen.getByRole("heading", { name: "Développeuse web" })).toBeTruthy();
  });

  it("on a narrow window, opens the offer right under its row and scrolls that row to the top", async () => {
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: false,
      media: query,
      addEventListener: () => {},
      removeEventListener: () => {},
    }));
    const scrolled: (string | null)[] = [];
    Element.prototype.scrollIntoView = function (this: Element) {
      scrolled.push(this.getAttribute("data-row-id"));
    };
    try {
      await openScreen(reviewRoutes({ to_review: [aCard(), bob, ...manyOffers(4).map((c) => ({ ...c, id: c.id + 10 }))] }), false);
      scrolled.length = 0;

      fireEvent.click(rowOf(/Développeuse web/));

      const card = screen.getByRole("article", { name: /Développeuse web/ });
      expect(screen.getAllByRole("article")).toHaveLength(1);
      expect(rowOf(/Développeuse web/).closest("li")?.contains(card)).toBe(true);
      expect(scrolled).toEqual(["2"]);
    } finally {
      delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
    }
  });

  it("lets the page take its wide width while To review shows rows and a panel", async () => {
    await openScreen(reviewRoutes({ to_review: [aCard(), bob] }), false);

    expect(document.querySelector("[data-wide]")?.className).toMatch(/\bmax-w-350\b/);
    expect(screen.getByRole("main").className).toMatch(/has-\[\[data-wide\]\]:max-w-350/);
    fireEvent.click(screen.getByRole("tab", { name: fill(fr["review.tab.later"], { n: 0 }) }));
    expect(document.querySelector("[data-wide]")).toBeNull();
  });

  it("shows the score as its number alone, in a pill coloured from blue for the best to grey for the lowest", async () => {
    const offers = [
      aCard({ id: 1, title: "Excellente", company: "Acme", logo: null, score: 75 }),
      aCard({ id: 2, title: "Bonne", company: "Globex", logo: null, score: 74 }),
      aCard({ id: 3, title: "Moyenne", company: "Initech", logo: null, score: 55 }),
      aCard({ id: 4, title: "Faible", company: "Umbrella", logo: null, score: 54 }),
    ];
    await openScreen(reviewRoutes({ to_review: offers }), false);
    const pill = (title: RegExp) => rowOf(title).querySelector<HTMLElement>("[data-score]")!;

    expect(pill(/Excellente/).className).toMatch(/\bbg-primary\b/);
    expect(pill(/Bonne/).className).toMatch(/bg-\[#188038\]/);
    expect(pill(/Moyenne/).className).toMatch(/bg-\[#B06000\]/);
    expect(pill(/Faible/).className).toMatch(/bg-\[#5F6368\]/);
    expect(pill(/Excellente/).querySelector("[aria-hidden]")?.textContent).toBe("75");
    expect(within(pill(/Excellente/)).getByText(fill(fr["card.score"], { n: 75 }))).toBeTruthy();
    expect(within(screen.getByRole("article")).getByText(fill(fr["card.score"], { n: 75 }))).toBeTruthy();
  });

  it("folds the offer's text behind a « Lire l’offre » button with a chevron, not the browser's triangle", async () => {
    await openScreen(reviewRoutes({ to_review: [aCard(), bob] }), false);
    const summary = within(screen.getByRole("article")).getByText(fr["card.readOffer"]).closest("summary")!;

    expect(summary.className).toMatch(/\blist-none\b/);
    expect(summary.querySelector("svg")).toBeTruthy();
  });

  it("shows Pour and Contre before the offer's text, which stays folded under « Lire l’offre »", async () => {
    await openScreen(reviewRoutes({ to_review: [aCard(), bob] }), false);
    const card = screen.getByRole("article");
    const pros = within(card).getByText(fr["card.pros"]);
    const folded = within(card).getByText(fr["card.readOffer"]).closest("details");

    expect(folded?.open).toBe(false);
    expect(folded?.contains(within(card).getByText("Acme Robotics fabrique des robots de cuisine."))).toBe(true);
    expect(folded?.contains(within(card).getByText("Écrire le service de commandes"))).toBe(true);
    expect(pros.compareDocumentPosition(folded!) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it("puts the rows in a column at the left of the panel", async () => {
    await openScreen(reviewRoutes({ to_review: [aCard(), bob] }), false);

    const list = rows()[0]!.closest("ul")!;
    const panel = screen.getByRole("article");
    expect(list.contains(panel)).toBe(false);
    expect(list.parentElement).toBe(panel.parentElement);
    expect(panel.parentElement?.className).toMatch(/\bflex\b/);
  });

  it("shows every offer as a row with its logo, title, company, score and contract", async () => {
    const more = manyOffers(18).map((card) => ({ ...card, id: card.id + 10, title: `Autre ${card.id}` }));
    await openScreen(reviewRoutes({ to_review: [aCard(), bob, ...more] }), false);

    expect(rows()).toHaveLength(20);
    const row = within(rowOf(/Ingénieur logiciel/));
    for (const text of ["Ingénieur logiciel", "Acme Robotics", fill(fr["card.score"], { n: 87 }), "CDI"]) {
      expect(row.getByText(text)).toBeTruthy();
    }
    for (const text of ["Paris 11e", "Hybride"]) expect(row.queryByText(text)).toBeNull();
    expect(row.getByRole("img", { hidden: true }).getAttribute("src")).toBe("/api/logos/acme-robotics.png");
    expect(within(rowOf(/Développeuse web/)).getByText("GS")).toBeTruthy();
  });

  it.each([
    ["permanent", "fr", "CDI"],
    ["fixed_term", "fr", "CDD"],
    ["internship", "fr", "Stage"],
    ["apprenticeship", "fr", "Alternance"],
    ["permanent", "en", "Permanent"],
    ["fixed_term", "en", "Fixed-term"],
    ["internship", "en", "Internship"],
    ["apprenticeship", "en", "Apprenticeship"],
  ] as const)("words the %s contract of a row in %s as %s", async (contractType, language, word) => {
    if (language === "en") localStorage.setItem("applai.language", "en");
    await openScreen(reviewRoutes({ to_review: [aCard({ contract_type: contractType }), bob] }), false);

    expect(within(rowOf(/Ingénieur logiciel/)).getByText(word)).toBeTruthy();
  });

  it("shows no contract on the row of an offer with no contract type", async () => {
    await openScreen(reviewRoutes({ to_review: [aCard({ contract_type: null }), bob] }), false);

    const row = within(rowOf(/Ingénieur logiciel/));
    for (const word of ["CDI", "CDD", "Stage", "Alternance"]) expect(row.queryByText(word)).toBeNull();
    expect(row.getByText("Acme Robotics")).toBeTruthy();
  });

  it("shows the company above the title, and the site logo, the offer's age and the contract type under it", async () => {
    vi.spyOn(Date, "now").mockReturnValue(new Date("2026-11-25T11:00:00Z").getTime());
    await openScreen(
      reviewRoutes({
        to_review: [
          aCard({ source: "alert_wttj", seen_at: "2026-11-22T09:00:00Z" }),
          aCard({
            id: 2,
            title: "Développeuse web",
            company: "Globex Studio",
            source: null,
            contract_type: null,
            seen_at: "2026-11-25T09:00:00Z",
          }),
        ],
      }),
      false,
    );

    const first = rowOf(/Ingénieur logiciel/);
    const lines = (row: HTMLElement) => Array.from(row.querySelectorAll<HTMLElement>("[data-line]"));
    const [companyLine, titleLine, metaLine] = lines(first) as [HTMLElement, HTMLElement, HTMLElement];
    expect(within(companyLine).getByText("Acme Robotics")).toBeTruthy();
    expect(within(titleLine).getByText("Ingénieur logiciel")).toBeTruthy();
    expect(metaLine.querySelector('[data-logo="alert_wttj"]')).toBeTruthy();
    expect(within(metaLine).getByText("il y a 3 j")).toBeTruthy();
    expect(within(metaLine).getByText("CDI")).toBeTruthy();
    expect(metaLine.textContent).not.toContain("·");

    const secondMeta = lines(rowOf(/Développeuse web/))[2]!;
    expect(secondMeta.querySelector("[data-logo]")).toBeNull();
    expect(within(secondMeta).getByText("il y a 2 h")).toBeTruthy();
  });

  it.each([
    ["2026-11-25T10:59:40Z", "fr", "il y a moins d’1 min"],
    ["2026-11-25T10:45:00Z", "fr", "il y a 15 min"],
    ["2026-11-25T08:00:00Z", "fr", "il y a 3 h"],
    ["2026-11-22T09:00:00Z", "fr", "il y a 3 j"],
    ["2026-10-10T09:00:00Z", "fr", "il y a 1 mois"],
    ["2025-11-20T09:00:00Z", "fr", "il y a 1 an"],
    ["2024-11-20T09:00:00Z", "fr", "il y a 2 ans"],
    ["2026-11-22T09:00:00Z", "en", "3 d ago"],
  ] as const)("formats %s in %s as %s", async (seenAt, language, expected) => {
    vi.spyOn(Date, "now").mockReturnValue(new Date("2026-11-25T11:00:00Z").getTime());
    if (language === "en") localStorage.setItem("applai.language", "en");
    await openScreen(reviewRoutes({ to_review: [aCard({ seen_at: seenAt }), bob] }), false);

    expect(within(rowOf(/Ingénieur logiciel/)).getByText(expected)).toBeTruthy();
  });

  it("sorts by newest date by default and switches to score first when Score is chosen in the sort menu", async () => {
    const olderBest = aCard({ id: 1, title: "Ingénieur logiciel", score: 92, seen_at: "2026-11-20T09:00:00Z" });
    const newerLower = aCard({ id: 2, title: "Développeuse web", score: 65, seen_at: "2026-11-24T12:00:00Z" });
    const middle = aCard({ id: 3, title: "Data engineer", score: 80, seen_at: "2026-11-22T15:00:00Z" });
    await openScreen(reviewRoutes({ to_review: [olderBest, middle, newerLower] }), false);

    const sortMenu = () => screen.getByRole("button", { name: menuName(fr["review.sort.label"]) });
    const byNewest = [
      expect.stringContaining("Développeuse web"),
      expect.stringContaining("Data engineer"),
      expect.stringContaining("Ingénieur logiciel"),
    ];
    const byScore = [
      expect.stringContaining("Ingénieur logiciel"),
      expect.stringContaining("Data engineer"),
      expect.stringContaining("Développeuse web"),
    ];
    expect(sortMenu().textContent).toBe(fr["review.sort.date"]);
    expect(rows().map((row) => row.textContent)).toEqual(byNewest);
    fireEvent.click(sortMenu());
    expect(screen.getAllByRole("menuitemradio").map((item) => item.textContent)).toEqual([
      fr["review.sort.date"],
      fr["review.sort.score"],
    ]);

    fireEvent.click(screen.getByRole("menuitemradio", { name: fr["review.sort.score"] }));

    expect(screen.queryByRole("menu")).toBeNull();
    expect(sortMenu().textContent).toBe(fr["review.sort.score"]);
    expect(rows().map((row) => row.textContent)).toEqual(byScore);

    fireEvent.click(sortMenu());
    fireEvent.click(screen.getByRole("menuitemradio", { name: fr["review.sort.date"] }));
    expect(rows().map((row) => row.textContent)).toEqual(byNewest);

    fireEvent.click(screen.getByRole("tab", { name: fill(fr["review.tab.screened_out"], { n: 0 }) }));
    expect(screen.queryByRole("button", { name: menuName(fr["review.sort.label"]) })).toBeNull();
  });

  it("opens the next offer in date order when deciding while sorted by date, and labels the sort in English", async () => {
    localStorage.setItem("applai.language", "en");
    const olderBest = aCard({ id: 1, title: "Ingénieur logiciel", score: 92, seen_at: "2026-11-20T09:00:00Z" });
    const newerLower = aCard({ id: 2, title: "Développeuse web", score: 65, seen_at: "2026-11-24T12:00:00Z" });
    const middle = aCard({ id: 3, title: "Data engineer", score: 80, seen_at: "2026-11-22T15:00:00Z" });
    await openScreen(reviewRoutes({ to_review: [olderBest, middle, newerLower] }), false);

    fireEvent.click(screen.getByRole("button", { name: menuName(en["review.sort.label"]) }));
    fireEvent.click(screen.getByRole("menuitemradio", { name: en["review.sort.date"] }));
    fireEvent.click(rowOf(/Développeuse web/));
    fireEvent.click(within(screen.getByRole("article")).getByRole("button", { name: en["card.later"] }));

    await waitFor(() => expect(screen.getByRole("heading", { name: "Data engineer" })).toBeTruthy());
  });
  it("selects the next and the previous offer with ↓ and ↑, stops at both ends, and does not decide", async () => {
    const calls = await openScreen(reviewRoutes({ to_review: manyOffers(3) }), false);
    const shown = () => screen.getByRole("article").getAttribute("aria-labelledby");

    fireEvent.keyDown(document, { key: "ArrowUp" });
    expect(shown()).toBe("offer-1-title");
    fireEvent.keyDown(document, { key: "ArrowDown" });
    expect(shown()).toBe("offer-2-title");
    expect(selectedRow()).toEqual([rowOf(/Offre 2/)]);
    fireEvent.keyDown(document, { key: "ArrowDown" });
    fireEvent.keyDown(document, { key: "ArrowDown" });
    expect(shown()).toBe("offer-3-title");
    fireEvent.keyDown(document, { key: "ArrowUp" });
    expect(shown()).toBe("offer-2-title");
    expect(screen.getByRole("heading", { name: "Offre 2" })).toBeTruthy();

    expect(rows()).toHaveLength(3);
    expect(decisions(calls)).toEqual([]);
  });

  it("does not select a row when ↑ ↓ are typed in the note of the decline panel", async () => {
    await openScreen(reviewRoutes({ to_review: manyOffers(2) }), false);
    fireEvent.keyDown(document, { key: "ArrowLeft" });

    fireEvent.keyDown(screen.getByLabelText(fr["decline.note"]), { key: "ArrowDown" });

    expect(screen.getByText(fr["decline.title"])).toBeTruthy();
    expect(selectedRow()).toEqual([rowOf(/Offre 1/)]);
  });

  it("has no collapse button, and Escape closes nothing", async () => {
    await openScreen(reviewRoutes({ to_review: [aCard(), bob] }), false);

    fireEvent.keyDown(document, { key: "Escape" });

    expect(screen.queryByRole("button", { name: /Réduire/ })).toBeNull();
    expect(screen.getByRole("heading", { name: "Ingénieur logiciel" })).toBeTruthy();
    expect(selectedRow()).toHaveLength(1);
  });

  it("keeps the Later and Screened-out tabs as they were: cards, no rows, no panel", async () => {
    const parked = [aCard({ id: 3, title: "Plombier", state: "later" }), { ...bob, state: "later" }];
    await openScreen(reviewRoutes({ to_review: [aCard()], later: parked }), false);
    fireEvent.click(screen.getByRole("tab", { name: fill(fr["review.tab.later"], { n: 2 }) }));

    expect(rows()).toHaveLength(0);
    expect(screen.getAllByRole("article")).toHaveLength(2);
    expect(screen.getByRole("heading", { name: "Plombier" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Développeuse web" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Réduire/ })).toBeNull();
  });

  it("removes the row of a decision and shows the next offer", async () => {
    const calls = await openScreen(reviewRoutes({ to_review: manyOffers(3) }), false);
    expect(rows()).toHaveLength(3);
    fireEvent.click(rowOf(/Offre 2/));

    fireEvent.click(within(screen.getByRole("article")).getByRole("button", { name: fr["card.later"] }));

    await waitFor(() => expect(screen.getByRole("heading", { name: "Offre 3" })).toBeTruthy());
    expect(decisions(calls)).toEqual([["/api/offers/2/decision", { decision: "later" }]]);
    expect(screen.queryByRole("button", { name: /Offre 2/ })).toBeNull();
    expect(rows()).toHaveLength(2);
    expect(selectedRow()).toEqual([rowOf(/Offre 3/)]);
  });

  it("selects the previous row when the last offer is decided, and says there is nothing to review when none is left", async () => {
    await openScreen(reviewRoutes({ to_review: manyOffers(2) }), false);
    fireEvent.click(rowOf(/Offre 2/));

    fireEvent.keyDown(document, { key: "ArrowRight" });
    await waitFor(() => expect(screen.getByRole("heading", { name: "Offre 1" })).toBeTruthy());
    expect(selectedRow()).toEqual([rowOf(/Offre 1/)]);
    fireEvent.keyDown(document, { key: "ArrowRight" });

    await waitFor(() => expect(screen.getByText(fr["review.empty"])).toBeTruthy());
    expect(screen.queryByRole("article")).toBeNull();
    expect(rows()).toHaveLength(0);
  });

  it("opens the decline panel inside the panel with ←, and ↓ no longer means Plus tard", async () => {
    const calls = await openScreen(reviewRoutes({ to_review: manyOffers(2) }), false);

    fireEvent.keyDown(document, { key: "ArrowDown" });
    expect(decisions(calls)).toEqual([]);
    expect(selectedRow()).toEqual([rowOf(/Offre 2/)]);
    expect(rows()).toHaveLength(2);

    fireEvent.keyDown(document, { key: "ArrowLeft" });
    const panel = screen.getByRole("article");
    expect(within(panel).getByText(fr["decline.title"])).toBeTruthy();
    expect(within(panel).getByRole("heading", { name: "Offre 2" })).toBeTruthy();
    expect(rows()).toHaveLength(2);
    expect(decisions(calls)).toEqual([]);
  });

  it("selects another offer from the decline panel by a click on its row, and the decline panel closes", async () => {
    await openScreen(reviewRoutes({ to_review: manyOffers(2) }), false);
    fireEvent.keyDown(document, { key: "ArrowLeft" });

    fireEvent.click(rowOf(/Offre 2/));

    expect(screen.queryByText(fr["decline.title"])).toBeNull();
    expect(screen.getByRole("heading", { name: "Offre 2" })).toBeTruthy();
  });

});

describe("a decision", () => {
  it.each([
    ["Intéressé", "card.interested", { decision: "interested" }],
    ["Plus tard", "card.later", { decision: "later" }],
  ] as const)("by the %s button goes to the API, and the card leaves", async (_, key, body) => {
    const calls = await openScreen();
    const first = within(screen.getByRole("article", { name: /Ingénieur logiciel/ }));

    fireEvent.click(first.getByRole("button", { name: fr[key] }));

    await waitFor(() => expect(screen.queryByRole("heading", { name: "Ingénieur logiciel" })).toBeNull());
    expect(decisions(calls)).toEqual([["/api/offers/1/decision", body]]);
    expect(screen.getByRole("heading", { name: "Développeuse web" })).toBeTruthy();
    expect(screen.getByRole("tab", { name: fill(fr["review.tab.to_review"], { n: 1 }) })).toBeTruthy();
  });

  it("by the arrow keys goes to the API for the card in view", async () => {
    const calls = await openScreen();

    fireEvent.keyDown(document, { key: "ArrowRight" });
    await waitFor(() => expect(screen.queryByRole("heading", { name: "Ingénieur logiciel" })).toBeNull());
    fireEvent.keyDown(document, { key: "ArrowDown" }); // moves on: no longer « Plus tard »
    expect(decisions(calls)).toEqual([["/api/offers/1/decision", { decision: "interested" }]]);
    fireEvent.keyDown(document, { key: "ArrowRight" });
    await waitFor(() => expect(screen.queryByRole("heading", { name: "Développeuse web" })).toBeNull());

    expect(decisions(calls)).toEqual([
      ["/api/offers/1/decision", { decision: "interested" }],
      ["/api/offers/2/decision", { decision: "interested" }],
    ]);
  });

  it("by a key sent as the next card appears goes to that card, not the one that left", async () => {
    const calls = await openScreen();
    const afterCommit = new MutationObserver(() => {
      if (screen.queryByRole("heading", { name: "Ingénieur logiciel" })) return;
      afterCommit.disconnect();
      fireEvent.keyDown(document, { key: "ArrowRight" }); // in the same task as the commit, before its effects
    });
    afterCommit.observe(document.body, { childList: true, subtree: true });

    fireEvent.keyDown(document, { key: "ArrowRight" });
    await waitFor(() => expect(decisions(calls)).toHaveLength(2));

    expect(decisions(calls)).toEqual([
      ["/api/offers/1/decision", { decision: "interested" }],
      ["/api/offers/2/decision", { decision: "interested" }],
    ]);
  });

  it("in the Later view, goes to the card the candidate scrolled to, not the first", async () => {
    let seen: (ids: string[]) => void = () => {};
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        constructor(private callback: IntersectionObserverCallback) {
          seen = (ids) =>
            this.callback(
              ids.map((id) => ({ target: document.getElementById(id), intersectionRatio: 0.9 }) as never),
              this as never,
            );
        }
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    );
    const parked = [aCard({ id: 3, title: "Plombier", state: "later" }), { ...bob, state: "later" }];
    const calls = await openScreen(reviewRoutes({ to_review: [aCard()], later: parked }), false);
    fireEvent.click(screen.getByRole("tab", { name: fill(fr["review.tab.later"], { n: 2 }) }));

    seen([screen.getByRole("article", { name: /Développeuse web/ }).id]);
    fireEvent.keyDown(document, { key: "ArrowRight" });

    await waitFor(() => expect(decisions(calls)).toHaveLength(1));
    expect(decisions(calls)[0]?.[0]).toBe("/api/offers/2/decision");
    expect(screen.getByRole("article", { name: /Plombier/ })).toBeTruthy();
  });

  it("keeps the card and says so when the API refuses", async () => {
    fakeApi({ ...reviewRoutes({ to_review: [aCard()] }), [DECISION(1)]: new Response("no", { status: 409 }) });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: /Ingénieur logiciel/ }));

    fireEvent.keyDown(document, { key: "ArrowRight" });

    expect((await screen.findByRole("alert")).textContent).toBe(fr["decision.error"]);
    expect(screen.getByRole("heading", { name: "Ingénieur logiciel" })).toBeTruthy();
  });
});

describe("already applied", () => {
  const applied = () => screen.getByRole("button", { name: fr["card.alreadyApplied"] });

  it("is one click on an open card, and sends the decline as already_applied", async () => {
    expect(fr["card.alreadyApplied"]).toBe("Déjà postulé");
    expect(en["card.alreadyApplied"]).toBe("Already applied");
    const calls = await openScreen();
    fireEvent.click(applied());

    await waitFor(() => expect(decisions(calls)).toHaveLength(1));
    expect(decisions(calls)[0]).toEqual([
      "/api/offers/1/decision",
      { decision: "not_interested", reasons: ["already_applied"] },
    ]);
    await waitFor(() => expect(screen.queryByRole("heading", { name: "Ingénieur logiciel" })).toBeNull());
    expect(screen.queryByText(fr["decline.title"])).toBeNull();
  });

  it("is offered on a card put in later", async () => {
    fakeApi(reviewRoutes({ to_review: [], later: [{ ...bob, state: "later" }] }));
    render(<App />);
    fireEvent.click(await screen.findByRole("tab", { name: fill(fr["review.tab.later"], { n: 1 }) }));
    expect(applied()).toBeTruthy();
  });

  it("keeps the card and shows the error when the API refuses, and a retry is one more decision", async () => {
    let refuse = true;
    const calls = fakeApi({
      ...reviewRoutes({ to_review: [aCard()] }),
      [DECISION(1)]: () => (refuse ? new Response("no", { status: 409 }) : {}),
    });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: /Ingénieur logiciel/ }));
    fireEvent.click(applied());

    expect((await screen.findByRole("alert")).textContent).toBe(fr["decision.error"]);
    expect(screen.getByRole("heading", { name: "Ingénieur logiciel" })).toBeTruthy();

    refuse = false;
    fireEvent.click(applied());
    await waitFor(() => expect(screen.queryByRole("heading", { name: "Ingénieur logiciel" })).toBeNull());
    expect(screen.queryByRole("alert")).toBeNull();
    expect(decisions(calls)).toHaveLength(2);
  });

  it("records one send when clicked twice", async () => {
    const calls = await openScreen();
    fireEvent.click(applied());
    fireEvent.click(applied());

    await waitFor(() => expect(screen.queryByRole("heading", { name: "Ingénieur logiciel" })).toBeNull());
    expect(decisions(calls)).toHaveLength(1);
  });
});

describe("not interested", () => {
  const save =() => screen.getByRole("button", { name: fr["decline.save"] }) as HTMLButtonElement;

  it("keeps Save disabled until a reason is chosen, then saves the reasons and the note", async () => {
    const calls = await openScreen();

    fireEvent.keyDown(document, { key: "ArrowLeft" });

    expect(screen.getByText(fr["decline.title"])).toBeTruthy();
    expect(decisions(calls)).toEqual([]);
    expect(save().disabled).toBe(true);
    fireEvent.keyDown(document, { key: "Enter" });
    expect(decisions(calls)).toEqual([]);

    fireEvent.keyDown(document, { key: "3" });
    fireEvent.click(screen.getByRole("button", { name: new RegExp(fr["reason.salary"]) }));
    fireEvent.keyDown(document, { key: "3" }); // a second press takes the reason back
    expect(screen.getByRole("button", { name: /Expérience/ }).getAttribute("aria-pressed")).toBe("false");
    fireEvent.keyDown(document, { key: "8" });
    expect(save().disabled).toBe(false);
    fireEvent.change(screen.getByLabelText(fr["decline.note"]), { target: { value: "Trop loin" } });
    fireEvent.keyDown(screen.getByLabelText(fr["decline.note"]), { key: "Enter" });

    await waitFor(() => expect(decisions(calls)).toHaveLength(1));
    expect(decisions(calls)[0]).toEqual([
      "/api/offers/1/decision",
      { decision: "not_interested", reasons: ["salary", "other"], note: "Trop loin" },
    ]);
    await waitFor(() => expect(screen.queryByText(fr["decline.title"])).toBeNull());
    expect(screen.getByRole("heading", { name: "Développeuse web" })).toBeTruthy();
  });

  it("offers Offer expired as the seventh reason, before Other, chosen by click or key 7, saved by Enter", async () => {
    const calls = await openScreen();
    fireEvent.keyDown(document, { key: "ArrowLeft" });

    const pills = screen.getAllByRole("button", { name: /^\d/ }).map((pill) => pill.textContent);
    expect(pills.slice(-3, -1)).toEqual([`7${fr["reason.expired"]}`, `8${fr["reason.other"]}`]);
    expect(fr["reason.expired"]).toBe("Offre expirée");
    expect(en["reason.expired"]).toBe("Offer expired");
    expect(fr["decline.keys"]).toContain("1 à 9");
    expect(fr["review.keys"]).toContain("1 à 9");

    const expired = screen.getByRole("button", { name: new RegExp(fr["reason.expired"]) });
    fireEvent.click(expired);
    expect(expired.getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(expired);
    fireEvent.keyDown(document, { key: "7" });
    expect(expired.getAttribute("aria-pressed")).toBe("true");
    fireEvent.keyDown(document, { key: "Enter" });

    await waitFor(() => expect(decisions(calls)).toHaveLength(1));
    expect(decisions(calls)[0]).toEqual([
      "/api/offers/1/decision",
      { decision: "not_interested", reasons: ["expired"] },
    ]);
  });

  it("offers « Déjà postulé » as the ninth reason, alone: it clears the others, another clears it", async () => {
    const calls = await openScreen();
    fireEvent.keyDown(document, { key: "ArrowLeft" });
    const pill = (name: string) => screen.getByRole("button", { name: new RegExp(name) });
    const pressed = () =>
      screen.getAllByRole("button", { name: /^\d/ }).filter((p) => p.getAttribute("aria-pressed") === "true").map((p) => p.textContent);

    expect(screen.getAllByRole("button", { name: /^\d/ }).at(-1)?.textContent).toBe(`9${fr["reason.already_applied"]}`);
    expect(fr["reason.already_applied"]).toBe("Déjà postulé");
    expect(en["reason.already_applied"]).toBe("Already applied");
    fireEvent.click(pill(fr["reason.salary"]));
    fireEvent.keyDown(document, { key: "8" });
    fireEvent.keyDown(document, { key: "9" });
    expect(pressed()).toEqual([`9${fr["reason.already_applied"]}`]);
    fireEvent.click(pill(fr["reason.location"]));
    expect(pressed()).toEqual([`6${fr["reason.location"]}`]);
    fireEvent.click(pill(fr["reason.already_applied"]));
    fireEvent.change(screen.getByLabelText(fr["decline.note"]), { target: { value: "Sur leur site" } });
    fireEvent.click(save());

    await waitFor(() => expect(decisions(calls)).toHaveLength(1));
    expect(decisions(calls)[0]).toEqual([
      "/api/offers/1/decision",
      { decision: "not_interested", reasons: ["already_applied"], note: "Sur leur site" },
    ]);
    await waitFor(() => expect(screen.queryByText(fr["decline.title"])).toBeNull());
    expect(screen.queryByRole("button", { name: /Ingénieur logiciel/ })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Ingénieur logiciel" })).toBeNull();
  });

  it("is cancelled by Escape, and by the Cancel button, without a decision", async () => {
    const calls = await openScreen();

    fireEvent.keyDown(document, { key: "ArrowLeft" });
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByText(fr["decline.title"])).toBeNull();
    fireEvent.click(within(screen.getByRole("article", { name: /Ingénieur/ })).getByRole("button", { name: fr["card.notInterested"] }));
    fireEvent.click(screen.getByRole("button", { name: fr["decline.cancel"] }));

    expect(screen.queryByText(fr["decline.title"])).toBeNull();
    expect(screen.getByRole("heading", { name: "Ingénieur logiciel" })).toBeTruthy();
    expect(decisions(calls)).toEqual([]);
  });

  it("gives enabled buttons cursor: pointer and a hover class, and disabled Save cursor: not-allowed", async () => {
    await openScreen();
    fireEvent.keyDown(document, { key: "ArrowLeft" });

    const cancel = screen.getByRole("button", { name: fr["decline.cancel"] });
    const reasonPill = screen.getByRole("button", { name: new RegExp(fr["reason.company"]) });
    for (const button of [cancel, reasonPill]) {
      expect(button.className).toMatch(/\bcursor-pointer\b/);
      expect(button.className).toMatch(/\bhover:/);
    }

    expect(save().disabled).toBe(true);
    expect(save().className).toContain("disabled:cursor-not-allowed");
    expect(save().className).not.toMatch(/(?:^|\s)hover:/);

    fireEvent.click(reasonPill);
    expect(save().disabled).toBe(false);
    expect(save().className).toMatch(/\bcursor-pointer\b/);
    expect(save().className).toMatch(/\bhover:/);
  });

  it("shows a hint while no reason is chosen with a note typed, then hides it and saves once chosen", async () => {
    const calls = await openScreen();
    fireEvent.keyDown(document, { key: "ArrowLeft" });

    const note = screen.getByLabelText(fr["decline.note"]);
    fireEvent.change(note, { target: { value: "Salaire non indiqué" } });

    expect(fr["decline.needReason"]).toBe("Choisissez au moins une raison");
    expect(screen.getByText(fr["decline.needReason"])).toBeTruthy();
    expect(save().disabled).toBe(true);
    fireEvent.click(save());
    fireEvent.keyDown(note, { key: "Enter" });
    expect(decisions(calls)).toEqual([]);

    fireEvent.click(screen.getByRole("button", { name: new RegExp(fr["reason.salary"]) }));
    expect(screen.queryByText(fr["decline.needReason"])).toBeNull();
    expect(save().disabled).toBe(false);

    fireEvent.click(save());
    await waitFor(() => expect(decisions(calls)).toHaveLength(1));
    expect(decisions(calls)[0]).toEqual([
      "/api/offers/1/decision",
      { decision: "not_interested", reasons: ["salary"], note: "Salaire non indiqué" },
    ]);
  });
});

describe("the scan bar", () => {
  it("disables the button with the time left after a clean scan", async () => {
    await openScreen(reviewRoutes({ to_review: [aCard()] }, aScan({ manual_scan_in_s: 1050 })));
    const button = await screen.findByRole("button", { name: fill(fr["scan.wait"], { n: 18 }) });
    expect((button as HTMLButtonElement).disabled).toBe(true);
  });

  it("enables the button after a scan with errors, which show", async () => {
    const failed = aScan({
      last_scan: { ...aScan().last_scan!, errors: ["Outlook connection expired: run applai mail login."] },
    });
    const calls = await openScreen(reviewRoutes({ to_review: [aCard()] }, failed));
    const button = (await screen.findByRole("button", { name: fr["scan.button"] })) as HTMLButtonElement;

    expect(button.disabled).toBe(false);
    expect(screen.getByText("Outlook connection expired: run applai mail login.")).toBeTruthy();
    fireEvent.click(button);

    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.path === "/api/scan")).toBe(true));
  });
});

describe("the views", () => {
  it("count their offers, and the screened-out one shows its rule or score and a Rescue button", async () => {
    const byRule = aCard({ id: 3, title: "Directeur technique", state: "screened_out", score: null, tags: null, rule: "title_word:Senior" });
    const byYears = aCard({ id: 5, title: "Architecte data", state: "screened_out", score: null, tags: null, rule: "years" });
    const byScore = aCard({ id: 4, title: "Comptable", company: "Initech", state: "triaged", score: 28 });
    const bySeniority = aCard({ id: 6, title: "Ingénieur BI", state: "screened_out", score: null, tags: null, rule: "seniority" });
    const byHandsOn = aCard({ id: 7, title: "Consultant IA", state: "screened_out", score: null, tags: null, rule: "hands_on" });
    const bySelling = aCard({ id: 8, title: "GTM Engineer", state: "screened_out", score: null, tags: null, rule: "selling" });
    const byTraining = aCard({ id: 9, title: "Formateur IA", state: "screened_out", score: null, tags: null, rule: "training" });
    const calls = await openScreen(
      reviewRoutes({
        to_review: [aCard()],
        later: [bob],
        screened_out: [byRule, byYears, byScore, bySeniority, byHandsOn, bySelling, byTraining],
      }),
    );

    expect(screen.getByRole("tab", { name: fill(fr["review.tab.later"], { n: 1 }) })).toBeTruthy();
    fireEvent.click(screen.getByRole("tab", { name: fill(fr["review.tab.screened_out"], { n: 7 }) }));

    expect(screen.getByText("Premier tri : « Senior » dans le titre")).toBeTruthy();
    expect(screen.getByText("Premier tri : trop d’expérience demandée")).toBeTruthy();
    expect(screen.getByText("Premier tri : profil senior ou confirmé demandé")).toBeTruthy();
    expect(screen.getByText("Premier tri : poste sans réalisation concrète")).toBeTruthy();
    expect(screen.getByText("Premier tri : poste centré sur la vente")).toBeTruthy();
    expect(screen.getByText("Premier tri : poste de formateur")).toBeTruthy();
    expect(screen.getByText(fill(fr["card.score"], { n: 28 }))).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Ingénieur logiciel" })).toBeNull();
    const rescues = screen.getAllByRole("button", { name: fr["screened.rescue"] });
    expect(rescues).toHaveLength(7);

    fireEvent.click(rescues[0]!);

    await waitFor(() => expect(decisions(calls)).toHaveLength(1));
    expect(decisions(calls)[0]).toEqual(["/api/offers/3/decision", { decision: "interested" }]);
    await waitFor(() => expect(screen.queryByText("Directeur technique")).toBeNull());
  });
});

describe("an offer set aside as unreadable", () => {
  it("shows its rule and its last error", async () => {
    const unreadable = aCard({
      id: 3, title: "Ingénieur IA", state: "screened_out", score: null, tags: null,
      rule: "unreadable", rule_error: "the page answered HTTP 403",
    });
    await openScreen(reviewRoutes({ to_review: [aCard()], later: [], screened_out: [unreadable] }));

    fireEvent.click(screen.getByRole("tab", { name: fill(fr["review.tab.screened_out"], { n: 1 }) }));

    expect(screen.getByText("Premier tri : page illisible")).toBeTruthy();
    expect(screen.getByText("the page answered HTTP 403")).toBeTruthy();
  });
});

describe("the contract filter", () => {
  const cdi = aCard({ id: 1, title: "Ingénieur logiciel", contract_type: "permanent" });
  const cdd = aCard({ id: 2, title: "Développeuse web", contract_type: "fixed_term" });
  const stage = aCard({ id: 3, title: "Data engineer", contract_type: "internship" });
  const unknown = aCard({ id: 4, title: "Comptable", contract_type: null });
  const laterCdi = aCard({ id: 5, title: "Chef de projet", state: "later", contract_type: "permanent" });
  const screened = aCard({
    id: 6, title: "Stagiaire RH", state: "screened_out", score: null, tags: null,
    rule: "« Junior » dans le titre", contract_type: "internship",
  });
  const routes = () =>
    reviewRoutes({ to_review: [cdi, cdd, stage, unknown], later: [laterCdi], screened_out: [screened] });
  const filter = (words: typeof fr) => screen.getByRole("button", { name: menuName(words["review.contract.label"]) });
  const pick = (name: string) => {
    fireEvent.click(filter(fr));
    fireEvent.click(screen.getByRole("menuitemradio", { name }));
  };
  const titles = () => rows().map((row) => row.textContent ?? "");

  it.each([
    ["fr", fr, ["Tous (4)", "CDI (1)", "CDD (1)", "Stage (1)", "Alternance (0)"]],
    ["en", en, ["All (4)", "Permanent (1)", "Fixed-term (1)", "Internship (1)", "Apprenticeship (0)"]],
  ] as const)("is a menu next to the sort, with each type's count, in %s", async (language, words, names) => {
    if (language === "en") localStorage.setItem("applai.language", "en");
    await openScreen(routes(), false);

    const sortMenu = screen.getByRole("button", { name: menuName(words["review.sort.label"]) });
    expect(filter(words).parentElement?.parentElement).toBe(sortMenu.parentElement?.parentElement);
    fireEvent.click(filter(words));
    const items = screen.getAllByRole("menuitemradio");
    expect(items.map((item) => item.textContent)).toEqual(names);
    expect(items[0]!.getAttribute("aria-checked")).toBe("true");
    expect(items[1]!.getAttribute("aria-checked")).toBe("false");
  });

  it("shows only the offers of the chosen type, and every offer again with Tous, in every view", async () => {
    await openScreen(routes(), false);

    pick("CDD (1)");
    expect(titles()).toEqual([expect.stringContaining("Développeuse web")]);
    expect(filter(fr).textContent).toBe("CDD (1)");

    fireEvent.click(screen.getByRole("tab", { name: fill(fr["review.tab.later"], { n: 1 }) }));
    expect(screen.queryByRole("heading", { name: "Chef de projet" })).toBeNull();
    expect(screen.getByText(fr["review.empty"])).toBeTruthy();

    pick("Alternance (0)");
    fireEvent.click(screen.getByRole("tab", { name: fill(fr["review.tab.screened_out"], { n: 1 }) }));
    expect(screen.queryByText("Stagiaire RH")).toBeNull();
    pick("Stage (1)");
    expect(screen.getByText("Stagiaire RH")).toBeTruthy();

    pick("Tous (1)");
    fireEvent.click(screen.getByRole("tab", { name: fill(fr["review.tab.to_review"], { n: 4 }) }));
    expect(titles()).toHaveLength(4);
    expect(screen.getByRole("button", { name: /Comptable/ })).toBeTruthy();
  });

  it("keeps the choice across reloads, and shows a type with no offer, with 0", async () => {
    await openScreen(routes(), false);
    pick("Alternance (0)");
    expect(localStorage.getItem("applai.contract")).toBe("apprenticeship");
    expect(titles()).toEqual([]);
    cleanup();

    fakeApi(routes());
    render(<App />);
    await screen.findByRole("button", { name: `${fr["review.contract.label"]} (Alternance (0))` });
    expect(filter(fr).textContent).toBe("Alternance (0)");
    expect(titles()).toEqual([]);
  });

  it("falls back to Tous when the saved choice is not a contract type", async () => {
    localStorage.setItem("applai.contract", "freelance");
    await openScreen(routes(), false);

    expect(filter(fr).textContent).toBe("Tous (4)");
    expect(titles()).toHaveLength(4);
  });
});

describe("adding an offer by its URL", () => {
  const url = "https://jobs.example.org/pivoine-analytics/data-engineer?utm_source=newsletter";

  async function add(answer: unknown, language: "fr" | "en" = "fr") {
    if (language === "en") localStorage.setItem("applai.language", "en");
    const calls = await openScreen({ ...reviewRoutes({ to_review: [aCard()] }), "POST /api/offers": answer }, false);
    const words = language === "fr" ? fr : en;
    fireEvent.click(screen.getByRole("button", { name: words["review.add.open"] }));
    fireEvent.change(screen.getByRole("textbox", { name: words["review.add.label"] }), { target: { value: ` ${url} ` } });
    fireEvent.click(screen.getByRole("button", { name: words["review.add.submit"] }));
    return { calls, words };
  }

  it("opens the URL field in place from the Add an offer button, and not before", async () => {
    await openScreen(reviewRoutes({ to_review: [aCard()] }), false);
    expect(screen.queryByRole("textbox", { name: fr["review.add.label"] })).toBeNull();
    const open = screen.getByRole("button", { name: fr["review.add.open"] });
    expect(open.getAttribute("aria-expanded")).toBe("false");

    fireEvent.click(open);

    expect(screen.getByRole("textbox", { name: fr["review.add.label"] })).toBeTruthy();
    expect(open.getAttribute("aria-expanded")).toBe("true");
  });

  it.each(["fr", "en"] as const)("calls the route and shows the offer as added, in %s", async (language) => {
    const { calls, words } = await add({ id: 9, url, state: "new", added: true }, language);

    expect(await screen.findByText(words["review.add.added"])).toBeTruthy();
    expect(calls.filter((call) => call.method === "POST" && call.path === "/api/offers")).toEqual([
      { method: "POST", path: "/api/offers", body: { url } },
    ]);
    expect((screen.getByRole("textbox", { name: words["review.add.label"] }) as HTMLInputElement).value).toBe("");
    // the scan status, which counts the offers added by hand, is asked again
    await waitFor(() => expect(calls.filter((call) => call.path === "/api/scan")).toHaveLength(2));
  });

  it("says when the offer was already known", async () => {
    await add({ id: 3, url, state: "triaged", added: false });

    expect(await screen.findByText(fr["review.add.known"])).toBeTruthy();
    expect(screen.queryByText(fr["review.add.added"])).toBeNull();
  });

  it.each([
    [new Response("{}", { status: 422 }), "review.add.refused"],
    [new Response("boom", { status: 500 }), "review.add.error"],
  ] as const)("says why an offer was not added", async (answer, key) => {
    await add(answer);

    expect((await screen.findByRole("alert")).textContent).toBe(fr[key]);
    expect(screen.queryByText(fr["review.add.added"])).toBeNull();
  });
});

describe("accepting an offer and loading counts", () => {
  it("hides the Interested button immediately while accepting is in flight and when already accepted", async () => {
    let finishDecision: () => void = () => {};
    await openScreen({
      ...reviewRoutes({ to_review: [aCard()] }),
      [DECISION(1)]: () => new Promise<object>((resolve) => (finishDecision = () => resolve({}))),
    });

    fireEvent.click(screen.getByRole("button", { name: fr["card.interested"] }));
    expect(screen.queryByRole("button", { name: fr["card.interested"] })).toBeNull();

    finishDecision();
    await waitFor(() => expect(screen.queryByRole("heading", { name: "Ingénieur logiciel" })).toBeNull());

    cleanup();
    render(
      <SettingsProvider>
        <Decisions
          card={aCard({ state: "accepted" })}
          onInterested={() => {}}
          onFastApply={() => {}}
          onNotInterested={() => {}}
          onLater={() => {}}
          onAlreadyApplied={() => {}}
        />
      </SettingsProvider>,
    );
    expect(screen.queryByRole("button", { name: fr["card.interested"] })).toBeNull();
  });

  it("shows no « À revoir · 0 » count badge before cards finish loading", async () => {
    let resolveToReview: (cards: ReturnType<typeof aCard>[]) => void = () => {};
    fakeApi({
      ...reviewRoutes(),
      [REVIEW("to_review")]: () => new Promise((resolve) => (resolveToReview = resolve)),
    });
    render(<App />);

    expect(screen.queryByText(/·\s*0/)).toBeNull();
    expect(screen.queryByRole("tab")).toBeNull();

    resolveToReview([aCard()]);
    expect(await screen.findByRole("tab", { name: fill(fr["review.tab.to_review"], { n: 1 }) })).toBeTruthy();
  });
});

describe("the loading line of the offers", () => {
  /** The screen opened on an answer the test gives when it chooses. */
  function openHeld() {
    let answer: (value: unknown) => void = () => {};
    let cards: unknown = new Promise((resolve) => (answer = resolve));
    fakeApi({
      ...reviewRoutes(),
      [REVIEW("to_review")]: () => cards,
      "POST /api/offers/1/reread": {},
      "POST /api/offers": { added: true },
    });
    render(<App />);
    const hold = () => (cards = new Promise((resolve) => (answer = resolve)));
    return { hold, answer: (value: unknown) => act(async () => answer(value)) };
  }

  it.each([
    ["fr", fr],
    ["en", en],
  ] as const)("is read by a screen reader while the first answer is awaited, in %s", (language, words) => {
    localStorage.setItem("applai.language", language);
    openHeld();

    expect(screen.getByRole("status").textContent).toBe(words["screen.loading"]);
  });

  it.each([
    ["the list", [aCard()], fr["card.about"]],
    ["the error", new Response("boom", { status: 500 }), fr["review.error"]],
  ])("is gone once %s is shown", async (_, reply, shown) => {
    const { answer } = openHeld();

    await answer(reply);

    expect(await screen.findByText(shown)).toBeTruthy();
    expect(screen.queryByText(fr["screen.loading"])).toBeNull();
  });

  it("never comes back on a refresh of a list already shown", async () => {
    const { hold, answer } = openHeld();
    await answer([aCard({ can_reread: true, full_text_read: false })]);

    hold();
    await act(async () => fireEvent.click(screen.getByRole("button", { name: fr["card.reread"] })));
    expect(screen.queryByText(fr["screen.loading"])).toBeNull();
    await answer(new Response("boom", { status: 500 }));

    expect(screen.getByRole("alert").textContent).toBe(fr["review.error"]);
    expect(screen.queryByText(fr["screen.loading"])).toBeNull();
  });

  it("does not take the error's place when the cards load again after a first failure", async () => {
    const { hold, answer } = openHeld();
    await answer(new Response("boom", { status: 500 }));

    hold();
    fireEvent.click(await screen.findByRole("button", { name: fr["review.add.open"] }));
    fireEvent.change(screen.getByRole("textbox", { name: fr["review.add.label"] }), {
      target: { value: "https://jobs.example.org/acme/ingenieur-logiciel" },
    });
    await act(async () => fireEvent.click(screen.getByRole("button", { name: fr["review.add.submit"] })));

    expect(screen.getByRole("alert").textContent).toBe(fr["review.error"]);
    expect(screen.queryByText(fr["screen.loading"])).toBeNull();
  });
});

describe("an offer whose company has a Glassdoor rating", () => {
  const glassdoor = {
    rating: 3.9,
    url: "https://www.glassdoor.fr/Pr%C3%A9sentation/Travailler-chez-Acme-Robotics-EI_IE100.11,25.htm",
  };

  it("shows the rating next to the company, a link to the company's page opening in a new tab", async () => {
    await openScreen(reviewRoutes({ to_review: [aCard({ glassdoor })] }));

    const link = screen.getByRole("link", { name: "Glassdoor 3,9" });
    expect(link.getAttribute("href")).toBe(glassdoor.url);
    expect(link.getAttribute("target")).toBe("_blank");
    expect(link.getAttribute("rel")).toBe("noopener noreferrer");
  });

  it("shows a whole rating with its decimal", async () => {
    await openScreen(reviewRoutes({ to_review: [aCard({ glassdoor: { ...glassdoor, rating: 4 } })] }));

    expect(screen.getByRole("link", { name: "Glassdoor 4,0" })).toBeTruthy();
  });

  it("shows nothing when no rating was read", async () => {
    await openScreen();

    expect(screen.queryByText(/Glassdoor/)).toBeNull();
  });

  it("shows the rating next to the company in its row, and no rating in a row without one", async () => {
    await openScreen(reviewRoutes({ to_review: [aCard({ glassdoor: { ...glassdoor, rating: 4.3 } }), bob] }), false);

    const companyLine = rowOf(/Ingénieur logiciel/).querySelector<HTMLElement>("[data-line]")!;
    expect(within(companyLine).getByText("Acme Robotics")).toBeTruthy();
    expect(companyLine.textContent).toContain("Glassdoor 4,3");
    expect(rowOf(/Développeuse web/).textContent).not.toContain("Glassdoor");
  });

  it("fills the card's stars to the rating", async () => {
    await openScreen(reviewRoutes({ to_review: [aCard({ glassdoor: { ...glassdoor, rating: 4.3 } })] }));

    const link = screen.getByRole("link", { name: "Glassdoor 4,3" });
    const fills = Array.from(link.querySelectorAll<HTMLElement>("[data-star-fill]")).map((star) => star.style.width);
    expect(fills).toEqual(["100%", "100%", "100%", "100%", "30%"]);
  });
});

describe("an offer from a company with an application quota", () => {
  const quota = { company: "Norvane", used: 1, max: 3, days: 90, next_free: null };
  const full = { ...quota, used: 3, next_free: "2027-03-01" };

  it("shows the quota line on the card, and the date of the next place once it is full", async () => {
    await openScreen(reviewRoutes({ to_review: [aCard({ quota })] }));
    expect(screen.getByText("Quota chez Norvane : 1/3 sur 90 jours")).toBeTruthy();

    cleanup();
    await openScreen(reviewRoutes({ to_review: [aCard({ quota: full })] }));
    expect(screen.getByText("Quota chez Norvane : 3/3 sur 90 jours · prochaine place le 1 mars 2027")).toBeTruthy();
  });

  it("shows no quota for an offer whose company has no limit", async () => {
    await openScreen();

    expect(screen.queryByText(/Quota chez/)).toBeNull();
  });

  it("keeps the card and shows the message of a refused Accept, and a retry is one more decision", async () => {
    const calls = fakeApi({
      ...reviewRoutes({ to_review: [aCard({ quota: full })] }),
      [DECISION(1)]: () => Response.json({ detail: full }, { status: 409 }),
    });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: /Ingénieur logiciel/ }));
    fireEvent.click(screen.getByRole("button", { name: fr["card.interested"] }));

    expect((await screen.findByRole("alert")).textContent).toBe(
      "Quota chez Norvane : 3/3 sur 90 jours · prochaine place le 1 mars 2027",
    );
    expect(screen.getByRole("heading", { name: "Ingénieur logiciel" })).toBeTruthy();
    expect(screen.queryByText(fr["decision.error"])).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: fr["card.interested"] }));
    await waitFor(() => expect(decisions(calls)).toHaveLength(2));
  });

  it("shows the quota in English", async () => {
    localStorage.setItem("applai.language", "en");
    await openScreen(reviewRoutes({ to_review: [aCard({ quota: full })] }));

    expect(screen.getByText("Quota at Norvane: 3/3 over 90 days · next place on March 1, 2027")).toBeTruthy();
  });
});

describe("an offer from a company already applied to", () => {
  it("shows the earlier application with its title and status, and the count when there are several", async () => {
    const earlier = { company: "Brindille Logistique", title: "Chef de quai", status: "Candidature envoyée", count: 1 };
    await openScreen(reviewRoutes({ to_review: [aCard({ earlier_application: earlier })] }));

    expect(
      screen.getByText(
        fill(fr["card.earlierApplication"], {
          company: "Brindille Logistique",
          title: "Chef de quai",
          status: "Candidature envoyée",
        }),
      ),
    ).toBeTruthy();
    expect(screen.queryByText(/candidatures au total/)).toBeNull();

    cleanup();
    await openScreen(
      reviewRoutes({ to_review: [aCard({ earlier_application: { ...earlier, status: "sent", count: 3 } })] }),
    );

    const line = screen.getByText(/Déjà postulé chez/);
    expect(line.textContent).toContain(`(${fr["applications.state.sent"]})`);
    expect(line.textContent).toContain(fill(fr["card.earlierApplicationMore"], { n: 3 }));
  });

  it("shows nothing for an offer without one", async () => {
    await openScreen();

    expect(screen.queryByText(/Déjà postulé chez/)).toBeNull();
  });
});
