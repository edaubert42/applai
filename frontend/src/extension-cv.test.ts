// The side panel's CV screen (extension/panel/cv.js), opened by the overview's CV row.
import { afterEach, expect, test, vi } from "vitest";

import { openPanel } from "../../extension/panel.js";
import { APPLAI, attachables, DRAFT, FILE_PAGE, FILES, INTRO, later, names, settle, setup, STATUS, TITLE } from "./tests/extension-panel-fakes";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

type Tab = ReturnType<typeof setup>;
const openCv = (tab: Tab) => tab.view.querySelector<HTMLButtonElement>(".files .name button")?.click();
const onCv = async (tab: Tab) => {
  await openPanel(tab.view);
  await settle();
  openCv(tab);
  await settle(); // its PDF
};
const titleBox = (tab: Tab) => tab.view.querySelector<HTMLInputElement>("input.title");
const introBox = (tab: Tab) => tab.view.querySelector<HTMLTextAreaElement>("textarea.intro");
const type = (box: HTMLInputElement | HTMLTextAreaElement | null, text: string) => {
  (box as HTMLInputElement).value = text;
  box?.dispatchEvent(new Event("input"));
};
const typeTitle = (tab: Tab, text: string) => type(titleBox(tab), text);
const modifyIntro = (tab: Tab) => { // « Modifier » shows once a box is typed in; the title's comes first
  type(introBox(tab), introBox(tab)?.value ?? "");
  tab.buttons("Modifier").at(-1)?.click();
};
const attaches = (tab: Tab) => tab.woken().filter((m) => (m as { type: string }).type === "applai-attach").length;
const changes = (tab: Tab) => [...tab.view.querySelectorAll(".changes li")].map((li) => li.textContent);
const frame = (tab: Tab) => tab.view.querySelector("iframe");
const REFUSED = { status: 409, body: { detail: "The headline holds a contract word." } };
const UNRENDERED = { status: 409, body: { detail: "The CV could not be rendered: cv_over_one_page" } };
const OVER = { status: 409, body: { detail: "The intro takes the CV over one page." } };

test("the overview's CV row opens the CV's screen: its PDF, the title and the intro; « ‹ Tout » comes back; no cv_intro, no intro box", async () => {
  const tab = setup();
  await openPanel(tab.view);
  await settle();
  expect([titleBox(tab), introBox(tab)]).toEqual([null, null]);
  openCv(tab);

  expect([titleBox(tab)?.value, introBox(tab)?.value]).toEqual([TITLE, INTRO]);
  expect([tab.view.querySelector(".answers"), tab.view.querySelector(".files")]).toEqual([null, null]);
  await settle();
  const shown = [frame(tab), introBox(tab)];
  expect(shown[0]?.getAttribute("src")).toContain("/api/applications/42/files/cv#");
  expect(tab.buttons("Modifier")).toEqual([]); // nothing typed yet
  introBox(tab)?.focus();
  type(introBox(tab), "Mon intro en cours.");
  window.dispatchEvent(new Event("focus")); // the page is read again: neither the PDF nor the box leaves its place
  await settle();
  expect([frame(tab), introBox(tab)]).toEqual(shown);
  expect([document.activeElement, introBox(tab)?.value, tab.buttons("Modifier").length]).toEqual([introBox(tab), "Mon intro en cours.", 1]);
  tab.pick("‹ Tout");
  await settle();
  expect(tab.view.querySelector(".answers")).not.toBeNull();
  expect(introBox(tab)).toBeNull();

  const none = setup({ status: { ...STATUS, cv_intro: null } });
  await onCv(none);
  expect([titleBox(none)?.value, introBox(none), none.buttons("Garder").length]).toEqual([TITLE, null, 1]);
});

test("with no CV file listed yet, a « CV » row still opens the title and the intro, with no PDF; with neither, no row", async () => {
  const tab = setup({ status: { ...STATUS, files: FILES.slice(1) } });
  await openPanel(tab.view);
  tab.pick("CV");
  expect([titleBox(tab)?.value, introBox(tab)?.value, tab.view.querySelectorAll("iframe, a").length]).toEqual([TITLE, INTRO, 0]);

  const none = setup({ status: { ...STATUS, files: [], cv_title_line: null, cv_intro: null } });
  await openPanel(none.view);
  expect(none.buttons("CV")).toEqual([]);
});

test("the title and the intro follow copilot's status till typed in; no title line in the status, no title", async () => {
  vi.useFakeTimers();
  let status: unknown = { ...STATUS, filled: null, cv_title_line: "Responsable logistique", cv_intro: "Intro du contrat." }; // the source's
  const tab = setup({ status: () => status });
  await openPanel(tab.view);
  openCv(tab);
  expect([titleBox(tab)?.value, introBox(tab)?.value]).toEqual(["Responsable logistique", "Intro du contrat."]);

  status = { ...STATUS, filled: null }; // CV tailoring ended
  await later(2000);
  expect([titleBox(tab)?.value, introBox(tab)?.value]).toEqual([TITLE, INTRO]);
  typeTitle(tab, "Chargée des flux");
  type(introBox(tab), "Mon intro.");
  status = { ...STATUS, filled: null, cv_title_line: "Autre", cv_intro: "Autre intro." };
  await later(2000);
  expect([titleBox(tab)?.value, introBox(tab)?.value]).toEqual(["Chargée des flux", "Mon intro."]);

  vi.useRealTimers();
  const none = setup({ status: { ...STATUS, cv_title_line: null } });
  await onCv(none);
  expect([none.view.textContent?.includes("Titre"), titleBox(none)]).toEqual([false, null]);
});

test("the CV screen opened before its file is listed shows the PDF once it is; the intro typed in keeps its focus", async () => {
  vi.useFakeTimers();
  let status: unknown = { ...STATUS, filled: null, files: [] };
  const tab = setup({ status: () => status });
  await openPanel(tab.view);
  tab.pick("CV");
  introBox(tab)?.focus();
  type(introBox(tab), "Mon intro.");
  expect(frame(tab)).toBeNull();

  status = { ...STATUS, filled: null }; // the plan lists the CV
  await later(2000);
  await later(0); // its PDF
  expect(frame(tab)?.getAttribute("src")).toContain("/api/applications/42/files/cv#");
  expect([document.activeElement, introBox(tab)?.value]).toEqual([introBox(tab), "Mon intro."]);
});

test("a title posted while the intro is typed leaves the intro its focus, till its answer and after", async () => {
  let answer: (reply: { status: number; body: unknown }) => void = () => {};
  const tab = setup({ titles: [new Promise<{ status: number; body: unknown }>((resolve) => { answer = resolve; })] });
  await onCv(tab);
  typeTitle(tab, "Chargée des flux");
  tab.pick("Modifier");
  introBox(tab)?.focus();
  type(introBox(tab), "Mon intro.");
  expect(document.activeElement).toBe(introBox(tab));
  answer(REFUSED);
  await settle();
  expect(tab.view.textContent).toContain("The headline holds a contract word.");
  expect([document.activeElement, introBox(tab)?.value]).toEqual([introBox(tab), "Mon intro."]);
});

test("the title says « repris de l'offre » only when the offer's title holds it, not one the candidate typed", async () => {
  const headed = async (cv_headline: string | null) => {
    const tab = setup({ draft: { ...DRAFT, title: "Chargée de logistique - Lyon", cv_headline } });
    await onCv(tab);
    return tab.view.querySelector(".box .note")?.textContent;
  };
  expect(await headed(TITLE)).toBe("Titre · repris de l'offre");
  expect(await headed("Responsable des flux")).toBe("Titre");
  expect(await headed(null)).toBe("Titre");
});

test("« Modifier » on the intro posts the text typed once, then the CV is attached in its slot and its preview loaded again", async () => {
  let answer: (reply: { status: number; body: unknown }) => void = () => {};
  const held = new Promise<{ status: number; body: unknown }>((resolve) => { answer = resolve; });
  const tab = setup({ html: FILE_PAGE("CV"), titles: [held] });
  await onCv(tab);
  const before = frame(tab)?.getAttribute("src");
  type(introBox(tab), "  Mon intro. ");
  const modify = tab.buttons("Modifier")[0];
  modify?.click();
  modify?.click(); // a second click while applAI answers posts nothing
  expect(tab.view.textContent).toContain("Envoi à applAI");
  expect(tab.buttons("Modifier")).toEqual([]); // nor the title's: applAI renders one CV at a time
  answer({ status: 204, body: null });
  await settle();
  await settle();

  expect(tab.titled).toEqual([["/api/applications/42/cv/intro", { text: "Mon intro." }]]);
  expect(tab.view.textContent).toContain("Intro modifiée : le CV est refait.");
  expect(tab.view.textContent).toContain("Joint.");
  expect(names(attachables(tab)[0])).toEqual(["CV_Camille_Martin.pdf"]);
  expect([attaches(tab), tab.clicked, tab.submitted]).toEqual([1, [], []]);
  expect([before?.includes("rendered"), frame(tab)?.getAttribute("src")?.includes("?rendered=1")]).toEqual([false, true]);
});

test("an intro refused shows applAI's message, kept with the text on coming back, nothing attached; a retry posts once and attaches once", async () => {
  const tab = setup({ html: FILE_PAGE("CV"), titles: [OVER, "unreachable"] });
  await onCv(tab);
  type(introBox(tab), "Une intro bien trop longue.");
  modifyIntro(tab);
  await settle();

  expect(tab.view.textContent).toContain("The intro takes the CV over one page.");
  tab.pick("‹ Tout");
  await settle();
  openCv(tab);
  expect(tab.view.textContent).toContain("The intro takes the CV over one page.");
  expect([introBox(tab)?.value, attaches(tab)]).toEqual(["Une intro bien trop longue.", 0]);
  modifyIntro(tab);
  await settle();
  expect(tab.view.textContent).toContain("applAI ne répond pas : l'intro n'a pas changé.");
  expect(tab.view.textContent).not.toContain("over one page");
  expect(attaches(tab)).toBe(0);
  modifyIntro(tab);
  await settle();
  await settle();
  expect([tab.titled.length, attaches(tab)]).toEqual([3, 1]);
});

test("a CV rendered again that the page did not take is not said joined, till « Joindre ici » puts it there", async () => {
  const tab = setup({ html: FILE_PAGE("CV") });
  const old = new File(["old"], "CV_Camille_Martin.pdf");
  Object.defineProperty(attachables(tab)[0], "files", { value: [old], configurable: true });
  await onCv(tab);
  tab.chrome.runtime.sendMessage.mockImplementationOnce(async () => "refused");
  type(introBox(tab), "Mon intro.");
  modifyIntro(tab);
  await settle();
  await settle();
  tab.pick("‹ Tout");
  await settle();
  const row = () => [".kind", ":scope > button"].map((part) => tab.view.querySelector(".file")?.querySelector(part)?.textContent);
  expect(row()).toEqual(["CV · ancienne version dans la page", "Joindre ici"]);
  await openPanel(tab.view); // another tab, then back: the page still holds the old one
  await settle();
  expect(row()).toEqual(["CV · ancienne version dans la page", "Joindre ici"]);
  tab.pick("Joindre ici");
  await settle();
  await settle();
  expect(row()).toEqual(["CV · joint", "Aperçu"]);
  expect(attachables(tab)[0]?.files?.[0]).not.toBe(old);
  await openPanel(tab.view);
  await settle();
  expect(row()).toEqual(["CV · joint", "Aperçu"]);
});

test("an attach begun before the CV is rendered again, answered after: the new one refused, the CV is not said joined", async () => {
  const tab = setup({ html: FILE_PAGE("CV") });
  Object.defineProperty(attachables(tab)[0], "files", { value: [new File(["old"], "CV_Camille_Martin.pdf")], configurable: true });
  await onCv(tab);
  let first: (reply: string) => void = () => {};
  tab.chrome.runtime.sendMessage.mockImplementationOnce(() => new Promise((resolve) => { first = resolve; })).mockImplementationOnce(async () => "refused");
  tab.pick("Aperçu");
  await settle();
  tab.pick("Joindre ici");
  await settle();
  tab.pick("Fermer l'aperçu");
  type(introBox(tab), "Mon intro.");
  modifyIntro(tab);
  await settle();
  first("attached"); // the older file, or the new one: the panel cannot tell
  await settle();
  await settle();
  tab.pick("‹ Tout");
  await settle();
  expect([tab.woken().length, tab.view.querySelector(".file .kind")?.textContent]).toEqual([2, "CV · ancienne version dans la page"]);
});

test("the panel opened again while an intro is posted: the late reply draws nothing over it, and the CV is attached once in its own tab", async () => {
  let answer: (reply: { status: number; body: unknown }) => void = () => {};
  const held = new Promise<{ status: number; body: unknown }>((resolve) => { answer = resolve; });
  const tab = setup({ html: FILE_PAGE("CV"), titles: [held] });
  await onCv(tab);
  type(introBox(tab), "Mon intro.");
  modifyIntro(tab);
  await openPanel(tab.view);
  await settle();
  answer({ status: 204, body: null });
  await settle();
  await settle();

  expect([introBox(tab), tab.view.textContent?.includes("Intro modifiée")]).toEqual([null, false]);
  expect([tab.titled.length, attaches(tab), names(attachables(tab)[0])]).toEqual([1, 1, ["CV_Camille_Martin.pdf"]]);
});

test("with several file slots and none picked, the CV's screen says the new CV was not attached", async () => {
  const tab = setup({ html: FILE_PAGE("CV", "Lettre jointe") });
  await onCv(tab);
  type(introBox(tab), "Mon intro.");
  modifyIntro(tab);
  await settle();
  await settle();

  expect(tab.view.textContent).toContain("Choisis un emplacement");
  expect(attachables(tab).map(names)).toEqual([[], []]);
});

const change = (op: string, status = "accepted") => ({ op, status });

test("a new CV rendered while another file is being attached is attached after it, not dropped", async () => {
  const tab = setup({ html: FILE_PAGE("CV") });
  let release: () => void = () => {};
  const busy = new Promise<void>((resolve) => { release = resolve; });
  const send = tab.chrome.runtime.sendMessage.getMockImplementation();
  tab.chrome.runtime.sendMessage.mockImplementationOnce(async (message) => { await busy; return send?.(message); });
  await openPanel(tab.view);
  await settle();
  tab.buttons("Joindre ici")[1]?.click(); // the letter's, still running
  await settle();
  openCv(tab);
  type(introBox(tab), "Mon intro.");
  modifyIntro(tab);
  await settle();
  expect(tab.view.textContent).not.toContain("Joint.");
  release();
  await settle();
  await settle();

  expect(tab.woken().map((m) => (m as { slot: string }).slot)).toEqual(["cover_letter", "cv"]);
  expect(names(attachables(tab)[0])).toEqual(["CV_Camille_Martin.pdf"]);
  expect(tab.view.textContent).toContain("Joint.");
});

test("after an intro edit the changes are read again; a read that fails is said, and the next edit reads them", async () => {
  let reads: unknown = { ...DRAFT, cv_changes: [change("reorder")] };
  const tab = setup({ draft: () => { if (reads === "unreachable") throw new TypeError("Failed to fetch"); return reads; } });
  await onCv(tab);
  reads = "unreachable";
  modifyIntro(tab);
  await settle();
  await settle();
  expect(tab.view.textContent).toContain("Changements non relus");
  expect(changes(tab)).toEqual(["Compétences réordonnées"]);

  reads = { ...DRAFT, cv_changes: [change("reorder"), change("intro")] };
  modifyIntro(tab);
  await settle();
  await settle();
  expect(changes(tab)).toEqual(["Compétences réordonnées", "Intro adaptée"]);
  expect(tab.view.textContent).not.toContain("Changements non relus");
  expect(tab.titled).toHaveLength(2);
});

test("an intro edited while variants are still being written shows its change", async () => {
  let reads: unknown = DRAFT;
  const tab = setup({ draft: () => reads, asks: [new Promise<never>(() => {})] });
  await openPanel(tab.view);
  await settle();
  tab.pick("Pourquoi Northwind ?");
  await settle();
  tab.pick("3 variantes"); // never answered
  tab.pick("‹ Tout");
  await settle();
  openCv(tab);
  reads = { ...DRAFT, cv_changes: [change("intro")] };
  modifyIntro(tab);
  await settle();
  await settle();

  expect(changes(tab)).toEqual(["Intro adaptée"]);
});

test("two edits whose re-reads overlap: the older one, answered last, does not put its changes back", async () => {
  let release: (draft: unknown) => void = () => {};
  let reads: unknown = DRAFT;
  const tab = setup({ draft: () => reads });
  await onCv(tab);
  reads = new Promise((resolve) => { release = resolve; });
  modifyIntro(tab);
  await settle();
  reads = { ...DRAFT, cv_changes: [change("intro")] };
  modifyIntro(tab);
  await settle();
  await settle();
  release({ ...DRAFT, cv_changes: [change("reorder")] });
  await settle();

  expect([tab.titled.length, changes(tab)]).toEqual([2, ["Intro adaptée"]]);
});

test("the CV's screen says it is tailored to the offer and links its PDF, the new one after an edit", async () => {
  const tab = setup();
  await onCv(tab);
  const link = () => tab.view.querySelector<HTMLAnchorElement>("a.voir");
  expect(tab.view.textContent).toContain("adapté à l'offre");
  expect([link()?.textContent, link()?.getAttribute("href")]).toEqual(["Ouvrir le PDF", `${APPLAI}/api/applications/42/files/cv`]);
  modifyIntro(tab);
  await settle();
  await settle();
  expect(link()?.getAttribute("href")).toContain("?rendered=1");
});

test("the CV's screen ends on what a change does; a CV with nothing to change does not say it", async () => {
  const says = "Après un changement, le CV est refait en PDF et rejoint dans la page.";
  const tab = setup();
  await onCv(tab);
  expect(tab.view.lastElementChild?.textContent).toBe(says);
  vi.unstubAllGlobals();
  const fixed = setup({ status: { ...STATUS, cv_title_line: null, cv_intro: null } });
  await onCv(fixed);
  expect(fixed.view.textContent).toContain("adapté à l'offre");
  expect(fixed.view.textContent).not.toContain(says);
});

test("the draft's CV changes show in words, one line each, the rejected ones left out; none, no section", async () => {
  const two = setup({ draft: { ...DRAFT, cv_changes: [{ ...change("reorder"), new_items: ["Python", "Airflow", "dbt", "Docker"] }, { ...change("reword"), new_text: "Piloté un entrepôt." }, change("drop", "rejected")] } });
  await onCv(two);
  expect(two.view.textContent).toContain("Ce qui a changé pour cette offre");
  expect(changes(two)).toEqual(["Compétences réordonnéesPython, Airflow, dbt", "Point reformuléPiloté un entrepôt."]);

  const others = setup({ draft: { ...DRAFT, cv_changes: [change("drop"), change("intro", "edited")] } });
  await onCv(others);
  expect(changes(others)).toEqual(["Point retiré", "Intro adaptée"]);

  // an intro the last render dropped (over one page) is not in the CV
  for (const warning of ["cv_intro_over_one_page", "cv_change_left_out: cv_intro_over_one_page"]) {
    const none = setup({ draft: { ...DRAFT, cv_warning: warning, cv_changes: [change("intro")] } });
    await onCv(none);
    expect(none.view.textContent).not.toContain("Ce qui a changé");
    expect(changes(none)).toEqual([]);
  }
});

test("« Modifier » on the title posts the text typed; applAI renders the CV again and the panel attaches it to the CV slot, once", async () => {
  const tab = setup({ html: FILE_PAGE("CV") });
  await onCv(tab);
  typeTitle(tab, "  Chargée des flux ");
  tab.pick("Modifier");
  await settle();
  await settle();

  expect(tab.titled).toEqual([["/api/applications/42/cv/headline", { text: "Chargée des flux" }]]);
  expect(tab.view.textContent).toContain("Titre modifié");
  expect(names(attachables(tab)[0])).toEqual(["CV_Camille_Martin.pdf"]);
  expect([attaches(tab), tab.clicked, tab.submitted]).toEqual([1, [], []]);
});

test("a title refused by a rule shows applAI's reason; nothing is attached and the box keeps the text", async () => {
  const tab = setup({ html: FILE_PAGE("CV"), titles: [REFUSED] });
  await onCv(tab);
  typeTitle(tab, "Stage - Chargée de logistique");
  tab.pick("Modifier");
  await settle();

  expect(tab.view.textContent).toContain("The headline holds a contract word.");
  expect([names(attachables(tab)[0]), attaches(tab)]).toEqual([[], 0]);
  expect(titleBox(tab)?.value).toBe("Stage - Chargée de logistique");
});

test("a render that fails shows the failure, attaches nothing; the same edit again posts once more and attaches once", async () => {
  const tab = setup({ html: FILE_PAGE("CV"), titles: [UNRENDERED, "unreachable"] });
  await onCv(tab);
  typeTitle(tab, "Chargée des flux");
  tab.pick("Modifier");
  await settle();
  expect(tab.view.textContent).toContain("cv_over_one_page");
  tab.pick("Modifier");
  await settle();
  expect(tab.view.textContent).toContain("applAI ne répond pas : le titre n'a pas changé.");
  expect(attaches(tab)).toBe(0);

  tab.pick("Modifier");
  await settle();
  await settle();
  expect(tab.titled).toHaveLength(3);
  expect([names(attachables(tab)[0]), attaches(tab)]).toEqual([["CV_Camille_Martin.pdf"], 1]);
});

test("« Garder » posts the keep once, a second click while applAI answers posts nothing; nothing is attached", async () => {
  let answer: (reply: { status: number; body: unknown }) => void = () => {};
  const kept = new Promise<{ status: number; body: unknown }>((resolve) => { answer = resolve; });
  const tab = setup({ html: FILE_PAGE("CV"), titles: [kept] });
  await onCv(tab);
  tab.pick("Garder");
  tab.pick("Garder"); // still answering: no button, nothing posted
  answer({ status: 204, body: null });
  await settle();

  expect(tab.titled).toEqual([["/api/applications/42/cv/headline/keep", null]]);
  expect(tab.view.textContent).toContain("Titre gardé.");
  expect(attaches(tab)).toBe(0);
});
