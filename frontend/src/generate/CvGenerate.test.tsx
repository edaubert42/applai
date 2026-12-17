import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { applicationsRoutes, fakeApi, reviewRoutes, servicesRoutes } from "../fake-api";
import en from "../locales/en.json";
import fr from "../locales/fr.json";

const pdf = () =>
  new Response(new Blob(["%PDF-1.7"], { type: "application/pdf" }), {
    headers: { "Content-Disposition": 'attachment; filename="CV_Camille_Martin.pdf"' },
  });

let downloads: { href: string; download: string }[];

beforeEach(() => {
  downloads = [];
  Object.assign(URL, { createObjectURL: () => "blob:http://localhost/cv", revokeObjectURL: () => {} });
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
    downloads.push({ href: this.href, download: this.download });
  });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  Reflect.deleteProperty(URL, "createObjectURL");
  Reflect.deleteProperty(URL, "revokeObjectURL");
});

/** Opens the Générer tab with GET /api/cv answered by each reply in turn; the URLs asked are returned. */
async function openBlock(replies: (() => Response)[], language: "fr" | "en" = "fr") {
  fakeApi({ ...reviewRoutes(), ...servicesRoutes(), ...applicationsRoutes() });
  const inner = fetch;
  const urls: URL[] = [];
  let asked = 0;
  vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), "http://localhost");
    if (url.pathname !== "/api/cv") return inner(input, init);
    urls.push(url);
    return Promise.resolve(replies[Math.min(asked++, replies.length - 1)]!());
  });
  render(<App />);
  if (language === "en") {
    fireEvent.click(screen.getByRole("button", { name: fr["nav.settings"] }));
    fireEvent.click(screen.getByRole("button", { name: fr["language.en"] }));
  }
  const words = language === "en" ? en : fr;
  fireEvent.click(screen.getByRole("button", { name: words["nav.generate"] }));
  const title = (await screen.findByRole("combobox", { name: words["settings.cv.title"] })) as HTMLInputElement;
  return { words, title, urls };
}

const query = (url: URL) => Object.fromEntries(url.searchParams);

describe("the CV block of the Générer tab", () => {
  it.each(["fr", "en"] as const)("suggests the titles and sends a suggested one with the other three fields, in %s", async (language) => {
    const { words, title, urls } = await openBlock([pdf], language);

    expect(screen.getByRole("heading", { level: 2, name: words["settings.cv"] })).toBeTruthy();
    const list = document.getElementById(title.getAttribute("list") as string) as HTMLDataListElement;
    const suggested = Array.from(list.options).map((option) => option.value);
    expect(suggested).toHaveLength(12);
    expect(suggested).toContain("Forward Deployed Engineer");
    expect(suggested).toContain("Ingénieur IA");
    fireEvent.change(title, { target: { value: "Applied AI Engineer" } });
    fireEvent.change(screen.getByLabelText(words["settings.cv.contract"]), { target: { value: "internship" } });
    fireEvent.change(screen.getByLabelText(words["settings.cv.lang"]), { target: { value: "en" } });
    fireEvent.click(screen.getByRole("checkbox", { name: words["settings.cv.photo"] }));
    fireEvent.click(screen.getByRole("button", { name: words["settings.cv.download"] }));

    await waitFor(() => expect(downloads).toHaveLength(1));
    expect(urls.map(query)).toEqual([{ title: "Applied AI Engineer", contract: "internship", lang: "en", photo: "true" }]);
    expect(downloads[0]).toEqual({ href: "blob:http://localhost/cv", download: "CV_Camille_Martin.pdf" });
  });

  it("sends a typed title that is not in the list, with the defaults of the other fields", async () => {
    const { words, title, urls } = await openBlock([pdf]);

    fireEvent.change(title, { target: { value: "Ingénieur MLOps" } });
    fireEvent.click(screen.getByRole("button", { name: words["settings.cv.download"] }));

    await waitFor(() => expect(downloads).toHaveLength(1));
    expect(urls.map(query)).toEqual([{ title: "Ingénieur MLOps", contract: "permanent", lang: "fr", photo: "false" }]);
  });

  it("downloads nothing until a title is typed", async () => {
    const { words, title, urls } = await openBlock([pdf]);

    expect((screen.getByRole("button", { name: words["settings.cv.download"] }) as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(title, { target: { value: "  " } });

    expect((screen.getByRole("button", { name: words["settings.cv.download"] }) as HTMLButtonElement).disabled).toBe(true);
    expect(urls).toEqual([]);
  });

  it("says in French why a refused title is refused, downloads nothing, and renders again on the next click", async () => {
    const refused = () => Response.json({ detail: "The title over 45 characters." }, { status: 422 });
    const { words, title, urls } = await openBlock([refused, pdf]);
    fireEvent.change(title, { target: { value: "AI Engineer" } });

    fireEvent.click(screen.getByRole("button", { name: words["settings.cv.download"] }));
    const alert = await screen.findByRole("alert");

    expect(alert.textContent).toBe(fr["settings.cv.title_refused"]);
    expect(downloads).toEqual([]);
    fireEvent.click(screen.getByRole("button", { name: words["settings.cv.download"] }));
    await waitFor(() => expect(downloads).toHaveLength(1));
    expect(urls).toHaveLength(2);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows a render that failed in French, downloads nothing, and renders again on the next click", async () => {
    const failed = () => Response.json({ detail: "headlines.internship: no headline" }, { status: 500 });
    const { words, title, urls } = await openBlock([failed, pdf]);
    fireEvent.change(title, { target: { value: "AI Engineer" } });

    fireEvent.click(screen.getByRole("button", { name: words["settings.cv.download"] }));
    const alert = await screen.findByRole("alert");

    expect(alert.textContent).toBe(fr["settings.cv.error"]);
    expect(within(document.body).queryByText(/headlines/)).toBeNull();
    expect(downloads).toEqual([]);
    expect((screen.getByRole("button", { name: words["settings.cv.download"] }) as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: words["settings.cv.download"] }));
    await waitFor(() => expect(downloads).toHaveLength(1));
    expect(urls).toHaveLength(2);
  });
});
