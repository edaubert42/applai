import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { UnseenRefusal } from "../api";
import { fakeApi, reviewRoutes, servicesRoutes } from "../fake-api";
import fr from "../locales/fr.json";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const sure: UnseenRefusal = {
  id: 4,
  company: "Brindille Logistique",
  title: "Agent de transit",
  state: "refused",
  refusal_received_at: "2026-12-01T09:00:00Z",
  quote: "nous ne donnerons pas suite à votre candidature",
  logo: "brindille-logistique.png",
};
const probable: UnseenRefusal = {
  id: 7,
  company: "Pivoine Analytics",
  title: "Chef de quai",
  state: "sent",
  refusal_received_at: "2026-12-02T10:30:00Z",
  quote: "votre profil n’a pas été retenu",
  logo: null,
};

const header = () => within(screen.getByRole("banner"));
const fill = (template: string, values: Record<string, string | number>) =>
  template.replace(/\{(\w+)\}/g, (_, name: string) => String(values[name] ?? ""));

/** The app with the server's list of unseen refusals, which each call to /seen or /refusal shortens. */
function openApp(unseen: UnseenRefusal[], seen: (id: number) => Response = () => new Response(null, { status: 204 })) {
  let list = unseen;
  const leave = (id: number) => {
    list = list.filter((row) => row.id !== id);
    return new Response(null, { status: 204 });
  };
  const calls = fakeApi({
    ...reviewRoutes(),
    ...servicesRoutes(),
    "GET /api/refusals/unseen": () => list,
    "POST /api/applications/4/refusal/seen": () => {
      const answer = seen(4);
      return answer.ok ? leave(4) : answer;
    },
    "POST /api/applications/7/refusal/seen": () => leave(7),
    "POST /api/applications/7/refusal": () => leave(7),
  });
  render(<App />);
  return calls;
}

const chip = (n: number) => header().findByRole("button", { name: fill(fr[n === 1 ? "refusals.chip.one" : "refusals.chip.other"], { n }) });

describe("the header's notice of refusals read in a mail", () => {
  it("counts the unseen refusals and lists each with its company, title, date and quote", async () => {
    openApp([sure, probable]);

    const button = await chip(2);
    expect(button.textContent).toBe("2 refus reçus");
    expect(screen.queryByRole("list", { name: fr["refusals.list"] })).toBeNull();
    fireEvent.click(button);

    const rows = within(screen.getByRole("list", { name: fr["refusals.list"] })).getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    const [first, second] = rows as [HTMLElement, HTMLElement];
    expect(first.textContent).toContain("Brindille Logistique");
    expect(first.textContent).toContain("Agent de transit");
    expect(first.textContent).toContain(sure.quote);
    expect(first.textContent).toContain(new Date(sure.refusal_received_at as string).toLocaleDateString("fr", { day: "numeric", month: "short" }));
    expect(second.textContent).toContain(probable.quote);
  });

  it("shows the company's logo on its row, its initials when it has none", async () => {
    openApp([sure, probable]);
    fireEvent.click(await chip(2));

    const [first, second] = within(screen.getByRole("list", { name: fr["refusals.list"] })).getAllByRole("listitem") as [HTMLElement, HTMLElement];
    expect(within(first).getByRole("img", { name: "Brindille Logistique" }).getAttribute("src")).toBe("/api/logos/brindille-logistique.png");
    expect(within(second).queryByRole("img")).toBeNull();
    expect(within(second).getByText("PA")).toBeTruthy();
  });

  it("takes a row off the list on « Vu », which sends the refusal's date, and the chip follows", async () => {
    const calls = openApp([sure, probable]);
    fireEvent.click(await chip(2));

    const [first] = within(screen.getByRole("list", { name: fr["refusals.list"] })).getAllByRole("listitem");
    fireEvent.click(within(first as HTMLElement).getByRole("button", { name: fr["refusals.seen"] }));

    await header().findByRole("button", { name: fill(fr["refusals.chip.one"], { n: 1 }) });
    const rows = within(screen.getByRole("list", { name: fr["refusals.list"] })).getAllByRole("listitem");
    expect(rows).toHaveLength(1);
    expect(rows[0]?.textContent).toContain("Pivoine Analytics");
    const post = calls.find((call) => call.method === "POST" && call.path === "/api/applications/4/refusal/seen");
    expect(post?.body).toEqual({ received_at: sure.refusal_received_at });
  });

  it("keeps the row and shows an error when « Vu » fails, and a second click retries", async () => {
    let fail = true;
    openApp([sure], () => (fail ? new Response("down", { status: 500 }) : new Response(null, { status: 204 })));
    fireEvent.click(await chip(1));

    fireEvent.click(screen.getByRole("button", { name: fr["refusals.seen"] }));

    expect((await screen.findByRole("alert")).textContent).toBe(fr["refusals.seen_failed"]);
    expect(within(screen.getByRole("list", { name: fr["refusals.list"] })).getAllByRole("listitem")).toHaveLength(1);

    fail = false;
    fireEvent.click(screen.getByRole("button", { name: fr["refusals.seen"] }));

    await waitFor(() => expect(header().queryByRole("button", { name: /refus/i })).toBeNull());
  });

  it("shows no chip with no unseen refusal", async () => {
    const calls = openApp([]);

    await waitFor(() => expect(calls.map((call) => call.path)).toContain("/api/refusals/unseen"));
    await screen.findByRole("heading", { level: 1, name: fr["nav.review"] });
    expect(header().queryByRole("button", { name: /refus/i })).toBeNull();
  });

  it("offers « Confirmer » on a probable refusal, which refuses it and takes it off the list", async () => {
    const calls = openApp([probable]);
    fireEvent.click(await chip(1));

    const row = within(screen.getByRole("list", { name: fr["refusals.list"] })).getByRole("listitem");
    expect(within(row).getByText(fill(fr["applications.refusal.probable"], { quote: probable.quote }))).toBeTruthy();
    fireEvent.click(within(row).getByRole("button", { name: fr["applications.refusal.confirm"] }));

    await waitFor(() => expect(header().queryByRole("button", { name: /refus/i })).toBeNull());
    expect(calls.some((call) => call.method === "POST" && call.path === "/api/applications/7/refusal")).toBe(true);
  });

  it("offers no « Confirmer » on a refusal that is already one", async () => {
    openApp([sure]);
    fireEvent.click(await chip(1));

    expect(screen.queryByRole("button", { name: fr["applications.refusal.confirm"] })).toBeNull();
  });

  it("shows nothing in the demo, which reads no mail", async () => {
    fakeApi({
      ...reviewRoutes(),
      ...servicesRoutes(),
      "GET /api/health": { status: "ok", database_revision: "0001", demo: true },
      "GET /api/refusals/unseen": [sure],
    });
    render(<App />);

    await screen.findByRole("note");
    expect(header().queryByRole("button", { name: /refus/i })).toBeNull();
  });
});
