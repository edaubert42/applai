import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type { Applications, Row } from "../api";
import { aRow, applicationsRoutes, fakeApi, reviewRoutes, servicesRoutes, type Call } from "../fake-api";
import fr from "../locales/fr.json";

const URL_ADDED = "https://jobs.example.org/pivoine-analytics/data-engineer";

/** A fictional by-hand application of the list: not sent, not dropped. */
function byHand(overrides: Partial<Row> = {}): Row {
  return aRow({
    id: 7,
    offer_id: 7,
    url: URL_ADDED,
    title: "Data engineer H/F",
    company: "Pivoine Analytics",
    state: "created",
    origin: "manual",
    by_hand_at: "2026-12-05T09:30:00Z",
    language: "fr",
    cv_title: "Data engineer",
    ...overrides,
  });
}

const pdf = () => new Response(new Blob(["%PDF-1.7"], { type: "application/pdf" }));
/** The by-hand application's CV: the one its check kept while the choice is the one checked. */
const cv = (title: string, lang: string) =>
  `GET /api/applications/7/cv?${new URLSearchParams({ title, contract: "permanent", lang, photo: "false" })}`;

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

/** Opens the Générer tab; board is what GET /api/applications answers, each time it is asked. */
async function openTab(board: () => Partial<Applications>, routes: Record<string, unknown> = {}) {
  const calls = fakeApi({
    ...reviewRoutes(),
    ...servicesRoutes(),
    ...applicationsRoutes(),
    "GET /api/applications": () => applicationsRoutes(board())["GET /api/applications"],
    ...routes,
  });
  render(<App />);
  fireEvent.click(screen.getByRole("button", { name: fr["nav.generate"] }));
  await screen.findByRole("heading", { level: 2, name: fr["settings.cv"] });
  return calls;
}

const urlField = () => screen.getByRole("textbox", { name: fr["generate.url"] }) as HTMLInputElement;
const add = () => fireEvent.click(screen.getByRole("button", { name: fr["generate.add"] }));
const post = (calls: Call[]) => calls.filter((call) => call.method === "POST").map((call) => call.body);
const fill = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

describe("the Générer tab", () => {
  it("shows at once the list Applications already read, then what a new read says", async () => {
    let answer: (board: Applications) => void = () => {};
    const pending = new Promise<Applications>((resolve) => (answer = resolve));
    const board = (title: string) => applicationsRoutes({ in_progress: [byHand({ title })] })["GET /api/applications"];
    let asked = 0;
    fakeApi({
      ...reviewRoutes(), ...servicesRoutes(), ...applicationsRoutes(),
      "GET /api/applications": () => (asked++ ? pending : board("Cariste")),
    });
    render(<App />);
    fireEvent.click(screen.getByRole("button", { name: fr["nav.applications"] }));
    await screen.findByRole("heading", { level: 3, name: "Cariste" });

    fireEvent.click(screen.getByRole("button", { name: fr["nav.generate"] }));

    expect(screen.getByRole("button", { name: /Cariste/ })).toBeTruthy();
    answer(board("Magasinier"));
    expect(await screen.findByRole("button", { name: /Magasinier/ })).toBeTruthy();
  });

  it("lists the by-hand applications not sent nor dropped, newest first, with title and company", async () => {
    await openTab(() => ({
      in_progress: [
        byHand({ id: 1, title: "Cariste", company: "Brindille Logistique", by_hand_at: "2026-12-01T09:00:00Z" }),
        byHand({ id: 2, title: "Magasinier", company: "Acme Robotics", by_hand_at: "2026-12-04T09:00:00Z" }),
        aRow({ id: 3, title: "Pas à la main" }),
      ],
      waiting: [byHand({ id: 4, title: "Préparateur", company: "Brindille Logistique", by_hand_at: "2026-12-03T09:00:00Z" })],
      sent: [byHand({ id: 5, title: "Envoyée", state: "sent", sent_outside: true })],
      dropped: [byHand({ id: 6, title: "Abandonnée", state: "dropped" })],
    }));

    const list = within(await screen.findByRole("list", { name: fr["generate.list"] }));

    expect(list.getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "MagasinierAcme Robotics",
      "PréparateurBrindille Logistique",
      "CaristeBrindille Logistique",
    ]);
  });

  it("adds a URL, lists it, and opens its page with the CV title prefilled and the language of the offer", async () => {
    let added = false;
    const calls = await openTab(() => ({ in_progress: added ? [byHand()] : [] }), {
      "POST /api/by-hand": () => {
        added = true;
        return Response.json({ application_id: 7, title: "Data engineer H/F", company: "Pivoine Analytics", language: "fr", cv_title: "Data engineer" }, { status: 201 });
      },
    });
    fireEvent.change(urlField(), { target: { value: ` ${URL_ADDED} ` } });

    add();
    const item = await screen.findByRole("button", { name: /Data engineer H\/F/ });

    expect(post(calls)).toEqual([{ url: URL_ADDED }]);
    expect(urlField().value).toBe("");
    fireEvent.click(item);
    expect(screen.getByRole("heading", { level: 2, name: "Data engineer H/F" })).toBeTruthy();
    expect(screen.getByText("Pivoine Analytics")).toBeTruthy();
    expect(screen.getByRole("link", { name: fr["applications.offer"] }).getAttribute("href")).toBe(URL_ADDED);
    expect((screen.getByLabelText(fr["generate.language"]) as HTMLSelectElement).value).toBe("fr");
    expect((screen.getByRole("combobox", { name: fr["settings.cv.title"] }) as HTMLInputElement).value).toBe("Data engineer");
    fireEvent.click(screen.getByRole("button", { name: fr["correct.back"] }));
    expect(await screen.findByRole("list", { name: fr["generate.list"] })).toBeTruthy();
  });

  it("asks for the offer's text on a 422, adds with it, and keeps what was typed when a call fails", async () => {
    const answers = [
      () => Response.json({ detail: "unreadable" }, { status: 422 }),
      () => Response.json({ detail: "boom" }, { status: 500 }),
      () => Response.json({ application_id: 7, title: "Stage data", company: "Pivoine Analytics", language: "fr", cv_title: null }, { status: 201 }),
    ];
    let added = false;
    const calls = await openTab(() => ({ in_progress: added ? [byHand({ title: "Stage data", cv_title: null })] : [] }), {
      "POST /api/by-hand": () => {
        const answer = answers.shift()!();
        added = answer.status === 201;
        return answer;
      },
    });
    fireEvent.change(urlField(), { target: { value: URL_ADDED } });

    add();
    expect((await screen.findByRole("alert")).textContent).toBe(fr["generate.unreadable"]);
    fill(fr["generate.title"], "Stage data");
    fill(fr["generate.company"], "Pivoine Analytics");
    fill(fr["generate.text"], "Vous construirez les pipelines de données.");
    add();
    expect((await screen.findByRole("alert")).textContent).toBe(fr["generate.error"]);

    expect(urlField().value).toBe(URL_ADDED);
    expect((screen.getByLabelText(fr["generate.title"]) as HTMLInputElement).value).toBe("Stage data");
    expect((screen.getByLabelText(fr["generate.text"]) as HTMLTextAreaElement).value).toBe("Vous construirez les pipelines de données.");
    add();
    await screen.findByRole("button", { name: /Stage data/ });

    const pasted = { url: URL_ADDED, title: "Stage data", company: "Pivoine Analytics", text: "Vous construirez les pipelines de données." };
    expect(post(calls)).toEqual([{ url: URL_ADDED }, pasted, pasted]);
    expect(screen.queryByLabelText(fr["generate.text"])).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("says the offer already has an application on a 409, adds nothing and keeps the URL", async () => {
    const taken = { taken: { offer_id: 3, application_id: 9, state: "sent", title: "Cariste", company: "Brindille Logistique" } };
    await openTab(() => ({}), { "POST /api/by-hand": () => Response.json({ detail: taken }, { status: 409 }) });
    fireEvent.change(urlField(), { target: { value: URL_ADDED } });

    add();
    const alert = await screen.findByRole("alert");

    expect(alert.textContent).toBe("Cette offre a déjà une candidature : Cariste, Brindille Logistique");
    expect(urlField().value).toBe(URL_ADDED);
    expect(screen.queryByRole("list", { name: fr["generate.list"] })).toBeNull();
  });

  it("defaults the language of the page to the offer's, and the CV title to empty when it has none", async () => {
    await openTab(() => ({ in_progress: [byHand({ language: "en", cv_title: null })] }));

    fireEvent.click(await screen.findByRole("button", { name: /Data engineer H\/F/ }));

    expect((screen.getByLabelText(fr["generate.language"]) as HTMLSelectElement).value).toBe("en");
    expect((screen.getByRole("combobox", { name: fr["settings.cv.title"] }) as HTMLInputElement).value).toBe("");
  });

  it("sends the language chosen on the page with the CV request, and has no language choice of its own", async () => {
    await openTab(() => ({ in_progress: [byHand()] }), { [cv("Data engineer", "en")]: pdf });
    fireEvent.click(await screen.findByRole("button", { name: /Data engineer H\/F/ }));

    expect(screen.queryByLabelText(fr["settings.cv.lang"])).toBeNull();
    fireEvent.change(screen.getByLabelText(fr["generate.language"]), { target: { value: "en" } });
    fireEvent.click(screen.getByRole("button", { name: fr["settings.cv.download"] }));

    await waitFor(() => expect(downloads).toHaveLength(1));
  });
});
