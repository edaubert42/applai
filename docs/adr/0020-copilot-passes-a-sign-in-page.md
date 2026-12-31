# On copilot, a sign-in page is passed with Google by one click, or by the candidate in the same tab

On copilot, code reads and fills the candidate's tab (ADR 0019). Many forms first ask to sign in (Workday on every offer), and ADR 0011 has the candidate sign in in another tab, since the lock cancels every submit: the fill stops there. Checked on a real Workday site on 18 December 2026: the sign-in page shows a « Sign in with Google » button and no password field until « Sign in with email » is clicked; one scripted `click()` on it went to Google and back and left the tab signed in in about 4 s, with no screen to answer. So a sign-in page no longer stops a copilot application (owner, #1043, 18 Dec 2026). This amends ADR 0011, for copilot tabs only:

- **Google, by one click.** The extension's read says `google_sign_in` when the page shows a Google sign-in control: Workday's `button[data-automation-id="GoogleSignInButton"]`, else a button or link labelled « Sign in with Google », « Continue with Google », « Se connecter avec Google » or « Continuer avec Google ». applAI answers `google`, once per application: it keeps the click before the extension makes it, and a second one is refused. The extension clicks that control, once. It never acts on a Google page, never types in a password field, never ticks a box. The site comes back signed in when Chrome holds one Google session; an account is created there when none existed (the owner asked for it). A screen Google shows is the candidate's to answer.
- **Else the candidate, in the same tab.** A read with a password field, or one after the Google click, is answered `sign_in`: the extension's window says « Connecte-toi dans cet onglet ». Either answer locks the tab. In a copilot tab code fills, lock.js lets through the submit of a form holding a password field and no file field; every other submit stays cancelled, and an agent's tab, or a copilot tab an agent works in, is unchanged.
- **A page that also offers the application form without an account is not a sign-in page.** Its password field's form stands beside a control that asks for a file (« Choisir un fichier »): the form_reader reads the form, and Google is not clicked (#1452).
- **The fill goes on by itself.** The loop reads again at each page load of the locked tab, and a page with a form is captured and filled as ADR 0019 says, with no click from the candidate in applAI.
- Amended by [ADR 0028](0028-an-application-given-another-tab-is-filled-again-there.md): the Google click is once per tab given to the application.

## Considered options

- **The candidate signs in in another tab (ADR 0011).** Rejected for copilot: the candidate is in the tab, and on Workday the session is the tab's.
- **applAI types the candidate's password.** Rejected: applAI never holds a password.
- **No submit at all in a locked tab, with sign-in done before the click.** Rejected: on Workday the sign-in page shows only after « Apply ».

## Consequences

- The lock accepts a risk: a form with a password field and no file field submits in a copilot tab. Such a form sends no application: an application form asks for a CV, and a site that asks for none behind a password field would send unread, as ADR 0011 already accepts for a site's own script, with `isConfirmed` watching.
- Creating an account with a password, LinkedIn or Apple sign-in, and captchas stay the candidate's.
- Google's own pages are never read by the loop: there is no test of them in CI.
