// The side panel on the page of an offer accepted whose application copilot has not taken: the offer as
// applAI knows it (copilot's status, its offer), and where its form stands. It reads nothing in the
// page and sends nothing (ADR 0003).
import { APPLAI, h, offerCard, tags } from "../popup.js";

const LINES = { // by the offer's form; the second: whether applAI is where to go on
  looked_for: ["applAI cherche le formulaire."],
  opening: ["applAI a trouvé le formulaire et l'ouvre."],
  not_found: ["applAI n'a pas trouvé le formulaire : colle son adresse dans applAI.", true],
  closed: ["Le site a fermé cette offre : aucun formulaire ne s'ouvre."],
  prepared: ["applAI prépare cette candidature : suis-la dans applAI.", true],
  failed: ["applAI n'a pas pu préparer cette candidature : ouvre applAI pour voir pourquoi.", true],
};

export function offerNodes(status) {
  const { offer } = status, [line, link] = LINES[offer.form], triaged = offer.score !== null;
  const list = (title, texts) => texts.length > 0 && [h("h2", {}, title), h("ul", { class: "points" }, texts.map((text) => h("li", {}, text)))];
  return [
    offerCard({ ...offer, tags: triaged ? tags(status) : "" }),
    h("p", { class: "note lock" }, line),
    link && h("div", { class: "actions" }, h("a", { class: "voir", href: APPLAI, target: "_blank", rel: "noopener" }, "Ouvrir applAI")),
    triaged && h("p", { class: "score" }, `Score ${offer.score}/100`),
    list("La mission", offer.mission),
    list("Pour", offer.pros.map(({ text }) => text)),
    list("Contre", offer.cons.map(({ text }) => text)),
  ];
}
