# Job Finder — how it works (full reference)

Job Finder reads company and lab career websites and finds research and engineering offers in France. It dates each
offer from evidence and ranks it with AI against a search profile and your CVs. It can also draft French cover letters
in LaTeX. It is a single-user Streamlit app.

## Install

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
streamlit run app.py          # http://localhost:8501
```

Optional: a LaTeX distribution (`latexmk`), to compile cover letters to PDF.

## Use

1. **Websites**: upload one or more HTML files listing career-page URLs (`websites.html` to `websites9.html`;
   `websites5.html` holds STATION F startups, `websites6.html` startups funded in 2025–2026, Next40 / French Tech 120
   scale-ups and large groups; `websites7.html` AI labs with Paris teams, deep-tech, scale-ups and more large groups;
   `websites8.html` ESN, large to very small; `websites9.html` banks, insurers, asset managers, payment and credit
   fintechs, quant funds and the consulting firms with data teams), or paste URLs. Addresses written without quotes, in
   comments, are not read.
2. **CV**: upload PDF CVs. A CV is sent to a hosted AI only after you tick the consent box.
3. **Analysis**: choose the offer types and the date range (24 h to 30 days), then press **Start**. One bar per
   uploaded file shows how many of its websites were searched: read, partly read, blocked or failed, and not reached
   (the scan stopped first). The websites not searched are listed under the bars at the end.

The **Statistics** page keeps every computation of the statistics and compares two of them. A row is stored at the end of every scan (that scan's own figures, finished or not), every 15 days and after a scan with "Update statistics after this scan" ticked (the market of the last 15 days), and with **Compute now**. Each row holds the offers found, analysed and relevant, the relevance and CV-match spread, the offers per role family (robotics, computer vision, audio & speech, LLM & AI agents, data science & risk, machine learning, read from the title), contracts, the most requested skills and the skills missing from the CV with their share, companies, cities, offers per website, and for a scan the websites with 0 offers or an error, its duration and AI calls. A skill counts only when the offer names it, so a model's guess is dropped; "missing from your CV" are the skills the offers name that the CV does not mention. The offers' facts are kept 6 months for the 15-day statistics, even though each new scan discards the last one's results. The **AI quota** page shows what each AI key has left.

The **Results** page has five views: Relevant, To check, Not analysed, Excluded and All. The table uses the screen's
width and shows 20 offers at once. Each offer shows the evidence for its date and place, how long it has been online,
its contract, its relevance and its CV match; the list exports to CSV. Closed and opened again, the app shows what it
showed: the websites, the results and the scan panel (its figures and activity log, saved every 15 s during a scan and at
the stop). The last results are discarded only when a new scan starts (**Start**). Settings, keys and CVs are kept.

Offers read in the last 24 hours are kept with their AI analysis, even after a restart or a new file: a new scan does not
open their pages again, and the AI does not analyse them again, which saves the AI quota. An analysis is reused only for
the same search profile, and a CV match only for the same CVs; an offer outside the new date range is hidden. Step 3
shows how many offers are kept; **Delete them** deletes them and the current results, so the next scan reads and
analyses everything again.

## Screen reference

The screens show titles, controls and results only. What each short label means:

**Search › Career websites.** Every `websites*.html` next to `app.py` is read by itself at launch. A file added here is
read (never executed) and read again at each launch. "Files changed: reloading clears the results" appears when a
website was removed from a file. In the list of websites, search words, page numbers and tracking codes are removed
from company URLs, so each website is read whole; country filters and job-board searches are kept.

**Search › Your CV.** "Send my CV text to …": free plans may keep or use what they receive (check each provider's
terms). **Your details** are kept on this computer only; the label says "add your name and email" until both are set.
An empty postal code or city is taken from the address; an empty **LinkedIn URL** shows, in grey, the one of
your CV, which the forms then get. "Leave to me" leaves that question of a form to you. Never
answered: an arbitration agreement, a question about using AI to apply, the place of an office in another city, years
of experience with one named skill. **Diversity questions** are the gender, race, veteran and disability questions of
US-style forms. **Draft open questions with AI**: only with the providers allowed above, never on a website that asks
for answers written without AI; a question the CV does not answer stays empty. **Website accounts**: when a website asks
you to sign in, the app uses its account there or creates one with the account email (empty: the email above) and a
strong password for that website alone, kept in `data/accounts.json`; captchas and email codes stay yours. **Accept
site terms and required consent boxes**: off, every terms or consent box is left to you; a newsletter, job-alert or
partner-offers box is never ticked, and no form is ever sent. **Saved answers** (shown once there is one): the
questions you answered in the window (then Continue), kept in `data/answers.json` and filled next time; never a
password, consent, code or long text.

**Search › Analysis.** **Respect robots.txt** (see Safety). **Search Hellowork**: Hellowork's open page for each
keyword of the profile. **Search LinkedIn and Indeed**: JobSpy, no account, 50 offers per keyword on Indeed. **Read
LinkedIn with my account**: LinkedIn's job search in the app's own browser, where you signed in yourself (the app never
types or keeps that password), last 24 hours, one click every 3 s. LinkedIn's and Indeed's terms forbid automated
reading: your choice; the app stops at the first refusal or captcha and never gets around one. **Update statistics
after this scan**: otherwise they are computed every 15 days. "N recent offers kept (24 h)": offers read in the last
24 hours are not read or analysed again; **Delete them** also clears the current results (websites, settings, CVs and
statistics stay). The chips beside Start: **AI ready** / **No AI key** (offers are then not analysed), **No CV**
(offers are ranked, not compared with a CV). **Stop** ends every reading within about 15 s (a pause a website asked for, a page loading
more offers); the offers already read are filtered and kept, and the websites it cut are listed as left to read, not
as websites that failed. **Resume** reads only what is left, with that scan's range and profile and today's keys;
**Start again** reads every website (offers of the last 24 h are reused). "N offers hidden by
type": select those types in "Looking for" and analyse again.

**Results.** "not stated": the website gives no publication date (or contract). **Online since**: the first day the
app saw the offer, in this or an earlier scan. **To check** and **Excluded** show a **Why** column: a senior or lead
role, a very short description, an AI that was unsure or scored low a title matching the profile (to check, and still
compared with the CV), or the reason an offer was left out. **Apply › fill** opens the application in the app's window, signs in
(or creates the account), fills everything and attaches the CV: you check and submit. **Continue**: after you acted in
the window (signed in, solved a captcha, ticked a box). **Clear finished** takes finished applications off the list;
their windows stay open. On the card, **CV + letter** makes both at once (Open and fill attaches them), **CV** makes
the CV alone with its own QR code for this company, ★ marks the CV the offer's words choose, **Adapt to the offer**
keeps the same facts, numbers and tools and shows every change. **Compare** and **Prepare** each make one AI call. **Applied here before**: your
earlier applications at the same company ("mistral.ai" and "Mistral AI" are one company), with their day and status.

**CVs.** The folder holds `<design>/source/preamble.tex` and `body_<ROLE>_<LANG>.tex` files, read again every time.
**Design** is used for every new CV. **Visits** takes the portfolio's visit sheet downloaded as CSV (File › Download ›
CSV). **Custom tag**: your own word on the QR
code and links (a job fair, a LinkedIn post, a recruiter you met), for one or more CVs at once; the line under the
fields shows the address the QR code will open. **Saved** lists every tagged CV (an offer's or your own tag), newest
first, with its company or note, CVs, number of versions and portfolio visits; pick a tag and a version, then
**Download**, **View** (the page itself), **Link** (the tagged address to paste in an email or a post) or **Delete** (this
version, or the whole tag).

**Applications.** **After N days**: when an application with no answer comes back to "Follow up today". **Email** opens
the follow-up in your mail program: add the address, check, send. **Done** notes it and hides it for N days, or until
the company opens your portfolio. **Remove**: tick, then Save changes.
**New tracked CV**: Company, Job title, Offer link, any CV of any design; **Generate**, or **Generate and fill** (the CV,
then its offer filled with it; the fields empty for the next offer, the fills queue up). See "Tracking IDs".
**Tracking IDs**: **Find** takes an ID, a visit's tag (`ID.qr`) or the whole portfolio link; pick an ID to download its
CV or **Open and fill** its offer with that CV attached. **Delete CVs** empties the CVs' folder (the IDs stay).

**Settings.** **AI mode**: Free (the best free model first; xAI, billed, only when every free quota is out), Paid first
(your paid models in order; the free tiers take over when a paid key fails), One model (when it is out, the analysis
waits). "(tested)": checked on this app's tasks. API keys are stored in `api_keys.txt` on this computer and each is
sent only to its own provider; a second key of a free tier gives the same models their own quota. Wanted topics: one
per line, English or French; a topic also finds its translation. Excluded title words: an offer whose title has one is
left out unless it also names a wanted role. Minimum relevance: offers scored below it are not listed as relevant.

**Statistics.** **From** / **To**: the two stored rows compared (by default the latest one and the previous one of its
kind: a scan with the scan before, a 15-day or manual snapshot with the one before). The cards give the second row's
figures and their change; a green change is a good one (fewer websites with 0 offers, a shorter scan). **Insights**: up
to five sentences, most important first, computed from the two stored rows only (no AI call, no credit used): a role
family that grows or shrinks, the relevant offers, the average CV match, the share of offers matching the CV at 70 or
more, a skill whose share moved, the skill most missing from the CV, new companies, websites that stopped giving offers
or gave none twice in a row, a scan's duration. **Skills: change in share**: points gained or lost between the two rows.
**Role families**: offers per family over every stored row of that kind (the relevant offers, all offers when none is
relevant). **History**: tick rows, then **Delete N**; **Delete all** asks once more. Deleting removes only statistics
rows, never an offer, an application, a CV or a tracked CV; a deleted row is left out of every comparison and trend.
Rows stored by older versions of the app (every 15 days) are kept and shown as "Last 15 days".

**AI quota.** Models in their order of use. Gemini resets around 09:00 (midnight Pacific time), Groq frees requests
gradually over the day, Cohere's trial limit is monthly, NVIDIA limits requests per minute.

## AI keys

Put the keys in `api_keys.txt`, next to `app.py`. The file is git-ignored. You can also enter them in Settings, or set
them as environment variables.

```
GEMINI_API_KEY=...     GEMINI_API_KEY_2=...     GEMINI_API_KEY_3=...     GEMINI_API_KEY_4=...     GROQ_API_KEY=...     GROQ_API_KEY_2=...     GROQ_API_KEY_3=...     GROQ_API_KEY_4=...
NVIDIA_API_KEY=...     OPENROUTER_API_KEY=...   OPENROUTER_API_KEY_2=...   OPENROUTER_API_KEY_3=...   COHERE_API_KEY=...   COHERE_API_KEY_2=...   COHERE_API_KEY_3=...   XAI_API_KEY=...  (billed)
FRANCE_TRAVAIL_CLIENT_ID=...   FRANCE_TRAVAIL_CLIENT_SECRET=...      (optional, official job API)
JOBSPIPE_API_KEY=...                                                (optional, job-data API)
```

With `JOBSPIPE_API_KEY`, the address `https://jobspipe.dev/` in a website list searches the JobsPipe API. It searches offers in France whose
title matches the profile, within the date range, coming from career sites, ATS platforms and France Travail.
Indeed and LinkedIn are left out, because their terms forbid automated reading. Each scan reads at most 250 offers: one credit per new offer each month.

The app starts with the strongest model. When a model reaches its limit, the next one takes over, and the better model
comes back as soon as its limit has passed. A second key gives a model its own quota. The models are ranked in three
quality levels, then the billed model, and quality comes before speed:

- a model stopped by a per-minute limit ("retry in 20 s") is replaced at once by another model **of the same level**, and
  used again as soon as its limit has passed;
- when every model of the best level is stopped only for a moment (up to 90 seconds), the offer waits for one of them
  instead of going to a weaker model; it goes down a level only when the better models are out for longer (daily quota,
  a pause);
- an offer read by a model of the third level (small models) is read again by a better model at the end of the scan, when
  one is free; the better reading counts, and the offer keeps a note of the first one.

Eight offers are analysed at a time. Each model starts with two requests at once and learns what it accepts: one more
after good answers about as fast as its first ones, one fewer after a much slower answer (a provider that queues
requests), half as many after a rate-limit refusal, up to six. Each model is also watched:
three unusable answers in a row pause it for 10 minutes (then 30, then 60), and two answers slower than 45 seconds in a
row pause it for 10 minutes. The activity log ends with what each model did. The order (`LEVELS` in `jobfinder/llm.py`):

1. Gemini 3.6 Flash → Gemini 3.5 Flash → Groq gpt-oss-120b → Nemotron 3.5 Super (NVIDIA, OpenRouter) → Cohere Command A
   Reasoning → Nemotron 3 Ultra (NVIDIA, OpenRouter);
2. Gemini 2.5 Flash → Command A → Qwen 3.8 → dots-3;
3. Gemini 3.5 Flash-Lite → Nemotron Lightning (NVIDIA, OpenRouter) → Command R+ → Gemini 3.1 Flash-Lite → gpt-oss-20b →
   Command R;
4. xAI (billed, last).

A local Ollama model also works (`ollama serve`). Free plans are small: Groq, for example, allows about 65 offers per key
per day. Two scans a day need several keys, or a paid key. Not usable without paid credits: SambaNova and Ollama
Cloud. Not usable at all: GitHub Models (closed in July 2026) and Kaggle (no AI chat API).

## How it works

- **Reading**: the app picks a reader per website. Platform readers use public APIs and feeds (Workday, SuccessFactors,
  iCIMS, Phenom, Eightfold, Greenhouse, Lever, Ashby, Workable, SmartRecruiters, Teamtailor, Talentsoft, Welcome to the
  Jungle career sites, Personio, France Travail API…). Other websites go to a generic crawler that reads structured data, links,
  sitemaps and pages rendered with JavaScript once. Lab pages go to an AI page reader, and sites that need clicking go
  to an AI browser. A list that announces far more offers than it shows, with no next-page link to open ("523 offres",
  15 shown), is completed in the browser: its "more" button or link is clicked until the list stops growing, else its
  "next" control page after page (Crédit Mutuel: about 220 offers read instead of 15). Page numbers with a hidden
  "Page :" prefix are followed (Crédit Agricole: its 41 pages instead of the first one).
- **Hellowork search with your keywords** (step 3, ticked by default): at each scan, the app reads Hellowork's open page
  of every keyword of the search profile, and its job-title page ("data scientist", "research engineer"). Their offers go
  through the same filters as any website, the date range first: an offer whose card is older than the range is not
  opened, and every offer is dated from its own page. An offer listed under several keywords is read once, and an offer
  also on its company's site is shown once. Hellowork company pages listed in a website file are read too.
- **Website filters**: the app uses the website's own France filter and its "newest first" sort when it has them (the AI
  browser clicks them on sites that need it). Reading stops early only on a list that its own dates prove newest first
  (one pinned offer at the top allowed): then it stops at the first offers older than the date range (two in a row).
  A list whose dates are mixed, even with a "sort by date" option, is read to the end. Old offers are skipped without
  opening them when their card shows a date. Offers whose list card places them only outside France are not opened.
- **No offer dropped while reading**: an offer is judged by its list card only when the card's title agrees with the
  words of the offer's address (a card may show only a category such as "Consulting"); otherwise its page is opened.
  When a website's time or page budget runs out, or robots.txt closes an offer's page, the offer is kept as its card
  shows it. A Teamtailor feed holds 100 offers; when it is full and still inside the date range, the rest is read on
  the career site. A career page that has moved is read at the address its home page links, with a note to update it.
  A job platform that fails for a moment (HTTP 503) makes the website fail, so the scan reads it again at the end.
  Checked on 2026-11-17 against an independent reading of the same websites (their platforms' APIs, every list page in
  a browser, Hellowork's search):
  - a company page whose offers are on a job platform the app reads (Softy, Workable, Eightfold, Talentsoft,
    SuccessFactors, JobAffinity, JOIN, and the others) is read on that platform, each offer with its own date
    (Inserm: its Softy board's 152 offers instead of 13);
  - one role posted in several cities is kept for each city (Alteca: "Business Analyst (H/F)" in Dijon and in Vannes);
    only one page behind several links of the same name is kept once;
  - an offer listed in the sitemap by a number only ("/nos-offres/892312", SNCF) is opened when its last change is inside
    the range (its address names no title to judge);
  - the offer's first publication date wins over a company page that shows another one as "posted": SmartRecruiters'
    release date over Magellan's, Scalian's and Sopra Steria's pages, the "date de publication" written in Orange's
    offers over their page data, WordPress's publication date over its "modified" date (Jems Group): not new offers;
  - a secure connection cut by the network is tried again; only a certificate that does not verify is final.
- **Filters, in order**:
  1. **Date**: from evidence only. Refresh, deadline and start dates are never used, nor the dates of other offers shown
     on an offer's page ("similar offers"): the page's text replaces the offer's own date only with an earlier one. An undated offer is
     returned, marked "not stated", with the first day the app saw it online ("online since", from its memory of the
     offers or the statistics history): it was published that day or before. So once that day is before the date range,
     the offer is outside the range and leaves the results like a dated offer of that age; a wider range brings it back.
     With "Last 24 hours", an undated offer shows in the scans of the day it is first seen and the next day (in the scan
     of 12 Nov 2026, 145 of the 213 relevant offers had no date: Inria, Ensta, Davidson...; before this rule, the same
     ones came back every day).
  2. **France**: tested against official communes, departments and regions. An offer open in several cities is kept
     when one of them is in France ("Bruxelles | Île-de-France", "Paris, Barcelona", "Munich - Berlin - London - Paris"),
     or when its text says it can be held in France ("living in Germany, France or Italy", "eligible to work from Belgium or
     France", "this role is based in Paris or in Barcelona"),
     and a location field is cut where the page's next field starts ("Palaiseau Avantages 40-45k€..." -> "Palaiseau").
  3. **Title**: French and English. Business roles are rejected without an AI call, unless the title also names a
     wanted role in full ("Marketing Data Scientist", "Data Scientist Finance"): the AI decides those.
- **AI analysis**: starts with the scan. Each website's offers go through the filters and to the AI as soon as the website
  is read, while the next websites are read; the CV match follows once every offer is analysed. The analysis confirms the
  type, place and date, scores relevance, and matches each relevant offer with ONE of your CVs: the one in the offer's language whose words the offer uses most, chosen without the AI, so a match costs one AI call however many CVs you upload. On the offer's card you can compare it with another CV (one more call). No offer is dropped on one
  failure: an unusable answer or an error sends the offer back to the queue, to be read again after the others; when
  every model is at its limit, the offers wait in the queue (up to 30 minutes) for the first model to be free again.
  The AI reads each offer without its boilerplate: the company presentation (often written twice), labels, values,
  diversity statement, benefits, breadcrumbs, application form and similar-offers list are removed, about 40% of the
  text; every sentence stating a fact (contract, salary, remote work, place, date, experience, degree, languages,
  duration) is kept. The dates and the quotes the AI gives are checked against the full text.
  An offer whose contract is not stated is kept ("contract: not stated"): the AI must quote the words that state a
  contract before an offer is set aside for its type, and the quote decides: "contrat CDD 6 mois" is a job (CDI / CDD),
  not an internship, while a PhD or post-doc stays one even though it is a fixed-term contract too.
  A website's employment tags that name a training kind and a regular job together (Hellowork's "INTERN, FULL_TIME" on
  some engineers' jobs) do not set an offer aside: the title, then the AI reading the text, tell the kind of offer.
  The same model can score the same offer 35 one time and 85 the next: an offer the AI turns down with a score of 25 or
  more is read a second time (with a low minimum relevance, the AI's "not relevant" decides, so this covers it too), and
  goes to "To check" ("AI readings disagree") when that reading finds it relevant.
- **Duplicates**: the same offer on several websites, or posted twice on one website, is shown once.
- **Unreachable job pages**: a website whose job pages do not answer twice in a row (candidat.francetravail.fr from
  some networks) is not opened again for 30 minutes; its offers are analysed with the text already read.
- **A server that does not answer**: while a website is read, a page that did not answer is not asked again for 10
  minutes, and a server that missed 3 pages in a row is left alone for 10 minutes (the offers stay, without their page).
  On 2026-11-17, with Lever down, BlaBlaCar's reading opened the same 4 pages twice, 80 s each. The websites that failed
  (down, refused, rate-limited) get a second try at the end of the scan; one website's error there never stops the
  others' tries nor the end of the scan (the last filters, the duplicates merged, the notes), and the filters save
  every 100 offers so that a big website (Crédit Agricole, 1,365 offers) never keeps the database locked.

## Applying: "Open and fill the application"

On an offer's detail (Results page), **Open and fill the application** opens the offer in a browser window that the app
controls on your computer (a real Chrome window with its own profile in `data/apply_browser`), and fills its application
form with your details from Search, step 2, "Your details": civility, first and last name, email, phone, address, postal
code, city, country, LinkedIn, website, degree, school, field of study, graduation year, right to work in France and
visa sponsorship (yes / no questions, only when you said), nationality, and how you heard about the offer (a list's
"Company website" / "Site carrière" choice).

**Getting to the form.** Step by step, the window reads each page (`jobfinder/apply.py`) and does what it asks:

- *An offer page*: its "Postuler / Apply / Candidater / Jetzt bewerben" control, the surest first: Workday's "Apply
  Manually", then the usual words, then a link whose address says "apply", "I'm interested" last. A control is pressed
  once per page (a "Postuler" that opens a menu is not pressed again: the menu's link is next); the offer may be in a
  frame (iCIMS). Never pressed: a button that SENDS a form (a submit button whose form has fields or a file field), a
  sign-in with another website (LinkedIn, Google, Apple), "how to apply" pages, another offer, a spontaneous
  application, a log-out link, a document link (PDF).
- *A cookie banner*: its "refuse" choice ("Tout refuser", "Continuer sans accepter", "Reject all", "Required only"...),
  never "accept". When something still covers a button, the click goes to the button itself.
- *A page its scripts are still building* (Workday, SuccessFactors, Ashby): read again until it holds still, and a few
  more seconds when nothing is there yet or a form is opening.
- *A sign-in*: with the account the app holds on this website (below); "Sign in with email" when the website offers
  several ways; the account email alone first when the website asks it first (iCIMS, Oracle, IBM). Without an account
  yet: the website's "create an account" link.
- *An account form*: filled with your details, the account email and a password made for this website (in every password
  field); its terms box ticked only if you allowed it (Settings), a newsletter or partner-offers box never; then the
  website's "create the account" button. An application form that also makes the account (a CV field beside the
  password fields) is filled and never sent: the account is made when you send it.
- *A code sent by email*: typed in the app (a box appears under the button), then sent. *A confirmation link*: click it
  in your mailbox, then **Continue**. *A password the website made and emailed* (Talentsoft, MAIF): typed in the box
  under the message, kept with the account; or *the email's link* (activate the account, set its password): pasted in the
  box below it, opened in the app's window, where the password made for the website is typed for you. *A password the website refuses*: said plainly, with the same box (or use
  the website's "Mot de passe perdu" and set the password shown in Settings). An account form is sent once: a second
  press would make the website block the attempt.
- *The application form*: filled (below), never sent.

**Filling.** Fields are recognised by the browser's autofill names, their labels, names, placeholders, the words beside
them when they have no label, their type (email, phone) and, for yes / no questions, the question's text, in French and
English. A field about someone else or a company ("Nom de l'entreprise", "Nom du référent", a user name, a country code)
is never filled; words naming two fields ("Prénom Nom" over a row) are never guessed. Only empty fields are filled; a
value the website or you gave is never replaced. A list is chosen only when one option clearly says the value.

**What the app says when there is no form to fill**: the offer is applied to by email (with the address), the website
starts with your CV (drop it in the window, then **Continue**), the offer's page no longer exists, the website turns the
window away (the app never gets around it: open the offer in your own browser), a captcha (you solve it in the window,
then **Continue**).

**Accounts.** One account per website (per company on hosts many companies share, such as SAP SuccessFactors'
`career5.successfactors.eu`), with the account email you set (Search, step 2; your email by default) and a strong
password made for that website alone. Kept in `data/accounts.json` on your computer only (readable by your user only,
never in the repository); shown in "Your details", passwords hidden until you ask. The window's profile keeps you signed
in between applications.

**Each website's specifics.** What worked on a website is kept for the next visits, each step under the website it
happened on, and only when the visit went the right way: the buttons pressed, the route to the form, the details of the
fields read by the AI. This computer's in `data/apply_forms/<website>.json`; the specifics of known websites ship with the
app in `jobfinder/data/apply_sites/` (page structures only: never your details, a page's address or a password;
`claude_forms.export_specifics()` copies this computer's into it). A page no rule understands is read once by Claude
(an Anthropic key) or, without one, by the free models of your other keys: only its structure (field labels and names,
button texts) is sent, never your details or a password, and the answer is saved, so the page is not read again.

- The cover-letter box gets a short message written by the AI for the offer: the greeting, 3 sentences at most, and your
  name, **5 lines at most**, from your CV's real experience only. It is written once per offer
  (`data/letters/<offer>_form.txt`) and shown under the button. The full LaTeX / PDF letter is the file you attach.
- The CV: a CV field takes the CV the app matched best to the offer (sent as `CV_<First>_<Last>.pdf`); a website that
  starts with the CV gets it first, reads it, then the app fills what is left. Never a letter or other file field.
- Never done: submitting the application, getting around a captcha or a website's robot check. Workday takes no
  'Create Account' from a window a program drives: there the app fills the account form and you press its button (or
  create the account in your own browser with the password shown in Settings). SAP SuccessFactors makes the account
  with the first application you send.
- A screen is needed: on a server or in Docker the button is off ("Open the offer" still works).

## Tracked CVs (page "CVs", and the card of each offer)

Each application can get its own PDF, built from your LaTeX CVs. Its QR code and portfolio links point to
`https://<portfolio>/?ref=<tag>`. The portfolio already keeps `?ref=` as the visit's **link tag**, next to the traffic
source (LinkedIn, Google…), in its sheet and in the visit email. So the tag tells you which company opened your portfolio,
for which offer, from which CV.

- **Library.** Any folder with `<design>/source/preamble.tex` and `body_<ROLE>_<LANG>.tex` files, in the format of
  `build.sh` (default: the folder that contains the app). It is read again on every use: a CV added or removed there
  appears or disappears at once. The QR address is read from each preamble's `\qrcode{...}`.
- **Choice of CV.** The role whose CV shares the most distinctive words with the offer (words in the title count 3×;
  words that every CV contains count little), in the offer's language when that CV exists. A role named by the AI's best
  match among uploaded CVs wins. You can change the choice on the card.
- **Tag.** The company, then the role, then 4 random characters, e.g. `societe-generale-data-k3f9`: only `[a-z0-9-]`,
  at most 40 characters, which is what the portfolio keeps. The page "CVs" lists every tag with its company, offer and CV.
- **Adapting to the offer (AI, optional).** The profile sentence and the bullets can be rewritten with the offer's
  words and priorities. A rewrite is kept only if:
  - it has the same numbers;
  - it names no tool, company or standard that this bullet did not already name;
  - it uses no new LaTeX command;
  - it is no longer than the original.

  Otherwise the CV's own wording stays. Every change is listed under the CV (before → after). The CV text goes only to
  the AI providers you allowed (step 2).
- **Build.** `pdflatex` without shell escape, in a temporary folder. The line spacing that fits each CV on one page is
  remembered in `data/cv_fit.json` (by source hash), so a CV compiles once (about 2 s) instead of trying every spacing.
  An adapted CV starts from its CV's spacing. If it does not fit on one page, the original wording is used.
- **Applying.** "Fill" attaches the offer's tracked CV, and makes one first if the offer has none (on by default, page
  "CVs"). Its record is kept between sessions.
- **Where the PDFs are, every version kept** (25 Dec 2026). Every tagged CV, made for an offer or with your own tag, is
  saved in the CV folder: `<library>/Tagged/<tag>/`, with `tag.json` (company or note, CVs, dates). A CV made again
  under its tag never replaces the PDF sent before: the newest version has the clean name (the file to send, the one
  "Fill" attaches), the older ones end in `_v1`, `_v2`… A version is saved only when the content changes (the CV
  edited, another adaptation): the same CV picked again is the same file, nothing is compiled. Deleting the newest
  version gives its clean name back to the one before. CVs made before 25 Dec 2026 stay in `data/tracked_cvs/<tag>/`.
- **Custom tag** (card on the page "CVs"). A tag you choose instead of a company: it keeps only `[a-z0-9-]`, at most 36
  characters (the portfolio keeps 40, and `.qr` / `.pdf` follow), and no word is dropped ("France Travail" →
  `france-travail`). The QR code gets `?ref=<tag>.qr` and every link `?ref=<tag>.pdf`, as for a tracked CV; **Link**
  gives the bare `?ref=<tag>` for an email or a post. The PDFs are saved in the CV folder itself,
  `<library>/Tagged/<tag>/`, with `tag.json` (note, CVs, design, dates). The list is read from that folder, so it
  survives a reset of the app's data, shows a PDF copied there by hand, and forgets a PDF deleted by hand. A tag already
  saved gets the new CVs added (the same CV again is a new version only when it changed); DATA EN and DATA FR share a
  title, so the second one's file name ends in `_FR`. A tag that is already an offer's tag is refused. The `Tagged`
  folder is never read as a design (it has no `source/preamble.tex`).

### Who opened the portfolio
The portfolio's visit sheet (Google Sheet, "link tag" column) records the tag of the CV whose QR code or link was
opened. On the CVs page, **Visits** takes that sheet downloaded as CSV (File › Download › CSV): each CV made shows
"Portfolio opened 2× · 27 Dec · Paris, <network>" (and "contact ✓" when the visitor sent the contact form or copied the
email), and the offer's card shows a green "Portfolio opened" chip. Read on this computer only; no AI call. Visits
without a tag (LinkedIn, Google) are ignored.

Each tracked CV has one tag and two ways in: the QR code prints `?ref=<tag>.qr` (a phone scanned it: the CV was
printed or shown on another screen), and every link of the PDF (the portfolio link in the header, the QR code when
clicked, its caption, "More projects") carries `?ref=<tag>.pdf`. Both are counted under the tag: "3× (1 scan + 2
clicks)", and a follow-up reads "Portfolio opened 3× · QR scanned". CVs made before 24 Dec 2026 have the bare tag.

### Tracking IDs (Applications page, `jobfinder/jobtrack.py`)
Every **Generate** makes a new ID, `<company>-<6 characters>` (`thales-a1b2c3`), and the chosen CV with it: its QR code
opens `?ref=<ID>.qr`, its portfolio link `?ref=<ID>.pdf`. The PDF is saved in `<CV folder>/Applications/<ID>/` and a row
is added to `<CV folder>/job-tracking.csv` (Generated, Tracking ID, Company, Job title, Offer link, CV, CV file,
Portfolio link, QR code link; UTF-8, opens in Excel). When the visit sheet shows an ID, paste it in **Find**: its row
gives the job. **Open and fill** (or **Generate and fill** at once) opens the offer link in the application window and
attaches that ID's CV (never another one), the form's job title and company taken from the row. Many offers in a row:
type one, **Generate and fill**, type the next; the window fills them one after the other.

**Delete CVs** deletes everything in `<CV folder>/Applications/` (nothing else) once the applications are sent: the CSV
sits outside it, so every ID still gives its job. The folder can also be emptied by hand.

## What to do next (`jobfinder/followup.py`)

- **Follow up today** (Applications page; a "N follow-ups due" link on Search and Results). An application still
  "applied" comes back when the company opened your portfolio from the CV sent to it (after your last follow-up), or
  after 7 days without an answer (the "After 7 days" button changes it, 3 to 30). The CV sent is the offer's tracked CV
  (same offer), else a tracked CV made for the same company (an application added by hand). **Email** opens a short,
  polite follow-up in your mail program, in the offer's language. It uses only what the app knows: the job, the company,
  the day you applied and your name. It never mentions the portfolio visit. You add the address and send it.
  **Done** writes "followed up 24 Dec" in the application's note and hides it for 7 days, or until the next visit. The
  table gets a "Portfolio opened" column once a CV sent was opened. No AI.
- **Today's best** (Results, Relevant view): the 3 offers to apply to first, by one score. Relevance counts 45%. CV
  match counts 35% (the relevance stands in when the offer was not compared). Freshness counts 20%: full today, none
  after 14 days. Offers applied to or closed are left out. One click opens the offer's card. No AI.
- **Interview prep** (offer card, "Interview prep" › **Prepare**): one AI call, only on click. It gives the likely
  questions and, for each, the lines of the CV sent with the offer that answer it. Every quote is checked against the
  CV's text, and a quote that is not there is dropped. A question with nothing in the CV says so, so you prepare it
  honestly. The prep is kept for each offer (the 50 latest). It is also shown on the Applications page once the
  application's status is "interview". It needs the same AI consent as the CV adaptation.

## Safety

- **Respect robots.txt** (step 3) is off by default: the client reads these websites under partner agreements. Off, no
  robots.txt rule is applied (Hellowork's search and next pages, SmartRecruiters' data feed, every offer page are read),
  and what robots.txt gives that costs no offer is still used: the sitemaps it lists (3DS: about 700 offers only there),
  and the pause it asks between two requests (up to 5 seconds, the website then gets more time). On, the app reads only what
  each website's robots.txt allows. Checked on the 372 websites on 2026-11-12: 336 have a robots.txt, and its rules
  close pages with offers on 20 of them. Either way the app keeps its own name, reads at most one page per second per
  website, never loads advertising or tracking requests, and never gets around an anti-bot page, a login or a captcha.
- **A scan that did not finish is resumed**: stopped with the Stop button, cut by the 6-hour limit, stopped because the AI
  credits or quotas ran out, or cut because the app was closed or the computer turned off. Its websites and results stay
  until the next launch, and the Search page says why it did not finish and offers two choices. **Resume** reads only the
  websites not read yet (and those cut short) and sends the offers not analysed yet to the AI first, with that scan's date
  range and search profile but today's AI keys and models, so credits or a key added in Settings are used. **Start again**
  reads every website from the first one (the offers read in the last 24 hours are still not opened or analysed again).
- **Stopping the app stops everything** (Ctrl+C in its terminal, `kill`, or the launcher's terminal closed;
  `jobfinder/shutdown.py`): the scan and the AI analysis stop at once (no website read, no AI request after it), the
  scan is recorded as unfinished with every offer read and analysed so far, its panel is saved, and every process the
  app started ends with it: its browsers (the app's own browser too, with its application tabs: submit them first),
  pdflatex. Started again, the app shows everything as it was, and the Search page offers **Resume**: the websites
  left, then the offers not analysed, then the relevant offers not matched with the CV yet. A finished scan is shown
  finished, with its results, until the next **Start**.
- **Websites that did not work**: after each scan (and while it runs), the Search page lists every website that was
  blocked, not reachable, gone (page not found), partly read, read without any offer, possibly incomplete, changed since
  the last scan or moved, with the reason and what to do; the list downloads as CSV. A career page that says it has no
  offer now ("We have no job openings at the moment!", "Nous n'avons pas d'offres en ce moment") works: it is not in
  that list, and no AI browser is opened for it.
- Text from websites is treated as untrusted. Private network addresses are refused. LaTeX runs without shell escape.
- The app has no login: keep it on `localhost`, or reach it through an SSH tunnel.

## Docker

```bash
docker build -t job-finder .
docker run -d -p 127.0.0.1:8501:8501 --env-file api_keys.txt -v job-finder-data:/app/data job-finder
```

## Limits

- Each scan reads 4 websites in parallel, reads every website (a safety stop after 6 hours) and spends at most 20 minutes per website; the AI
  analysis has no time limit. Every offer that passes the filters is analysed by the AI, the most promising first among
  those waiting; the billed model (xAI) answers at most 100 requests per scan. When every free quota is used up for
  longer than 30 minutes, the analysis stops with a message and the remaining offers stay "Not analysed" until the
  quotas come back.
- These sites can't be read automatically, so add the companies' own career pages instead:
  - LinkedIn, Indeed and Apec: login or anti-bot protection;
  - welcometothejungle.com: its servers refuse automated browsers (use `<company>.welcomekit.co` or `jobs.stationf.co`
    instead);
  - JobTeaser and Glassdoor: anti-bot protection.
- Workday may refuse requests for a few hours after several full scans in a row, and limits one reader across all its
  servers: its websites share one pace (one request per second for all of them), and when it answers "too many requests"
  (HTTP 429, 9 websites lost on 2026-11-17) the app waits the time it asks for (30 s otherwise, at most 2 minutes) before
  asking Workday again, for every Workday website at once; a website still refused gets its second try at the end.
- Hellowork, with robots.txt respected: its robots.txt closes its search engine, its date filter and every next page (any
  address with "?"). A company page shows its 30 newest offers, and a keyword or job-title page its 20 newest offers in
  France: for a broad word ("intelligence artificielle", 7,800 offers) that is a few hours of offers, for a narrow one
  ("computer vision") all of them. With **Respect robots.txt** off, Hellowork's search is read for every keyword, sorted
  newest first, with Hellowork's own date filter that holds the range ("Depuis 3 jours" for "Last 24 hours", 1 week for 3
  days, 1 month for 7 and 14 days), page after page, then the keyword pages (checked on 2026-11-12 with the profile's 42
  keywords and "Last 24 hours": 231 offers of the day instead of 75, in about 10 minutes). Hellowork's "newest first" is
  two lists one after the other: the offers naming the words in their title, then the others, each newest first. The
  search goes on past the first list's old offers (up to 5 pages) to the second one, and ends when that one is past the
  range too (2026-11-17, "data science": 134 offers of the last two days instead of 9).
  A Hellowork search address in a website file keeps its own filters (place, contract) the same way. Hellowork's company
  search stays closed: add a company's page by its address.