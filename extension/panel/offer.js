// The side panel on the page of an offer accepted whose application copilot has not taken: the offer as
// applAI knows it (copilot's status, its offer), and where its form stands. It reads nothing in the
// page and sends nothing (ADR 0003).
import { APPLAI, h, offerCard, tags } from "../popup.js";
import { t } from "../texts.js";

const lines = () => ({ // by the offer's form; the second: whether applAI is where to go on
  looked_for: [t("offer.form.looked_for")],
  opening: [t("offer.form.opening")],
  not_found: [t("offer.form.not_found"), true],
  closed: [t("offer.form.closed")],
  prepared: [t("offer.form.prepared"), true],
  failed: [t("offer.form.failed"), true],
});

export function offerNodes(status) {
  const { offer } = status, [line, link] = lines()[offer.form], triaged = offer.score !== null;
  const list = (title, texts) => texts.length > 0 && [h("h2", {}, title), h("ul", { class: "points" }, texts.map((text) => h("li", {}, text)))];
  return [
    offerCard({ ...offer, tags: triaged ? tags(status) : "" }),
    h("p", { class: "note lock" }, line),
    link && h("div", { class: "actions" }, h("a", { class: "voir", href: APPLAI, target: "_blank", rel: "noopener" }, t("offer.open_applai"))),
    triaged && h("p", { class: "score" }, t("offer.score", { n: offer.score })),
    list(t("offer.mission"), offer.mission),
    list(t("offer.pros"), offer.pros.map(({ text }) => text)),
    list(t("offer.cons"), offer.cons.map(({ text }) => text)),
  ];
}
