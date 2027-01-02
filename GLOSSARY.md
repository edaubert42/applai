# applAI

applAI prepares job applications with a pipeline of agents while the candidate keeps control at every level. This glossary fixes the words used in code, docs and UI (French UI labels in parentheses).

## People and things applied to

**Candidate**:
The person whose applications applAI prepares. Owns a profile and makes every decision at the gates.
_Avoid_: User (except for accounts and authentication), applicant

**Offer** (« Offre »):
A job posting found by the watch, identified by its official URL.
_Avoid_: Job, listing, posting, opportunity

**Company fact** (« Faits sur l'entreprise »):
One precise thing the company did or does that matters for the job (a client project, a product, a way of working), with the sentence that says it and its page. A cover letter opens on one and cites it (`C1`). It says nothing about the candidate: a **Fact** does.
_Avoid_: Company info, company news, fact (alone)

**Company contact** (« Contact avec l'entreprise »):
A person of a company, or a recruiter for it, who wrote to the candidate or invited them about a job there, whatever applAI knows of it.
_Avoid_: Exchange (recorded on a sent application), lead

**Application** (« Candidature »):
Everything applAI prepares for one candidate on one offer, from the moment the offer is accepted until it is sent or dropped.
_Avoid_: Submission, dossier, file

**Response rate** (« Taux de retour »):
The share of the applications sent over a period that got a response: an exchange with the company (« Échange », a person there is in touch with the candidate, without an interview), a refusal or an interview. Each send counts once, at the furthest point it reached: an interview (even refused later), else a refusal, else an exchange, else no response. An acknowledgment of receipt is not a response.
_Avoid_: Reply rate, conversion rate, success rate

**ATS**:
The hiring platform that hosts an offer's application form (Ashby, Lever, Workday…).
_Avoid_: Job board, portal

**Form**:
The application form of an offer on its ATS: its fields, their types, which are required, their options.
_Avoid_: Questionnaire, page

**To finalize** (« À finaliser »):
The toggle of the Applications screen holding the applications neither sent nor dropped, whoever's turn it is.
_Avoid_: In progress, waiting

**Sent** (« Envoyées »):
The toggle holding the sent applications with no refusal, interview or exchange recorded, and not archived.
_Avoid_: Submitted

**In process** (« En process »):
The toggle holding the sent applications with an interview or an exchange recorded, neither refused nor archived.
_Avoid_: Interviewing, pipeline

**Ended** (« Terminées »):
The toggle holding the applications that are over: refused, dropped or archived. Archived is a sent application the candidate stopped with `Archive`, still sent and counted as such, or an offer of the old workflow with no Notion status.
_Avoid_: Closed (for an application), done

**Interview round** (« Étape »):
One meeting or exercise of the company's hiring process on a sent application, with its kind, date, person and link, planned until the candidate says it is done or cancelled, or a mail of the company cancels it. A fact about the application, never a **Stage**, which is applAI's own work.
_Avoid_: Stage, step

**Prep sheet** (« Fiche de préparation »):
What the candidate reads before an interview round, prepared once it is planned: what the round checks, each requirement of the offer matched by facts or said to be a gap, the likely questions and what to ask. It never turns a gap into an experience.
_Avoid_: Briefing, cheat sheet, notes

**Training** (« Entraînement »):
What the candidate does on an interview round before it: applAI asks one question at a time, from the prep sheet, from the candidate, or marked to work on in another round, and gives feedback on each answer. It gives no score: the candidate alone marks a question ready or to work on.
_Avoid_: Mock interview, simulation, practice, exercise (a kind of round)

**Attempt** (« Essai »):
One answer of the candidate to a question of the training, kept with its date and its feedback. A new attempt never replaces an earlier one.
_Avoid_: Try, version, answer (alone: an application's)

**Debrief** (« Bilan », « Comment ça s'est passé ? »):
What the candidate notes after an interview round: the questions asked, what went well, what was hard, and what comes next. The next prep sheet of the application starts from it, and its hard questions join those to work on. The candidate's own words, never a **Fact**: no sentence cites it.
_Avoid_: Feedback (the training's), notes, retrospective, report

## The pipeline

**Stage**:
One step an application goes through: watch, triage, form capture, drafting, filling, review, send.
_Avoid_: Step, phase, task

**Watch** (« Veille »):
The stage that finds new offers in the candidate's sources.
_Avoid_: Scraping, crawl, monitoring

**Source**:
A place the watch reads offers from: a career page, a mailbox of job alerts, a job network, a tracker.
_Avoid_: Feed, channel

**Triage** (« Tri »):
The stage that scores an offer against the profile and gives its reasons and doubts.
_Avoid_: Sorting, filtering, matching

**Form capture** (« Relevé »):
The stage that reads a form and lists its fields without filling anything.
_Avoid_: Scan, parse, extraction

**Drafting** (« Rédaction »):
The stage that writes the answers to open questions and the cover letter.
_Avoid_: Generation, writing

**CV tailoring** (« Adaptation du CV »):
The part of drafting where an agent adapts a copy of the CV to the offer (title line, intro, photo, bullets reordered, and reworded or dropped when the candidate turns it on), each change checked by code.
_Avoid_: CV generation, CV customization, resume tailoring

**Filling** (« Remplissage »):
The stage that enters the application into the form, without sending it.
_Avoid_: Autofill, submission

**Review** (« Relecture »):
The stage where an agent checks the filled form against the offer and the profile and lists problems.
_Avoid_: QA, check, verification (reserved for the candidate's part)

**Trace**:
The record of every agent run on an application: model, duration, tokens, estimated cost.
_Avoid_: Log, history

## Control

**Level** (« Niveau »):
One of the four things the candidate controls: the offer, the answers, the form, the full application.
_Avoid_: Tier, layer, step

**Gate**:
The point where a level waits for the candidate's decision.
_Avoid_: Checkpoint, approval, validation step

**Label**:
A decision the candidate records at a gate, with its optional reason.
_Avoid_: Annotation, feedback, rating

**Correction**:
A label that changes or rejects what an agent produced (a declined offer, an edited or rejected answer, a fixed field).
_Avoid_: Fix, edit (as a noun), error

**Correction rate**:
The share of labels at a level that are corrections, over a sliding window.
_Avoid_: Error rate, accuracy

**Autonomy**:
The state of a level whose gate passes on its own because its correction rate is low enough.
_Avoid_: Automation, auto mode

**Insights** (« Insights »):
The tab that shows every number about the agents, starting with each level's correction rate and whether it has autonomy.
_Avoid_: Stats, analytics, Control (for the tab)

**Final validation** (« Validation finale »):
The candidate's decision that a full application is ready to send.
_Avoid_: Approval, sign-off

**Send authorization**:
The candidate's permission for applAI to send one specific application after final validation.
_Avoid_: Auto-submit, consent

**Fast apply** (« Candidature express »):
A send authorization the candidate gives in advance, on the offer, for that one application: applAI passes its gates on its own while it is clean, and stops at the first problem.
_Avoid_: Express apply, one-click apply, quick apply

**Copilot** (« Copilote »):
The path where the candidate, on an offer open in Chrome, asks applAI to fill it there, edits it in the page and sends it themselves; what they changed is recorded as corrections.
_Avoid_: Assistant mode, manual mode, autopilot

**Take over** (« Reprendre la main »):
The candidate takes an application back from the agents, at any moment, in the tab they work in: their run ends, the application becomes copilot's there, and the candidate sends it themselves. Distinct from resume, which puts applAI back to work.
_Avoid_: Take back, reclaim

**Resume** (« Reprendre », « Reprendre la candidature »):
The candidate has applAI go on with an application that stopped, or bring back its filled form.
_Avoid_: Restart, continue

**By hand** (« À la main »):
The path where the candidate adds an offer by its URL to apply to it themselves, outside applAI, which only generates the texts; no agent runs on the application. It holds until the candidate resumes the application, which is then copilot's for good and keeps its texts. Distinct from copilot, which fills the candidate's tab.
_Avoid_: Self-apply, offline application

**Autosend**:
Sending without a send authorization, allowed only once the full-application level has autonomy.
_Avoid_: Auto-apply

**Notice** (« Notification »):
One problem waiting in the panel behind the header's bell, under Incidents (« Incidents »): a service red or orange, or an error of the last scan, one card per service, until the candidate clears it or it ends.
_Avoid_: Alert (a job alert), warning

**Reply** (« Réponses »):
What a company said in a mail about an application (an interview, an exchange, a refusal or a probable refusal), on its own card behind the header's bell, above the notices, until the candidate clears it. An acknowledgment of receipt is none.

## The candidate's data

**Profile** (« Profil »):
Everything applAI knows about the candidate: identity, base answers, base letters, targets, experiences, facts, rules.
_Avoid_: Account, CV, resume

**Base letter** (« Lettre de base »):
The candidate's own cover letter in one language, `letter/cover_letter_<lang>.md` in the data directory, that gives Drafting its tone and what the middle paragraph tells, never the opening nor the ending; it is not a fact.

**Experience**:
One job, internship or project in the candidate's past, detailed enough to answer questions about it.
_Avoid_: Position, role, job (for past work)

**Fact** (« Fait », `#F12`):
One numbered statement about the candidate that agents are allowed to write. Every drafted sentence cites one, or a **Company fact** in a cover letter.
_Avoid_: Claim, data point, info

**Fact status**:
Whether a fact is validated, still to confirm, or forbidden.
_Avoid_: State, approval

**Diffusion**:
Where a fact may appear: anywhere, in applications only, or never.
_Avoid_: Visibility, privacy level

**Validated sentence** (« Phrase validée »):
A sentence in the candidate's own words, approved for reuse as is.
_Avoid_: Template, snippet

**Target**:
What the candidate is looking for: roles, contract types in priority order, locations, salary.
_Avoid_: Preferences, criteria, goals

## Evaluation

**Bench** (« Bench »):
The fixed set of cases every agent version is measured on.
_Avoid_: Test suite, evals, benchmark

**Bench case**:
One input with its expected result: an offer with its label, a fake form with its filled state, an attack with its expected refusal.
_Avoid_: Fixture, sample

**Version**:
One configuration of the pipeline (prompts, models, split into agents), measured on the bench as a whole.
_Avoid_: Release, build

**Replay** (« Rejeu »):
Running the app on recorded traces instead of live models, as in the public demo.
_Avoid_: Mock, simulation
