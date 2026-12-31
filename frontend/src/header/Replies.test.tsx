import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { Applications, Reply, Row } from "../api";
import { aReply, aRow, aService, applicationsRoutes, fakeApi, reviewRoutes, servicesRoutes, type Call } from "../fake-api";
import fr from "../locales/fr.json";

const scrolled: Element[] = [];

beforeEach(() => {
  vi.stubEnv("TZ", "Europe/Paris");
  scrolled.length = 0;
  Element.prototype.scrollIntoView = function (this: Element) {
    scrolled.push(this);
  };
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
  delete (Element.prototype as Partial<Element>).scrollIntoView;
});

const mailbox = aService({ id: "mailbox", state: "red", hint: "mail_login" });
const boom = () => new Response("boom", { status: 500 });
const done = () => new Response(null, { status: 204 });

/** applAI as the test last told it: it keeps what is seen, cleared and confirmed. */
function applai(replies: Reply[], { incidents = false, board = {} as Partial<Applications> } = {}) {
  const server = { replies, board, incidents, down: false, boardDown: false, failing: "" as "" | "seen" | "clear" | "refusal", calls: [] as Call[] };
  const ids = (call: Call) => (call.body as { ids: number[] }).ids;
  server.calls = fakeApi({
    ...reviewRoutes(),
    ...applicationsRoutes(),
    "GET /api/applications": () => (server.boardDown ? boom() : applicationsRoutes(server.board)["GET /api/applications"]),
    "GET /api/services": () => servicesRoutes(server.incidents ? { mailbox: [mailbox] } : {})["GET /api/services"],
    "GET /api/replies": () => (server.down ? boom() : server.replies),
    "POST /api/replies/seen": (call: Call) => {
      if (server.failing === "seen") return boom();
      server.replies = server.replies.map((reply) => (ids(call).includes(reply.id) ? { ...reply, seen: true } : reply));
      return done();
    },
    "POST /api/replies/clear": (call: Call) => {
      if (server.failing === "clear") return boom();
      server.replies = server.replies.filter((reply) => !ids(call).includes(reply.id));
      return done();
    },
    "POST /api/applications/4/refusal": () => {
      if (server.failing === "refusal") return boom();
      server.replies = server.replies.map((reply) => ({ ...reply, kind: "refusal", seen: true }));
      return done();
    },
  });
  return server;
}

const tick = () => act(() => new Promise<void>((resolve) => setTimeout(resolve)));
const refresh = async () => {
  fireEvent.focus(window);
  await tick();
};
const openPage = async () => {
  render(<App />);
  await tick();
};
const header = () => within(screen.getByRole("banner"));
const bell = () => screen.getByRole("button", { name: /^Notifications/ });
const toggle = async () => {
  fireEvent.click(bell());
  await tick();
};
const panel = () => screen.getByRole("dialog", { name: fr["notices.title"] });
const group = () => within(panel()).getByRole("list", { name: fr["notices.replies"] });
const cards = () => [...panel().querySelectorAll<HTMLElement>("li[data-reply]")];
const card = (i = 0) => cards()[i]!;
const posted = (path: string) => server_calls.filter((call) => call.method === "POST" && call.path === path).map((call) => call.body);
let server_calls: Call[] = [];
const start = async (...args: Parameters<typeof applai>) => {
  const server = applai(...args);
  server_calls = server.calls;
  await openPage();
  return server;
};
const click = async (element: HTMLElement) => {
  fireEvent.click(element);
  await tick();
};
const clear = (i = 0) => click(within(card(i)).getByRole("button", { name: fr["notices.clear"] }));
const day = (iso: string) => new Date(iso).toLocaleDateString("fr", { day: "numeric", month: "short" });

describe("the companies' replies behind the header's bell", () => {
  it.each([
    [true, true],
    [true, false],
    [false, true],
  ])("come in their group before the incidents, an empty group with no heading (replies: %s, incidents: %s)", async (replies, incidents) => {
    await start(replies ? [aReply()] : [], { incidents });
    await toggle();

    const headings = within(panel()).getAllByRole("heading", { level: 3 }).map((heading) => heading.textContent);
    expect(headings).toEqual([...(replies ? [fr["notices.replies"]] : []), ...(incidents ? [fr["notices.incidents"]] : [])]);
    expect(within(panel()).queryByText(fr["notices.none"])).toBeNull();
  });

  it("show the logo, company, mark, day and title, then the interview's time when known, else the mail's sentence", async () => {
    const starts_at = "2027-01-19T09:00:00Z";
    const quote = "Nous serions ravis de vous rencontrer.";
    await start([
      aReply({ id: 3, kind: "interview", starts_at, quote, logo: "brindille.png" }),
      aReply({ id: 2, kind: "interview", quote, logo: "brindille.png" }),
      aReply({ id: 1, quote, logo: "brindille.png" }),
    ]);
    await toggle();

    const when = new Intl.DateTimeFormat("fr", { weekday: "long", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
    const head = (mark: string) => `Brindille Logistique${mark}${day(aReply().received_at)}Agent de transit`;
    expect(cards().map((each) => each.textContent)).toEqual([
      `${head(fr["applications.interview"])}${when.format(new Date(starts_at))}`,
      `${head(fr["applications.interview"])}“${quote}”`,
      `${head(fr["applications.exchange"])}“${quote}”`,
    ]);
    expect(within(card()).getByRole("img", { name: "Brindille Logistique" }).getAttribute("src")).toBe("/api/logos/brindille.png");
  });

  it("mark each of the four kinds with a word, an icon and the colour of the sends' chart", async () => {
    const kinds = ["interview", "exchange", "refusal", "probable_refusal"] as const;
    await start(kinds.map((kind, i) => aReply({ id: i + 1, kind })));
    await toggle();

    const marks = cards().map((each) => each.querySelector<HTMLElement>("[data-mark]")!);
    expect(marks.map((mark) => mark.textContent)).toEqual([
      fr["applications.interview"],
      fr["applications.exchange"],
      fr["applications.refuse"],
      fr["applications.refusal.probable_mark"],
    ]);
    const colours = ["bg-score", "bg-status-orange", "bg-minus-border", "bg-minus-border"];
    marks.forEach((mark, i) => expect(mark.className).toContain(colours[i]));
    const icons = marks.map((mark) => mark.querySelector("svg path")!.getAttribute("d"));
    expect(new Set(icons).size).toBe(3);
    expect(icons[2]).toBe(icons[3]);
  });

  it("offer Confirm on a probable refusal alone, whose mark then becomes Refused", async () => {
    await start([aReply({ kind: "probable_refusal" })]);
    await toggle();

    await click(within(card()).getByRole("button", { name: fr["applications.refusal.confirm"] }));

    expect(card().querySelector("[data-mark]")!.textContent).toBe(fr["applications.refuse"]);
    expect(within(card()).queryByRole("button", { name: fr["applications.refusal.confirm"] })).toBeNull();
    expect(posted("/api/applications/4/refusal")).toHaveLength(1);
  });

  it("say when Confirm failed, stay a probable refusal, and confirm on the next click", async () => {
    const server = await start([aReply({ kind: "probable_refusal" })]);
    await toggle();
    server.failing = "refusal";
    const confirm = () => click(within(card()).getByRole("button", { name: fr["applications.refusal.confirm"] }));

    await confirm();
    expect(within(card()).getByRole("alert").textContent).toBe(fr["applications.refuse_failed"]);
    expect(card().querySelector("[data-mark]")!.textContent).toBe(fr["applications.refusal.probable_mark"]);

    server.failing = "";
    await confirm();
    expect(card().querySelector("[data-mark]")!.textContent).toBe(fr["applications.refuse"]);
  });

  it("are two cards for two replies of one company, neither stacked nor put away with the other", async () => {
    await start([aReply({ id: 2 }), aReply({ id: 1, application_id: 5, title: "Chef de quai" })]);
    await toggle();
    expect(within(group()).getAllByRole("listitem")).toHaveLength(2);

    await clear(0);

    expect(cards().map((each) => each.textContent)).toEqual([expect.stringContaining("Chef de quai")]);
    expect(posted("/api/replies/clear")).toEqual([{ ids: [2] }]);
  });

  it("are counted with the incidents, marked seen by opening the panel, and stay so after a reload", async () => {
    await start([aReply({ id: 2 }), aReply({ id: 1 }), aReply({ id: 3, seen: true })], { incidents: true });
    expect(bell().textContent).toBe("3");

    await toggle();
    expect(bell().textContent).toBe("");
    expect(posted("/api/replies/seen")).toEqual([{ ids: [2, 1] }]);
    expect(cards().map((each) => each.querySelector("[data-new]") !== null)).toEqual([true, true, false]);
    await toggle();
    await toggle();
    expect(cards().some((each) => each.querySelector("[data-new]"))).toBe(false);

    cleanup();
    localStorage.clear(); // applAI keeps what was seen, not the browser
    await openPage();
    expect(bell().textContent).toBe("1"); // the incident, which the browser keeps
  });

  it("mark seen the one that arrives with the panel open, and it alone", async () => {
    const server = await start([aReply({ id: 1 })]);
    await toggle();

    server.replies = [aReply({ id: 2 }), ...server.replies];
    await refresh();

    expect(posted("/api/replies/seen")).toEqual([{ ids: [1] }, { ids: [2] }]);
    expect(card().querySelector("[data-new]")).not.toBeNull();
  });

  it("stay not seen when applAI did not record it, which the next opening tries again", async () => {
    const server = await start([aReply()]);
    server.failing = "seen";

    await toggle();
    await toggle();
    expect(bell().textContent).toBe("1");

    server.failing = "";
    await toggle();
    await toggle();
    expect(bell().textContent).toBe("");
    expect(posted("/api/replies/seen")).toHaveLength(2);
  });

  it("go on Clear and Clear all with the incidents, and stay gone", async () => {
    await start([aReply({ id: 3 }), aReply({ id: 2 }), aReply({ id: 1 })], { incidents: true });
    await toggle();

    await clear();
    await refresh();
    expect(cards()).toHaveLength(2);
    await click(within(panel()).getByRole("button", { name: fr["notices.clear_all"] }));
    await refresh();

    expect(posted("/api/replies/clear")).toEqual([{ ids: [3] }, { ids: [2, 1] }]);
    expect(panel().querySelectorAll("li")).toHaveLength(0);
    expect(within(panel()).getByText(fr["notices.none"])).toBeTruthy();
  });

  it.each(["Clear", "Clear all"])("bring back the card when %s failed, and clear it on the next click", async (which) => {
    const server = await start([aReply()]);
    await toggle();
    server.failing = "clear";
    const act_ = () => (which === "Clear" ? clear() : click(within(panel()).getByRole("button", { name: fr["notices.clear_all"] })));

    await act_();
    expect(cards()).toHaveLength(1);

    server.failing = "";
    await act_();
    expect(cards()).toHaveLength(0);
  });

  it("stay shown when applAI does not answer, which never says there is none", async () => {
    const server = await start([aReply()]);
    server.down = true;
    await refresh();
    await toggle();
    expect(cards()).toHaveLength(1);

    await clear();
    expect(within(panel()).queryByText(fr["notices.none"])).toBeNull();

    server.down = false;
    await refresh();
    expect(within(panel()).getByText(fr["notices.none"])).toBeTruthy();
  });

  it("take the place of the refusals chip of the header", async () => {
    const server = await start([aReply({ kind: "refusal" })]);

    expect(header().queryByRole("button", { name: /refus/i })).toBeNull();
    expect(server.calls.some((call) => call.path.startsWith("/api/refusals"))).toBe(false);
  });
});

const app = (more: Partial<Row> = {}) => aRow({ id: 4, offer_id: 4, title: "Agent de transit", state: "sent", ...more });
const pressed = () => screen.getAllByRole("button", { pressed: true }).map((button) => button.textContent!.replace(/ \d+$/, ""));
const open = (i = 0) => click(within(card(i)).getByRole("button", { name: "Brindille Logistique" }));

describe("a click on a reply's card", () => {
  it.each([
    ["sent", { sent: [app()] }, "applications.toggle.sent"],
    ["interviews", { interviews: [app({ interview_at: "2026-12-02T10:30:00Z" })] }, "applications.toggle.in_process"],
    ["exchanges", { exchanges: [app({ exchange_at: "2026-12-02T10:30:00Z" })] }, "applications.toggle.in_process"],
    ["refused", { refused: [app({ state: "refused" })] }, "applications.toggle.ended"],
    ["waiting", { waiting: [app({ state: "drafted" })] }, "applications.toggle.to_finalize"],
  ] as const)("opens Applications on the toggle of its application, among the %s, with the row in view", async (_, board, key) => {
    localStorage.setItem("applai.toggle", key === "applications.toggle.sent" ? "ended" : "sent");
    await start([aReply()], { board: board as unknown as Partial<Applications> });
    await toggle();

    await open();

    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("heading", { level: 1 }).textContent).toBe(fr["nav.applications"]);
    expect(pressed()).toEqual([fr[key]]);
    const row = screen.getByRole("heading", { level: 3, name: "Agent de transit" }).closest("li")!;
    expect(scrolled).toEqual([row]);
  });

  it("reads the board again, and shows a row the contract filter hid", async () => {
    localStorage.setItem("applai.contract", "internship");
    const server = await start([aReply()], { board: { sent: [app({ contract_type: "permanent" })] } });
    await click(screen.getByRole("button", { name: fr["nav.applications"] }));

    const moved = { contract_type: "permanent", exchange_at: "2026-12-02T10:30:00Z" } as const;
    server.board = { exchanges: [app({ ...moved, id: 9, offer_id: 9 }), app(moved)] }; // two rows that look alike
    await toggle();
    await open();

    expect(pressed()).toEqual([fr["applications.toggle.in_process"]]);
    const [, second] = screen.getAllByRole("heading", { level: 3, name: "Agent de transit" });
    expect(scrolled).toEqual([second!.closest("li")]);
  });

  it("brings back the board from the screen of another application", async () => {
    await start([aReply()], { board: { sent: [app()] } });
    await click(screen.getByRole("button", { name: fr["nav.applications"] }));
    await click(screen.getByRole("button", { name: fr["trace.open"], hidden: true }));
    expect(screen.queryByRole("group", { name: fr["applications.toggle.label"] })).toBeNull();

    await toggle();
    await open();

    expect(pressed()).toEqual([fr["applications.toggle.sent"]]);
    expect(scrolled).toHaveLength(1);
  });

  it("forgets the request when the board could not be read, which a new click makes again", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    // A working row: the board reads again by itself.
    const server = await start([aReply()], { board: { sent: [app()], waiting: [app({ id: 9, offer_id: 9, state: "drafted" })] } });
    await click(screen.getByRole("button", { name: fr["nav.applications"] }));

    server.boardDown = true;
    await toggle();
    await open();
    expect(screen.getByRole("alert").textContent).toBe(fr["applications.error"]);
    await click(screen.getByRole("button", { name: new RegExp(`^${fr["applications.toggle.ended"]}`) }));
    server.boardDown = false;
    await act(() => vi.advanceTimersByTimeAsync(4_100));

    expect(screen.queryByRole("alert")).toBeNull();
    expect(pressed()).toEqual([fr["applications.toggle.ended"]]);
    expect(scrolled).toEqual([]);

    await toggle();
    await open();
    expect(pressed()).toEqual([fr["applications.toggle.sent"]]);
    expect(scrolled).toHaveLength(1);
  });

  it("marks it seen", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const server = await start([], { board: { sent: [app()] } });
    server.replies = [aReply()];
    await refresh();

    await click(within(document.querySelector<HTMLElement>("[data-passing]")!).getByRole("button", { name: "Brindille Logistique" }));

    expect(posted("/api/replies/seen")).toEqual([{ ids: [1] }]);
    expect(document.querySelector("[data-passing]")!.textContent).toBe("");
    expect(bell().textContent).toBe("");
  });
});

describe("the card of a new reply", () => {
  const passing = () => document.querySelector<HTMLElement>("[data-passing]")!;
  const wait = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));
  const arrive = async (replies: Reply[], first: Reply[] = []) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const server = await start(first);
    server.replies = replies;
    await refresh();
    return server;
  };

  it("shows for 6 seconds, then leaves the reply behind the bell, not seen", async () => {
    await arrive([aReply()]);
    expect(passing().querySelectorAll("li[data-reply]")).toHaveLength(1);

    await wait(6_100);

    expect(passing().textContent).toBe("");
    expect(bell().textContent).toBe("1");
  });

  it("shows none of the replies there when the page opens", async () => {
    await arrive([aReply()], [aReply()]);

    expect(passing().textContent).toBe("");
  });

  it("is one card with their number for several at once, which opens the panel", async () => {
    await arrive([aReply({ id: 2 }), aReply({ id: 1 })]);

    await click(within(passing()).getByRole("button", { name: fr["notices.new"].replace("{n}", "2") }));

    expect(cards()).toHaveLength(2);
  });

  it("clears it, as in the panel", async () => {
    await arrive([aReply()]);

    await click(within(passing()).getByRole("button", { name: fr["notices.clear"] }));

    expect(passing().textContent).toBe("");
    expect(posted("/api/replies/clear")).toEqual([{ ids: [1] }]);
  });

  it("stays while a failed Confirm says so", async () => {
    const server = await arrive([aReply({ kind: "probable_refusal" })]);
    server.failing = "refusal";

    await click(within(passing()).getByRole("button", { name: fr["applications.refusal.confirm"] }));
    await wait(20_000);

    expect(within(passing()).getByRole("alert").textContent).toBe(fr["applications.refuse_failed"]);
  });
});
