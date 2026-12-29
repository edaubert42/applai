// The side panel's files on a site that uploads a file as soon as it is chosen, then empties or hides
// its input (extension/panel/files.js): the page shows the file's name beside its button.
import { afterEach, expect, test, vi } from "vitest";

import { openPanel } from "../../extension/panel.js";
import { seenFiles } from "../../extension/panel/page.js";
import { attachables, FILE_PAGE, FILES, joindre, later, settle, setup, STATUS } from "./tests/extension-panel-fakes";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const CV = FILES[0]!.name, LETTER = FILES[1]!.name;
const BUTTON = '<input type="file" hidden><button type="button">Parcourir…</button>';
// A form whose CV block holds the site's button and what the site says it took, another field beside it.
const TAKEN = (said = "", elsewhere = "", control = BUTTON) => `<form>
  <div><label>CV</label><div>${control}</div><span class="said">${said}</span></div>
  <div><label for="town">Ville</label><input id="town"></div>
  ${elsewhere}
  <button type="submit">Envoyer</button></form>`;
const LOADED = `<b>${CV}</b> Correctement chargé`;
const CV_ONLY = { ...STATUS, files: [FILES[0]] };
const EARLY = { ...STATUS, state: "form_captured", filled: null, files: [{ ...FILES[0], attached: false }] };
const HIDDEN = "Ce site cache sa case : ouvre l'aperçu, enregistre le PDF, puis choisis-le avec le bouton du site.";

type Tab = ReturnType<typeof setup>;
const kinds = (tab: Tab) => [...tab.view.querySelectorAll(".file .kind")].map((k) => k.textContent);
const buttons = (tab: Tab) => [...tab.view.querySelectorAll(".file > button")].map((b) => b.textContent);
const site = (tab: Tab, said: string) => { tab.page.querySelector(".said")!.innerHTML = said; }; // the site's own redraw
const reads = (tab: Tab) => tab.chrome.scripting.executeScript.mock.calls.filter(([call]) => call.func.name === "readForm").length;
const opened = async (options: Parameters<typeof setup>[0]) => {
  const tab = setup(options);
  await openPanel(tab.view);
  await settle();
  return tab;
};
const timed = async (options: Parameters<typeof setup>[0]) => {
  vi.useFakeTimers({ toFake: ["setTimeout"] });
  const tab = setup(options);
  await openPanel(tab.view);
  await later(0);
  return tab;
};

test("the site took the CV and emptied its input, its name beside the button: « CV · joint » with « Aperçu », no click", async () => {
  const tab = await opened({ status: CV_ONLY, html: TAKEN(LOADED, "", '<input type="file">') });

  expect([kinds(tab), buttons(tab)]).toEqual([["CV · joint"], ["Aperçu"]]);
});

test("the file chosen with the site's button while the panel is open is seen within 2 s; the reads then stop, the box keeps its focus", async () => {
  const tab = await timed({ status: CV_ONLY, html: TAKEN() });
  expect(kinds(tab)).toEqual(["CV · pas dans la page"]);
  tab.pick("Pourquoi Northwind ?");
  await later(0);
  const box = tab.view.querySelector("textarea")!;
  box.focus();
  const before = reads(tab);
  await later(4000);
  expect([reads(tab) - before >= 2, document.activeElement === box]).toEqual([true, true]); // read again, nothing drawn

  site(tab, LOADED);
  await later(2000);
  const seen = reads(tab);
  await later(10_000);
  expect(reads(tab)).toBe(seen);
  tab.pick("‹ Tout");
  await later(0);
  expect([kinds(tab), buttons(tab)]).toEqual([["CV · joint"], ["Aperçu"]]);
});

test("the file removed in the page is no longer said joined, nor « Joint. », and the reads begin again", async () => {
  const tab = await timed({ status: CV_ONLY, html: TAKEN(LOADED) });
  site(tab, "");
  window.dispatchEvent(new Event("focus"));
  await later(0);
  expect(kinds(tab)).toEqual(["CV · pas dans la page"]);

  site(tab, LOADED);
  await later(2000);
  expect(kinds(tab)).toEqual(["CV · joint"]);

  const attached = await timed({ status: CV_ONLY, html: FILE_PAGE("CV") });
  joindre(attached);
  await later(0);
  expect(attached.view.textContent).toContain("Joint.");
  Object.defineProperty(attachables(attached)[0], "files", { value: [], configurable: true });
  window.dispatchEvent(new Event("focus"));
  await later(0);
  expect(attached.view.textContent).not.toContain("Joint.");
});

test.each<[string, string, string?]>([
  ["a sentence elsewhere", "", `<div><p>Votre ancien envoi : ${CV} est archivé.</p></div>`],
  ["a link elsewhere", "", `<nav><a href="#">${CV}</a></nav>`],
  ["a script and a style", `<script>"${CV}"</script><style>/* ${CV} */</style>`],
  ["hidden text", `<span hidden>${CV}</span>`],
  ["a longer name, .bak", `${CV}.bak`],
  ["a longer name, Mon_", `Mon_${CV}`],
  ["the letter's name in the CV's block", `${LETTER} Correctement chargé`],
])("not « joint »: %s", async (_, said, elsewhere) => {
  const tab = await opened({ status: CV_ONLY, html: TAKEN(said, elsewhere) });

  expect(kinds(tab)[0]).toBe("CV · pas dans la page");
});

// jsdom computes a style only in its window's own document.
test("seenFiles reads no text the page's style hides", () => {
  document.body.innerHTML = `<div><button>Parcourir</button><span style="display: none">${CV}</span>
    <span style="visibility: hidden">${LETTER}</span></div><div style="display: none"><input type="file"><span>${CV}</span></div>`;

  expect(seenFiles(null, [CV, LETTER])).toEqual({ seen: [], chooser: true });
});

test("a CV rendered again since the page took it still reads « ancienne version dans la page »", async () => {
  const tab = setup({ status: CV_ONLY, html: TAKEN(LOADED) });
  tab.session["copilot-renewed:7:42:cv"] = { fills: 0 };
  await openPanel(tab.view);
  await settle();

  expect(kinds(tab)).toEqual(["CV · ancienne version dans la page"]);
});

test.each<[string, object, string, string]>([
  ["before the fill is planned, a site's button", EARLY, TAKEN(), "CV · pas dans la page"],
  ["before the fill is planned, no place for a file", EARLY, TAKEN("", "", ""), "CV · aucun emplacement dans la page"],
  ["planned without the CV", { ...STATUS, files: [{ ...FILES[0], attached: false }] }, TAKEN(), "CV · non joint, le site garde le sien"],
])("%s: its own line", async (_, status, html, line) => {
  const tab = await opened({ status, html });

  expect(kinds(tab)).toEqual([line]);
});

test.each([
  ["a button beside it", BUTTON],
  ["an element around it", '<span class="btn">Parcourir…<input type="file" hidden></span>'],
])("no file input shown, %s to choose a file: « Joindre ici » says how by hand and offers « Aperçu », until the file is there", async (_, control) => {
  const tab = await timed({ status: CV_ONLY, html: TAKEN("", "", control) });
  joindre(tab);
  await later(0);
  expect(tab.view.querySelector(".file .note")?.textContent).toBe(HIDDEN);
  expect(tab.buttons("Aperçu")).toHaveLength(1);
  expect(tab.woken()).toEqual([]);
  tab.pick(CV); // the CV's screen: a new CV is not put in this page by applAI
  await later(0);
  expect([tab.view.textContent?.includes(HIDDEN), tab.view.textContent?.includes("rejoint dans la page")]).toEqual([true, false]);
  tab.pick("‹ Tout");
  await later(0);

  site(tab, LOADED);
  await later(2000);
  expect([kinds(tab), tab.view.textContent?.includes(HIDDEN)]).toEqual([["CV · joint"], false]);
});

test.each([
  ["nothing", ""],
  ["a block to add", '<button type="button">Ajouter une expérience</button>'],
  ["the site's offers", '<button type="button">Parcourir les offres</button>'],
  ["a leaflet", '<button type="button">Télécharger la brochure</button>'],
  ["a link", '<a href="#">Choisir un fichier</a>'],
  ["a hidden button", '<button type="button" hidden>Choisir un fichier</button>'],
])("no button to choose a file (%s): « Aucun emplacement de fichier dans la page »", async (_, control) => {
  const tab = await opened({ status: EARLY, html: TAKEN("", "", control) });
  joindre(tab);
  await settle();

  expect(tab.view.querySelector(".file .note")?.textContent).toBe("Aucun emplacement de fichier dans la page");
});

test("the page read fails once: the panel stays as it was and reads again", async () => {
  const tab = await timed({ status: CV_ONLY, html: TAKEN() });
  const run = tab.chrome.scripting.executeScript.getMockImplementation()!;
  tab.chrome.scripting.executeScript.mockRejectedValue(new Error("Cannot access"));
  await later(2000);
  expect(kinds(tab)).toEqual(["CV · pas dans la page"]);

  tab.chrome.scripting.executeScript.mockImplementation(run);
  site(tab, LOADED);
  await later(2000);
  expect(kinds(tab)).toEqual(["CV · joint"]);
});

const ONLY = (beside: string) => `<form><div><div>${BUTTON}</div>${beside}</div></form>`;
test.each([
  ["a refusal on its line", TAKEN(`${CV} : fichier trop volumineux`)],
  ["a refusal beside it", TAKEN(`<span>${CV}</span><div>Échec de l'envoi</div>`)],
  ["a sentence, upload-only form", ONLY(`<p>Votre ancien envoi : ${CV} est archivé.</p>`)],
  ["a sentence around a bold name", ONLY(`<p>Exemple de nom : <b>${CV}</b></p>`)],
  ["a link, upload-only form", ONLY(`<div><a href="/ancien">${CV}</a></div>`)],
  ["a link drawn as a button", ONLY(`<div><a href="/ancien" role="button">${CV}</a></div>`)],
  ...["Taille dépassée", "Format non valide", "Fichier corrompu", "Le fichier n'est pas accepté", "File size exceeded", "Veuillez réessayer",
    "Le fichier ne peut pas être envoyé", "Le fichier n'est pas un PDF", "File type isn't supported", "Can’t be uploaded",
    "Le fichier n'a pu être envoyé", "Vos fichiers n'ont pu être chargés", "Le fichier ne peut être envoyé", "Le fichier n'est plus disponible",
    "Vous n'avez pas joint un PDF", "Pas de CV valide", "Pas de CV conforme", "Pas de CV lisible", "You don't have a resume attached", "Le fichier ne peut être lu", "Le fichier ne peut être ajouté", "Le fichier ne peut être déposé", "File cannot be overwritten", "Pas de CV lisible. Réessayer ?", "Pas de CV lisible, réessayer ?", "Le fichier ne peut plus être envoyé", "Le fichier n'est pas plus lisible", "You don't have a resume attached, try again?", "Le fichier ne peut être envoyé : plus de 5 Mo", "You don't have permission", "File was not uploaded"]
    .map((refusal): [string, string] => [`« ${refusal} » beside it`, TAKEN(`<span>${CV}</span><div>${refusal}</div>`)]),
  ["an alert in other words", TAKEN(`<span>${CV}</span><div role="alert">Seuls les PDF passent</div>`)],
  ["an error in other words", TAKEN(`<span>${CV}</span><div class="upload-Error">10 Mo, le site en prend 5</div>`)],
  ...["kbd", "abbr", "q", "file-name", "button"]
    .map((tag): [string, string] => [`a sentence, the name in <${tag}>`, ONLY(`<p>Exemple de nom : <${tag}>${CV}</${tag}></p>`)]),
])("not « joint »: %s", async (_, html) => {
  const tab = await opened({ status: CV_ONLY, html });

  expect(kinds(tab)).toEqual(["CV · pas dans la page"]);
});

test("the name with its label, size and « Supprimer » is « joint »", async () => {
  const tab = await opened({ status: CV_ONLY, html: ONLY(`<ul><li>Fichier : ${CV} (125 Ko) <button type="button">Supprimer</button></li></ul>`) });

  expect(kinds(tab)).toEqual(["CV · joint"]);
});

test.each([
  ["a hint of what the site takes", `<span>${CV}</span><p>Formats acceptés : PDF, DOCX. Ne doit pas dépasser 5 Mo (non obligatoire)</p>`],
  ...["La taille ne peut pas dépasser 5 Mo", "Ce champ n'est pas obligatoire", "Please don't exceed 5 MB",
    "N'oubliez pas de joindre votre lettre", "Vous n'avez pas de CV ?", "Pas plus de 5 Mo", "Don't forget your cover letter", "Do not forget your cover letter",
    "La taille ne peut excéder 5 Mo", "La taille ne peut être supérieure à 5 Mo", "La taille ne peut pas être supérieure à 5 Mo", "It cannot be larger than 5 MB", "Vous n'avez pas de lettre de motivation ?", "Vous n'avez pas de CV à jour ?", "Le fichier ne peut faire plus de 5 Mo", "Le fichier ne peut pas être plus grand que 5 Mo", "Le CV ne peut contenir plus d'une page", "Le CV ne peut contenir plus de 2 pages", "Le CV ne peut pas contenir plus de 2 pages", "You don't have a resume yet?", "You don't have a resume?", "Must not exceed 5 MB", "Cover letter not required"]
    .map((hint): [string, string] => [`the hint « ${hint} »`, `<span>${CV}</span><p>${hint}</p>`]),
  ["an alert that it took it", `<div role="alert">${CV} chargé avec succès</div>`],
  ["an error not shown", `<span>${CV}</span><div class="error" hidden>Ce champ manque</div>`],
  ["its own element", `<file-name>${CV}</file-name>`],
  ["a button of its own", `<button type="button">${CV}</button>`],
])("still « joint »: %s", async (_, said) => {
  const tab = await opened({ status: CV_ONLY, html: TAKEN(said) });

  expect(kinds(tab)).toEqual(["CV · joint"]);
});

test.each([
  ["a link with the role of a button", '<a href="#" role="button">Choisir un fichier</a>'],
  ["a link around the input", '<a href="#">Parcourir…<input type="file" hidden></a>'],
])("%s chooses a file: said by hand, and the name beside it is « joint »", async (_, control) => {
  const tab = await timed({ status: CV_ONLY, html: TAKEN("", "", control) });
  joindre(tab);
  await later(0);
  expect(tab.view.querySelector(".file .note")?.textContent).toBe(HIDDEN);

  site(tab, LOADED);
  await later(2000);
  expect(kinds(tab)).toEqual(["CV · joint"]);
});

test("a timed read begun while « Joindre ici » reads the page does not discard that read", async () => {
  const tab = await timed({ status: EARLY, html: TAKEN("", "", "") });
  tab.page.querySelector("form div div")!.innerHTML = '<input type="file">'; // the site draws its input late
  const run = tab.chrome.scripting.executeScript.getMockImplementation()!;
  const held: (() => void)[] = [];
  tab.chrome.scripting.executeScript.mockImplementation((call) =>
    call.func.name === "readForm" ? new Promise((done) => held.push(() => done(run(call)))) : run(call));
  joindre(tab);
  await later(2000); // the timed read begins, and is not answered yet
  expect(held).toHaveLength(2);
  held[0]!();
  await later(0);

  expect(tab.woken()).toHaveLength(1);
});

test("a name in a shadow root, shown through a slot, beside a <style>: « joint »", async () => {
  const tab = setup({ status: EARLY, html: `<form><site-upload><span>${CV}</span></site-upload><button type="submit">Envoyer</button></form>` });
  tab.page.querySelector("site-upload")!.attachShadow({ mode: "open" }).innerHTML =
    `<style>span::after { content: "${LETTER}" }</style><div><button type="button">Choisir un fichier</button><slot></slot></div>`;
  await openPanel(tab.view);
  await settle();

  expect(kinds(tab)).toEqual(["CV · joint"]);
});
