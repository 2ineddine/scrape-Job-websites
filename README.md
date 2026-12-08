<p align="center">
  <img src="assets/banner.svg" alt="Job Finder — every offer dated, placed and ranked by AI against your CV" width="100%">
</p>

<p align="center">
  <b>Stop refreshing 400 career pages. Job Finder reads them for you, every day,<br>and hands you the offers that match your CV.</b>
</p>

<p align="center">
  <img alt="Python" src="https://img.shields.io/badge/python-3.11-2E5AAC?logo=python&logoColor=white">
  <img alt="Streamlit" src="https://img.shields.io/badge/UI-Streamlit-FF4B4B?logo=streamlit&logoColor=white">
  <img alt="Playwright" src="https://img.shields.io/badge/browser-Playwright-2EAD33?logo=playwright&logoColor=white">
  <img alt="Tests" src="https://img.shields.io/badge/tests-252%20passing-2EA44F">
  <img alt="License" src="https://img.shields.io/badge/license-Apache%202.0-blue">
  <img alt="AI" src="https://img.shields.io/badge/AI-one%20key%20is%20enough-8A63D2">
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#proof-it-finds-the-offers">Results</a> ·
  <a href="#one-ai-key-is-enough">AI keys</a> ·
  <a href="docs/HOW-IT-WORKS.md">Full reference</a>
</p>

---

## Why Job Finder

Job boards miss offers, show them late, and drown the good ones in noise. The best research and engineering roles
are published first on the companies' **own** career sites: hundreds of different pages, platforms and formats.

**Job Finder reads those sites directly**, for the period you choose (from the last 24 hours to 30 days), and gives each
offer back with **evidence**: when it was published, where the job is, why it matches you, and how well it fits your CV.

| | |
|---|---|
| **Reads the source** | 400+ career sites in the lists provided: big groups, labs, start-ups, banks, ESN. 20+ job platforms read through their own data (Workday, SuccessFactors, Greenhouse, Lever, Ashby, SmartRecruiters, iCIMS, Teamtailor, Workable, Softy…), any other site through its pages, its sitemap or a real browser. |
| **Dates you can trust** | A publication date is taken only from evidence: never a "refreshed", deadline or start date. An undated offer shows the first day it was seen online. |
| **France, really** | Places are checked against official communes, departments and regions; multi-city and remote offers open to France are kept. |
| **AI that explains itself** | Each offer gets a relevance score, a reason, the quotes behind its date, place and contract, and a match score against your CVs. |
| **Built to finish** | Websites that fail get a second try, a stopped scan resumes where it stopped, and a slow server never blocks the others. |
| **Market insight** | Skills most asked for, skills missing from your CV, companies hiring, salaries stated, every 15 days. |
| **Cover letters** | Drafts a French cover letter in LaTeX for any offer. |
| **Apply in one click** | Opens the offer's application form in a tab of the app's browser, signed in, filled with your details, your CV and the offer's cover letter (PDF) attached. You check and submit. |

## Quick start

```bash
git clone https://github.com/2ineddine/scrape-Job-websites.git && cd scrape-Job-websites
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
python -m jobfinder.launch      # the app in its own browser, where 'fill' opens the applications beside it
# or: streamlit run app.py      # the app in your usual browser; 'fill' then opens the app's browser
```

Then, in the app:

1. **Settings** → paste one AI key (see below) and describe what you are looking for.
2. **Search** → upload the website lists (`websites.html` … `websites10.html`, or your own; `websites10.html`: 16 more ESN, 27 Nov 2026), add your CV, pick a date range.
3. Press **Start**. Results arrive while the scan runs; the **Results** page sorts them by CV match.

<details>
<summary><b>Run it with Docker</b></summary>

```bash
docker build -t job-finder .
docker run -d -p 127.0.0.1:8501:8501 --env-file api_keys.txt -v job-finder-data:/app/data job-finder
```

The app has no login: keep it on `127.0.0.1`, or reach it through an SSH tunnel or a proxy with authentication.
</details>

## One AI key is enough

You do **not** need a collection of keys. **One key from one provider runs the whole analysis**, for example an
**Anthropic** key:

1. Open **Settings → AI & API keys**. In **API keys**, choose **Anthropic (Claude)**, paste your key (`sk-ant-…`) and
   click **Save the key** (**Test** asks the provider for its models; **Delete this key** removes it).
2. Choose how the app uses AI:
   - **Free tiers, switching automatically** (the default): the strongest free model first; when its quota is reached
     the next one takes over, and the better one comes back once its limit has passed. A billed model (xAI) is used only
     when every free quota is out. Add a second, third… key of a free tier (Gemini, Groq, OpenRouter, Cohere, NVIDIA)
     to give its models more quota.
   - **My paid models first, free tiers as backup**: for a paid key (Anthropic, OpenAI, xAI, OpenRouter credits). Load
     the provider's models, pick one, click **Use it first** (several, in order); the free tiers take over when a paid
     key is refused or out of credits.
   - **One model only**: the model you pick, nothing else (a local **Ollama** model: free and private).

Each provider shows whether it has a free tier or is paid. Keys are kept in `api_keys.txt` next to `app.py` (git-ignored,
readable by you only) or in environment variables, never in the code; each key is sent only to its own provider.

```mermaid
flowchart LR
    K1(["Your one key<br/>Anthropic · OpenAI · Gemini · …"]) --> A{{"AI analysis"}}
    subgraph auto ["Optional: automatic models (several free keys)"]
        direction LR
        L1["Level 1<br/>strongest"] -- "quota reached" --> L2["Level 2"] -- "quota reached" --> L3["Level 3<br/>re-read later"]
    end
    auto --> A
    A --> R["Relevance · date · place · contract<br/>+ CV match"]
```

## Apply in one click

Each row of the Results table has two links: **read** opens the offer on its website, **fill** opens its application in
the app's window with everything filled (the same as the offer's **Open and fill the application** button).

On an offer, **Open and fill the application** opens its application form in a browser window of the app, on your
computer, and fills in what you saved once on the Search page: civility, name, email, phone, address, LinkedIn, website,
education, right to work, nationality, how you heard about the offer, and the questions many forms ask: salary
expectation, start date, English level, current position, 'based in Paris?', 'are you an employee of this company?'. The
form's cover-letter box gets a **short message written for that offer (5 lines at most)**.

The full cover letter is written on the offer's card as a **PDF** (shown there, downloadable, editable as text: the PDF
is made again; dated from your town, taken from your address), and attached by **fill** when a form has a letter file
field. The applications open in the **same browser as the app**, each in a window of its own beside it, when the app is started with
`python -m jobfinder.launch`; shown in Firefox, the app says the applications open in its own browser (Chromium).

**Several offers in a row**: *Open and fill* returns at once, so you can go on to the next offer straight away. The
offers are filled one after the other in the order you asked; while one fills, the next one's short message is already
being written. *Your applications in the window*, at the top of the Results page, lists them all, with their state
(waiting, filling, filled, needs you) and a *Show* button for each one's card. A waiting one can be removed, and a
finished one cleared from the list (its window stays open). Your own actions (*Continue*, a code, a link) go before the
offers still waiting. A new offer waits while the computer is short of memory (each application keeps its window
open); it opens by itself once you close the windows you finished, or at once with *Open it anyway*.
Each offer opens in a **window of its own**, behind the one you use, and fills at full speed whatever you look at:
measured on a GNOME (Wayland) desktop, a window behind the app's or minimized fills as fast as one in front, while a
tab opened in the background is never drawn by the browser. Four offers asked one after the other: all filled in under
a minute, the clicks answering in a few milliseconds.

- **Gets to the form by itself**: the offer's *Postuler / Apply* button (in a frame or behind a menu too), Workday's
  *Apply Manually* and *Sign in with email*, sign-ins that ask the email first, pages still being built by their scripts.
  A cookie banner is answered with its *refuse* choice.
- **Accounts**: when a website asks for one, the app signs in with the account it holds there, or creates it with your
  account email and a strong password made for that website alone, kept in `data/accounts.json` on your computer only.
  A code or a password sent by email is typed in the app; a confirmation link is clicked in your mailbox.
  An account whose form was filled but never sent (or one you made by hand) is tried by signing in first; only a
  refused sign-in opens *create an account* again, with the same password. A website saying an account already exists
  for your email is signed in to instead. A password you gave for an account you made yourself is never reset by the
  app: a refusal is said. A website asking you to set up two-step verification is left to you (the app never chooses
  how a code reaches you); its codes are then typed in the app's box. An account is used on its own website and on
  that company's sign-in and career addresses only: a research lab's website under the same institution's domain
  (a CNRS group's members' intranet) never gets the institution's account.
- **Knows each website**: what worked on a website (its buttons, its route, its fields) is kept and used at the next
  visit, and the specifics of known websites ship with the app (`jobfinder/data/apply_sites/`). A page no rule
  understands is read once, by Claude with an Anthropic key or by the free models of your other keys, structure only;
  a reading that led nowhere ('no application form found') is forgotten and the page read again at the next visit.
  An offer shown in a frame still loading (iCIMS) is waited for before the page is read.
- **Says it plainly** when an offer is applied to by email (with the address), starts with your CV, is gone (its page says
  so, or its address now leads to the website's home page), or when the website turns the window away. A closed offer
  stays marked *(closed)* in the Results table, listed last, without its *fill* link.
- **Your CV** goes into a form's CV field (the one matched best to the offer), and the offer's cover letter (its PDF,
  written on the offer's card) into a letter file field.
- **Lists and searches**: drop-downs that open a list (Greenhouse), place searches (Lever's location), date fields and
  masked fields are answered like the others; questions the offer asks only you (years of experience, a specific skill)
  are left to you.
- **Applications in steps** (Parrot, talentview): a step without any field (a company video) goes on; questions drawn as
  buttons or asked under a heading ('Quelles sont vos prétentions salariales ?') get your answers from Settings, step
  after step; a question the app has no answer for stops the window there, named.
- **Remembers your own answers**: a question no rule knows ('What is your French level?', 'Combien d'années
  d'expérience ?'), answered by you in the window, is kept when you click *Continue* (on this computer only,
  `data/answers.json`) and filled the next time any website asks it, even worded a little differently. Never a password,
  a consent, a code or a long text; see, correct or forget them in Settings.
- **Answers the questions forms ask again and again**, from Settings (*Questions forms ask again and again*): your
  French level, on-site / hybrid work in your city ('We are in the office 4 days a week: does this work for you?'; an
  office in another city is left to you), EU nationality, years of experience (asked in general only, never 'with C#'),
  full-time (and the contract type: CDI), current company, applied before, public official, interview adjustments,
  'in-person in one of our offices', 'able to start in January?' (yes when you are available now; a start date picker
  gets today's date), and 'I don't wish
  to answer' to voluntary diversity questions. 'Have you ever worked at MongoDB before?' is answered *No* only when your
  CV never names that company (checked on your computer, never sent anywhere), and left to you otherwise; a form's
  'Objet' gets 'Candidature : <the offer>'. A right to work or a visa asked for another country ('the right to work in
  the UK?') is left to you: your answer is about France (and the EU, for an EU national). Built from the custom questions of 319 real forms (Greenhouse, Lever, Ashby, Workable).
  A website's AI policy is agreed to when you allow the terms (Settings), like its privacy policy. Never answered by
  the app: an arbitration agreement, or a statement that you applied without any AI (the short message it pastes is
  written by AI).
- **Drafts the open questions** ('What are you looking for in a role?') with AI from your CV and the offer's letter, for
  you to read and correct: only with the AI models allowed to receive your CV, at most 4 a form, never on a website
  asking for answers written without AI; a question your CV does not answer stays empty. The result names each one.
- **An offer applied to by email**: *Write the email* opens your mail program with the address, a subject naming the
  offer and your letter; the CV and letter PDF are beside it to attach. An offer published as a PDF (a research lab's
  internship) is read for the address it asks to apply to, and gets the same ready email.
- **Says what is left**: the result names the required questions still empty ('Still to answer (2): …').
- **Your applications**: tick *I applied to this offer* on an offer's card; its title, company, place, link and the date
  are kept on the *Applications* page (never cleared with a new session's offers), where you set each one's status
  (applied, interview, offer, rejected, withdrawn), add a note, remove one, add an application made elsewhere, and
  export the list (CSV). The Results table marks them (*applied* column, *Applied* view).
- **Your phone in France**: a country picker beside the phone field is set to France (+33); forms drawn by web components
  (ADP) are read and filled too.
- **Never** submits the application, presses a *one-click apply*, solves a captcha or ticks a newsletter box; a
  website's terms and a form's required consent box (or consent list: 'GDPR Notice', 'I certify that the information
  provided…', answered 'Acknowledge' / 'Yes') only if you allow it. You check and submit.
- Tested on 20 Nov 2026 on one live offer of each of the 367 websites with offers in the lists: 247 forms reached and
  filled, 184 of them with nothing left but the CV and the offer's own questions; the others need an account you make
  yourself (Workday), a captcha, an email, or are blocked by the website.
- It needs a screen: it works when the app runs on your own computer, not on a server or in Docker.

## How it works

```mermaid
flowchart LR
    W["Website lists<br/>400+ career pages"] --> P{"Which reader?"}
    P -- "job platform" --> API["Platform data<br/>Workday · Lever · Greenhouse<br/>Ashby · SuccessFactors · …"]
    P -- "any other site" --> G["Pages · structured data<br/>sitemap · real browser"]
    P -- "lab pages, clicks" --> B["AI page reader<br/>AI browser"]
    API --> F
    G --> F
    B --> F
    F["Filters, in order<br/>1 date · 2 France · 3 title"] --> AI["AI analysis<br/>relevance + evidence"]
    AI --> CV["CV match"]
    CV --> OUT(["Results · Statistics · Cover letters"])
```

- **Date first.** An offer older than your range is never opened, and never sent to the AI.
- **Each website's offers go to the AI as soon as it is read**, while the next websites are read, and **each relevant
  offer is matched with your CV as soon as the AI has nothing else to read** (no 30-minute CV matching after the scan).
- **Quick**: the websites slowest at the last scan are read first (each reading is timed), so a long one never ends the
  scan alone; a website's own date filter is used even when it sits in its address (Choisir le service public: 69 pages
  read for *Last 24 hours*, 2 with its *Dernières 48 heures*); a company page read through a job platform whose anti-bot
  protection challenges the app reads its own page at once (Novartis waited 16 minutes for Workday before).
- **Nothing is dropped silently.** Every excluded offer keeps its reason, in the *Excluded* view.

### Where the offers go — one real scan

Scan of 15 November 2026, "Last 24 hours": **405 websites read in 76 minutes**, 23,336 offers seen, **2,064 published
in the range**. What happened to those 2,064:

```mermaid
pie showData
    title 2,064 offers of the last 24 hours (2 duplicates merged)
    "Title outside the profile" : 883
    "Job outside France" : 531
    "AI: not relevant to the profile" : 474
    "Relevant" : 142
    "To check (AI and rules disagree)" : 32
```

## Proof it finds the offers

On 17 November 2026 the app's scan was compared with an **independent reading** of the same websites: each job
platform's own public API, every list page loaded in a real browser, and Hellowork's search.

- **Job platforms: 203 of the 206 offers** published in France in the last 24 hours were found. The 3 others: 2 on a
  platform that was down during the scan, 1 published after its website was read.
- Every miss found on the other websites was traced to its cause and fixed, with a regression test:

| Website | Offers of the range found before → after |
|---|---|
| Hellowork search, "data science" | **9 → 134** (its "newest first" list is two lists one after the other) |
| Inserm (offers on its Softy board) | **13 → 152** offers read |
| Alteca (one role posted in several cities) | **9 → 14** |
| SNCF (offers listed by number in its sitemap) | missed → found |
| Groupama Gan (pages turned by a script, under its cookie banner; 26 Nov 2026) | 10 → 300 offers listed |
| Sii (offers titled "(m/w/x)", German style; 26 Nov 2026) | 0 → 309 offers listed |
| Sanofi (sitemap dating every offer with its own making time; 26 Nov 2026) | 300 job pages opened each scan → reading stops after the recent ones |
| Greiner (SuccessFactors' newer site, offers naming no language; 26 Nov 2026) | 36 offer links opening "not available" → their real pages |

## Reliability

```mermaid
stateDiagram-v2
    direction LR
    [*] --> Reading: Start
    Reading --> SecondTry: website down or refused
    SecondTry --> Closing
    Reading --> Closing: every website read
    Closing --> [*]: last filters, duplicates merged
    Reading --> Unfinished: stopped or cut
    Unfinished --> Reading: Resume what is left
```

- **Second try** for every website that failed, after the others; one website's error never stops the rest.
- **Resume** an unfinished scan: only the websites not read and the offers not analysed are done again.
- **Waits out a lost connection** (a mobile hotspot that drops): when the computer itself is offline, the scan waits
  for the connection (up to 15 minutes) and asks again, instead of failing the websites; the window says it plainly.
- **Polite and resilient**: one request per second per server, Workday's servers paced as one (its websites read one
  after another, beside the others, so each gets Workday's whole pace), a "slow down" (HTTP 429) honoured for every
  website on that server, a server that stops answering left alone for 10 minutes.
- **Offers of the last 24 hours are kept** with their analysis: the next scan does not open or analyse them again,
  which saves time and AI quota.
- **Remembers where each website's offers are**: a company whose own page shows no offer has its job platform found from
  its name (Sia Partners, Valtech, Quobly); that platform is then read first at the next scans, and searched again only
  when it gives nothing.
- **Knows how many offers a website usually has**: a list giving half of them or less (a lab page whose few links were
  taken for its offers: LIRIS, Master IASD) is read again by the AI page reader, which finds the offers written on the
  page. A job platform named only inside the page's script (`".../boards/" + ghSlug`, Bioptimus) is found too.
- **Light on memory** (a 7.5 GB PC, the browser and editor open): at most 2 browsers read websites at once, the AI
  browser reader included, plus 1 for job pages, started afresh every 40 pages. In the 26 Nov 2026 test a full scan
  used 1 to 1.7 GB, more for a moment on very heavy pages.
- **427 automated tests** (`python -m pytest -q`), each bug found in real scans pinned by its own test.

## Responsible use

- The app identifies itself, reads **at most one page per second per server**, and **never gets around an anti-bot
  page, a login or a captcha**: such a website is reported as blocked, with what to do instead.
- **Respect robots.txt** is a setting. Turn it on unless you have each website's permission to read the pages its
  robots.txt closes. Apec is not read. LinkedIn and Indeed are read by default (below); switch them off on the Search page.
- **LinkedIn and Indeed (on by default, the owner's choice).** Their terms forbid automated reading: keeping them on is
  your choice and your responsibility. On the Search page, step 3:
  - *Also search LinkedIn and Indeed with my keywords*: the open-source [JobSpy](https://github.com/speedyapply/JobSpy)
    library (MIT), **without any account**: LinkedIn's public job search and Indeed, 8 keywords of your profile at most,
    25 offers each, in your date range. Only its plain-request readers are used (never its readers that imitate a
    browser), no proxy; a site that refuses is left until the next scan.
  - *Also read LinkedIn with my account*: LinkedIn's job search in the app's own browser, where you **sign in yourself**
    (*Sign in to LinkedIn in the app's browser*; the app never types or keeps your password): 6 keywords, 2 pages each,
    read by the open-source [linkedin-jobs-scraper](https://github.com/spinlud/py-linkedin-jobs-scraper) (MIT): 6
    keywords, 15 offers each, one every 5 s, in a minimized window. It runs on the app's ordinary browser and
    Playwright, installed **without** its `patchright` (a browser patched to hide automation, never used:
    `pip install --no-deps linkedin-jobs-scraper==10.0.3`); its retries after a refusal are off. Not installed, or
    LinkedIn's page not understood: the app's own LinkedIn reader takes over (40 offer pages a scan at most).
  Both stop at the first refusal, security check or captcha and say so. Their offers go through the same filters and AI
  analysis, and are merged with the same offer found on the company's own site. Choose where: France, Île-de-France or
  Paris.
- CVs go to a hosted AI only after you tick the consent box. For confidential data, prefer a paid plan whose terms
  exclude training, or a local Ollama model.
- Text from websites is treated as untrusted; private network addresses are refused; LaTeX runs without shell escape.

## Project layout

```
app.py              Streamlit app: Search, Results, Statistics, AI quota, Settings
jobfinder/
  scan.py           the scan: readers in parallel, filters, second try, resume
  crawler.py        generic reader: pages, sitemaps, browser rendering, Hellowork
  adapters.py       20+ job-platform readers and platform detection
  browser.py        AI browser and AI page reader
  analysis.py       AI analysis pipeline and CV matching
  apply.py          'Open and fill the application': the form-filling window
  llm.py            one interface to every AI provider, automatic model switching
  dates.py          publication dates from evidence
  classify.py       France check, title rules, offer types
  store.py          SQLite storage, kept offers, scan record
tests/              252 tests
docs/HOW-IT-WORKS.md   every rule in detail
websites*.html      the career-site lists
```

## Roadmap

- [ ] "Since my last scan" date range, so nothing published over a weekend is missed
- [ ] Company name read from more job-board cards
- [ ] Login for team deployments
- [ ] More job-platform readers

## Contributing

Issues and pull requests are welcome: a career site the app reads badly, a job platform to add, a rule to improve.
Please add a test with the fix (`tests/`), and run `python -m pytest -q` before opening the pull request.

## License

[Apache 2.0](LICENSE).
