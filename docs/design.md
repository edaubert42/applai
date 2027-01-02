# Design

The validated mockup, written down. The tokens live in `frontend/src/shared/lib/theme.ts`; `frontend/src/index.css` turns them into Tailwind classes (`bg-surface`, `text-muted`, `rounded-card`…), and Tailwind's own palette is off.

## Tokens

| Token | Dark | Light | Use |
|---|---|---|---|
| `background` | `#0F1014` | `#EDF2FB` | page |
| `surface` | `#1D2029` | `#FFFFFF` | header, cards |
| `raised` | `#292D3A` | `#E3EBF9` | navigation track, hover |
| `border` | `#444B5E` | `#BFCDE6` | card and header borders, the score ring's track |
| `outline` | `#5E677D` | `#8FA3C7` | button outlines |
| `text` | `#FFFFFF` | `#0F1014` | body text |
| `muted` | `#B3BAC8` | `#4A5468` | secondary text |
| `primary` / `on-primary` | `#0A6CFF` / `#FFFFFF` | same | current pill, main action |
| `link` | `#7CB8FF` | `#0650C4` | links, focus ring |
| `plus` on `plus-bg`, `plus-border` | `#5CF598` on `#083D20`, `#1FC662` | `#075F2C` on `#C9F7DA`, `#1FC662` | a point in the offer's favour |
| `minus` on `minus-bg`, `minus-border` | `#FFA199` on `#561512`, `#FF5246` | `#A3180F` on `#FFDAD6`, `#FF5246` | a point against |
| `unknown` on `unknown-bg`, `unknown-border` | `#FFCB3D` on `#0F1014`, `#D99A1C` | `#6E4A00` on `#FFF0C2`, `#F0A900` | a doubt |
| `status-green`, `status-orange`, `status-red` | `#2BE07A`, `#FFCB3D`, `#FF6B61` | `#1FC662`, `#F0A900`, `#E0443C` | a service's light in Réglages, the score ring, the Glassdoor stars, the exchanges in the columns of the sends; never text |
| `score` | `#2E86FF` | `#0A6CFF` | the score ring from 75 |
| `selected` | `#14264A` | `#FFFFFF` | the selected offer's row |

The light theme keeps the dark theme's hues. Every text token reaches 4.5:1 on each background it is drawn on, in both themes; `frontend/src/shared/lib/theme.test.ts` checks it. The extension's `popup.css` copies the dark theme's values.

**Score**: a ring filled to the score, the number in its middle in `text`, on a `border` track, its inside transparent. `score` from 75, `status-green` from 65, `status-orange` from 55, `muted` below. 72 px in a card's header, 52 px in a row and a compact header.

**Gradient, glow and shadow** (`frontend/src/index.css`), a slight glow at night and a slight blue shadow by day:

| Where | Dark | Light |
|---|---|---|
| Blue pill (the current choice, the main action), background | `linear-gradient(#0A6CFF, #0056D6)` | same |
| Blue pill, shadow; none when disabled | `inset 0 1px 0 #7CB8FF55, 0 2px 8px -3px #0A6CFF66` | `0 3px 8px -4px #0A6CFF66` |
| Selected offer's row | `0 0 0 2px #4C9BFF, 0 0 22px -6px #0A6CFF80` | `0 0 0 2px #0A6CFF, 0 8px 22px -12px #0A6CFF66` |
| Score ring | `drop-shadow(0 0 5px <ring colour at 35 %>)` | none |
| Pour, Contre | `0 0 26px -14px` in `plus-border`, `minus-border` | none |
| Other rows of À revoir, the offer's card, the scan bar | none | `0 8px 26px -16px #1A56B066` |

- Font: Figtree, self-hosted (`@fontsource-variable/figtree`), never from a CDN.
- Radius: pills `999px` (`rounded-pill`), cards `32px` (`rounded-card`), blocks `20px` (`rounded-block`).
- Touch targets: at least 44 px (`min-h-11`).

## Layout

- **Header** on `surface`: the applAI mark (an A in a `primary` rounded square) and its name; in the middle, the pill navigation on a `raised` track, the current page's pill in `primary`. On the right, a bell with the number of replies and notices not seen; its panel lies over the page: Replies, a card per company's reply with its logo and its kind's mark (a word, an icon and its colour in the sends' chart, the same mark as on the application's row), then Incidents, a card per service with its logo, a dot in the state's color and no red text. With the panel closed, a new one shows its card at the top right for 6 seconds (one card with their number for several), with no animation.
- **Réglages**, one column of 860 px: an Apparence block (a sun for Jour, a moon for Nuit) and a separate Langue block, each a pill pair with the current one in `primary`; then, per category, one block per service, like those two: its logo (40 px), its name (under it, on one line, an agent's model and, when not green, what to do), and on the right its state as a coloured light with a halo, the words as its accessible name and tooltip.
- **Pages**: Offres / Offers, Candidatures / Applications, Insights, Réglages / Settings. Each has its title.
- **Insights**, one column of 860 px: the section Autonomie, one `surface` block per level (offer, answers, form, full application): its name, a bar of its correction rate on `raised` with a mark at the threshold, « 8 % · 24 vérifiées » in `muted`, and a pill « Autonome » (`plus`), « Tu vérifies » (`unknown`) or « Pas encore assez » (`muted` on `raised`).
  Below it, the section Coût: five figures (offers read, applications prepared, sent, estimated total, cost per application prepared), a line « 1,4 retouche par candidature, 0,09 $ », then one block per agent and model, most expensive first, with a bar of its cost; Triage adds its cost per offer read.
  Below it, the section Bench: one block per measured Triage model from `bench/results/triage.json` (model, cases and date, recall bar against its threshold, precision, cost per offer), or « Aucune mesure pour l’instant. » / « No measure yet. » when empty.
- **Settings**: dark and French by default; the candidate's choice is kept in `localStorage`.
- **Strings**: all in `frontend/src/locales/{fr,en}.json`; the lint fails on a literal string in JSX.

## To review screen

From top to bottom, in a `max-width` column on `background`:

- **Scan status bar**, a `surface` block (`rounded-block`): a dot (green after a clean scan, red after one with errors), the last scan's time, the number of new offers, the next scan's time and the LinkedIn reads left today; the errors in `minus`, with a link when the fix is the candidate's (reconnect the mailbox). On the right, the pill button "Chercher les offres": outlined and disabled with the time left ("dans 18 min") after a clean scan, `primary` and enabled otherwise.
- **Views**: three pill tabs on a `surface` track, the current one in `primary`, each with its count ("À revoir · 7", "Plus tard · 2", "Écartées · 23"); on the right, the sort: "Par date" (newest first, the default) or "Par score".
- **Rows** (À revoir): a column of rows at the left, 420 px wide, and the selected offer's card in a panel at the right (below the rows on a phone); the screen is at most 1400 px wide. An offer is a row on `surface` (`rounded-block`, 12 px apart): the logo or initials (40 px); the company as a small uppercase `link` eyebrow, followed by its Glassdoor rating (a star in `status-orange` and « 4,3 » in `unknown`) when one was read; the title; under it the source's logo, the offer's age in `muted` and the contract type as a small pill; the score ring. The first row is selected (on `selected`, also when hovered) and its card shows in the panel; opening an offer does not move the list. A click on a row, or ↑/↓, selects it and the panel follows. A decision removes the row and selects the next one (the one above when it was the last). → is Intéressé and ← opens "Pas intéressé" inside the panel; ↓ moves to the next offer and is no longer Plus tard, which keeps its button. With no offer left the panel says "Aucune offre ici." Under the rows, in `muted`: "Clavier : ↑ ↓ choisir une offre · → intéressé · ← pas intéressé · 1 à 9 pour la raison".
- **Cards**: the card in the panel of À revoir (sticky, no taller than the screen: its decision buttons stay at the bottom while the rest scrolls), and every card of Plus tard, which keeps its one scrolling column, 28 px apart. A card is a `surface` block (`rounded-card`, 28 px padding) holding, 22 px apart:
  - a **header frame** on `raised` with a `border` line (radius 22 px): the logo, or the company's initials on a pastel square (56 px, radius 16 px); above the job title (24 px, semibold), the company as an uppercase `link` eyebrow (13 px) and, after a thin `outline` line, its Glassdoor rating: five stars in `status-orange` on `outline`, each filled to its share of the rating, the rating and « Glassdoor » in `muted`, the whole a link to the company's page; the score ring on the right. Under them the tags as small pills on `background`, each with its mark and the colours of its kind: `+` in `plus`, `−` in `minus`, `?` in `unknown`. Last line, in `muted`, led by the source's logo: "Vue dans une alerte WTTJ, il y a 2 jours · Voir l'offre d'origine" (a link).
  - **L'entreprise**: an uppercase `muted` label (13 px), then a paragraph.
  - **La mission**: the same label, then a bulleted list.
  - **Pour** and **Contre** side by side, each `flex: 1 1 280px` so they stack on a phone: Pour on `plus-bg` with a `plus-border` line, title "+ Pour" in `plus`; Contre on `minus-bg` with a `minus-border` line, title "− Contre" in `minus`, each point led by its mark (`−` in `minus`, `?` in `unknown`).
  - **Three buttons** on one row that wraps, 52 px high: "← Pas intéressé" outlined, "↓ Plus tard" on `raised`, "Intéressé →" in `primary`.
- Under the cards of Plus tard, centred in `muted`: "Clavier : → intéressé · ← pas intéressé · 1 à 9 pour la raison".

**Not interested** turns the card into: the header frame, smaller; "Pas intéressé : pourquoi ?" and "Une raison au moins. C'est elle qui apprend quelque chose au Triage."; the eight reasons as pill toggles, each with its key (1 Entreprise, 2 Mission, 3 Expérience, 4 Compétences, 5 Salaire, 6 Lieu, 7 Offre expirée, 8 Autre), a chosen one in `primary`; a labelled text area "Préciser (facultatif)"; "Annuler" as a link-coloured text button and "Enregistrer · Entrée" in `primary`, disabled until a reason is chosen. Below: "Touches 1 à 8 : choisir une raison · Entrée : enregistrer · Échap : annuler".

**Écartées** lists one row per offer on `surface` (`rounded-block`): the initials (40 px, on `raised`), the title and under it "company · place · contract · source" in `muted`, the rule or the score as a `raised` pill ("Premier tri : « Senior » dans le titre", "Score 28 : …"), and an outlined "Repêcher" button in `link`. Above the list: the title "Offres écartées" and "Par le premier tri ou par un score bas. Repêcher une offre, c'est corriger le Triage."

## Applications screen

One column in a `max-width` of 860 px, also at 390 px. Under the strip, four toggles, one chosen, and only its applications on screen, one row each, the latest change first:

| Toggle | Its applications |
|---|---|
| "À finaliser" (the first time) | not sent nor dropped, your turn or not |
| "Envoyées" | sent |
| "En process" | with an interview, then with an exchange |
| "Terminées" | refused, then dropped, then archived |

The bar is the period's pills (`raised` track, the chosen one a blue pill), as wide as the column, four equal parts, two by two when the column is too narrow, each with its count in a small pill. "En process" and "Terminées" give each status a small `muted` heading with its count ("Refus · 2") and leave out an empty one. A toggle with no application says so in `muted`. The choice is kept, as the period's is. A row that changes status joins its new toggle's count and the choice stays; the panel of a sent application stays open then, and closes on another choice.

Above the toggles, under the « Contrat » filter, a strip on `surface` says how the search goes. Three pills choose the period: "7 derniers jours" (default; "Depuis le début" in the demo), "1 mois" (30 days) and "Depuis le début" (from the first send), in whole local days, today included, and the choice is kept. Four figures follow, each with a line under it: "Envoyées" (the sends of the period, "depuis le 14 déc."), "Taux de retour" ("1 réponse"), "Taux de refus" ("1 refus") and "Taux d'entretien" (one decimal at most, "0 entretien"). A rate is "–" when the period has no send. The strip counts the applications of applAI with a send date that match the filter, not the old workflow's, so the toggles' counts below may be higher. It is not there before the first send, and it leaves the rows below as they are.

Under the figures, after a `border` line, the columns: one per day over 7 days (« Envois par jour »), one per week from Monday over a month and since the start (« Envois par semaine »), one per month once that is more than 12 weeks (« Envois par mois »), an empty one showing 0. A column is 24 px wide and stacks, from the bottom and 2 px apart, Entretien (`score`), Refus (`minus-border`), Échange (`status-orange`) and Sans réponse (`outline`), its total above and its day under the baseline (« lun. 14 », « 14 déc. », « déc. »). The legend, on the title's line, gives each part's count. Under the columns, in `muted`, when there are some: « 4 autres refus reçus sur la période, pour des envois plus anciens. », a refusal dated by its mail, else by its move, and never one of an application that had an interview.

"Entretiens", in "En process": the sent applications with an interview recorded. Their rows show the pill "Entretien", the line "Entretien noté le 16 déc." in the style of the acknowledgment's, and the buttons "Annuler l'entretien" and "Refus". A sent row, and the panel of a sent application, have "Entretien" beside "Refus". One click, no confirmation: the undo is the safety. A refused row keeps the line and has neither button.

A row with interview rounds shows, in place of that pill, line and undo, the pill "Étape 2 sur 3" in `link`, a bar of one segment per round not cancelled (6 px high: done in `status-green`, current in `score`, to come in `border`), then one line: in bold what `process` says, then in `muted` the current round's kind and how many are done, so the colour is never the only sign. In bold: the date and time in the browser's time zone ("jeudi 14 janv., 10:00 – 11:00", or "jusqu'au …" for a deadline), "À planifier", "À noter" (with "cliquez sur « Fait » si l'étape a eu lieu", its date, and that button first on the row) or "En attente" ("réponse de la société attendue"). "Entretiens" lists the rounds to come first, the nearest on top, then to record, to schedule, waiting, and the rows without a round. A refused row keeps its pill, the rank, the bar, the kind and the count, with nothing in bold.

The panel of a sent application has "Entretiens" as its first tab, the one it opens on when there are rounds. Its header says "En process · étape 2 sur 3" in place of the date while there is a current round. The rounds are a timeline: a line joins one circle per round, a check in `status-green` once done, the rank on `score` for the current one, the rank outlined for one to come, "–" for a cancelled one. Each round shows its circle, its kind, its status as a pill ("Fait" in `plus`, "À noter" and "À planifier" in `unknown`, "Prévu" in `link`, "Annulé" in `muted`), its date, person and link, then "Fait" and "Annulé" (one click each, or "Repasser à « Prévu »" to undo it), "Modifier" and "Supprimer" (asked first). "Ajouter une étape" opens the form under the list; Escape closes it, and a failed save keeps what was typed and says why in `minus`. Refused, the list has no button. Under 1024 px the panel goes below the rows.

Under a round, its prep sheet, unfolded for the current round: "Fiche de préparation", then one block (`rounded-block`) each for "Ce que cette étape vérifie", "Atouts" (on `plus-bg`), "Lacunes" (on `unknown-bg`), "Questions probables" and "À demander", with a small uppercase label. A fact is a chip on `raised`, its text on hover. A gap says "Demandé dans l'offre, absent de vos faits. Dites-le simplement.", or names the fact to confirm that would cover it. Above it, one line says the sheet is being prepared, is not prepared, or why the last one failed (`minus`), an older sheet staying below; "Refaire la fiche" is there while the round is planned.

"Entraînement", on a round not cancelled, takes the place of the timeline until "Retour aux entretiens". From top to bottom: "Question 2 sur 6" and the language of the questions (two pills, the current one a blue pill); one segment per question, a button to go to it, drawn as a row's rounds are (`status-green` once it has its feedback or is ready); the question between « », under "Alex Perrin vous demande", with a pill when it comes from another round or the candidate. Then either the answer being typed ("Votre réponse · Essai 2", about how long it takes to say on the right) or the last attempt: the answer, "Ce qui marche" (on `plus-bg`), "À corriger" (on `unknown-bg`) and "Une version plus forte", its facts as the prep sheet's chips. A passage no fact covers is quoted with "n'est dans aucun de vos faits validés", then what the fact beside it says. "Comparer", beside each earlier attempt, sets it at the left of the last one. Last, the marks "Prête" and "À travailler", then "Question suivante" and "Réessayer". Escape never closes it with an answer typed.

"Comment ça s'est passé ?", the debrief of a round, takes the place of the timeline as the training does. "Fait" opens it, from the row too (the panel opens on it), and so does its button on a round held, on a refused application as well. Its blocks: "Les questions posées", one box per question, a new empty one always last, with a pill "À travailler" beside each (`unknown` once pressed); "Ce qui a bien marché" and "Ce qui a coincé" side by side; "La suite", three pills, one chosen at most: "Une autre étape" (its kind and date, and the planned round it fills when there is one), "J'attends leur réponse" (the day they gave), "Refus". Refused, "La suite" is not there. Under them, what saving changes, then "Enregistrer" and "Plus tard", which keeps what is typed. A failed save says why in `minus`; a debrief saved elsewhere meanwhile shows on `unknown-bg`, with "Garder le mien" and "Reprendre celui-ci". Once the day the company gave has passed, the row's line says so after "En attente".

"Échanges", after "Entretiens" there: the sent applications with an exchange with the company recorded and no interview. Their rows show the pill "Échange", the line "Échange avec la société depuis le 16 déc." and the buttons "Entretien", "Annuler l'échange" and "Refus". A sent row, and its panel, have "Échange" after "Entretien". A row in "Entretiens" or "Refus" keeps the line and has neither exchange button. An exchange counts as a response in "Taux de retour".

`Archive`, after `Refused` in the menu of a sent row and in the panel of a sent application, is for a hiring process the candidate stops. It opens the panel that asks why, as a drop's, with every reason optional and Enter saving with none. The application leaves "Sent" or "In process" for "Ended", stays counted in the strip, its row shows the reasons and its panel the date, the reasons and the note. `Undo archive` replaces `Archive`, in one click. Archived, the rounds are listed but not changed, as on a refused one, and `Interview` and `Exchange` are not offered.

A row is the **Écartées** row: a `surface` block (`rounded-block`) holding the company's initials (40 px), the job title and under it the company in `muted`, the state as a `raised` pill, the date of the last change in `muted`, and an outlined "Voir l'offre" link in `link`. An offer the old workflow handles has one row too, where its Notion status says: "Envoyées", "En process" with the mark "Entretien" or "Échange", or "Terminées" with the mark "Refus" (without a status, among the archived). Its date is the day it was sent and its menu only opens the offer. It has no row when an application of applAI sent the same day has the same company and title, unless Notion says a reply that application does not have: then both show. The row wraps on a phone.
