"""config.py - paths, logging and default settings (user settings + internal limits)."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent  # data and keys live next to app.py
DATA_DIR = APP_DIR / "data"
SECRETS_FILE = APP_DIR / "api_keys.txt"
for _d in ("", "cvs", "letters"):
    (DATA_DIR / _d).mkdir(parents=True, exist_ok=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
LOG = logging.getLogger("jobfinder")


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)  # naive UTC everywhere


PRESET_DAYS = {"Last 24 hours": 1, "Last 3 days": 3, "Last 7 days": 7, "Last 14 days": 14, "Last 30 days": 30}

# --------------------------------------------------------------------------- settings shown in the app
CONFIG_DEFAULT = {
    "date_preset": "Last 30 days",
    "hellowork_keywords": True,  # also search Hellowork with the search profile's keywords (one open keyword page per word)
    # robots.txt: off by default (the client is a partner of the websites it reads: 2026-11-12), switchable before a scan.
    # Off, no robots.txt rule is applied; its 'Sitemap:' lines are still used to find every offer (3DS: ~700 offers only
    # there). Anti-bot pages, logins and captchas are never bypassed either way.
    "respect_robots": False,
    "min_relevance": 60,
    "send_cv_remote_ok": False,
    "cv_consent_providers": [],  # with automatic switching: the hosted providers allowed to receive the CV
    "auto_models": True,  # start with the most capable model, move down the ladder when a limit is reached (llm.LADDER)
    # 'free': the free tiers' ladder, switching automatically (a billed model last); 'paid_first': the user's paid models
    # (paid_models: [[provider, model]]) first, the free ladder as their backup
    "ai_mode": "free", "paid_models": [],
    # LinkedIn & Indeed with the profile's keywords (boards.py): on by default (the user's choice, 8 Dec 2026, for personal
    # use and on their own responsibility); each can be switched off on the Search page
    "jobspy": True, "linkedin_account": True, "boards_location": "France",
    "model": {"provider": "ollama", "model": "llama3.1"},  # the one model when automatic switching is off, else the last resort
    "providers": {
        "ollama": {"base_url": "http://localhost:11434"},
        "openai": {"base_url": "https://api.openai.com/v1"},
        "openrouter": {"base_url": "https://openrouter.ai/api/v1"},
        "groq": {"base_url": "https://api.groq.com/openai/v1"},
        "gemini": {"base_url": "https://generativelanguage.googleapis.com/v1beta"},
        "anthropic": {"base_url": "https://api.anthropic.com/v1"},
        "xai": {"base_url": "https://api.x.ai/v1"},
        "cohere": {"base_url": "https://api.cohere.ai/compatibility/v1"},
        "nvidia": {"base_url": "https://integrate.api.nvidia.com/v1"},  # NVIDIA NIM (build.nvidia.com): free developer access
    },
}

# the built-in source that searches Hellowork with the profile's keywords (its job home page: what a person opening it sees)
HW_KEYWORDS_URL = "https://www.hellowork.com/fr-fr/emploi.html"
HW_KEYWORDS_LABEL, HW_KEYWORDS_ORIGIN = "Hellowork (your keywords)", "Hellowork search with your keywords"

# --------------------------------------------------------------------------- fixed behaviour (not settings)
# The PUBLICATION DATE decides when a website is finished; page counts are only safety ceilings.
LIMITS = {
    "nav_mode": "auto",  # platform readers -> page reading -> AI page reader -> AI browser
    "ai_site_filters": True, "site_filter_location": "France",
    "unknown_date_policy": "review",  # an offer without a publication date is returned, marked 'date not stated'
    "include_remote_fr": True, "min_match": 0,
    "delay": 1.0, "max_duration": 21600, "max_site_duration": 1200, "timeout": 25, "retries": 2,
    "max_pages": 500, "max_details_per_source": 300, "stale_pages": 2, "parallel_sites": 4,
    # every offer is analysed (0 = no limit); a billed model (xAI) answers at most max_billed_calls requests per scan, the
    # free models take the rest as their quotas allow
    "max_ai_calls": 0, "max_ai_jobs_per_run": 0, "max_billed_calls": 100,
    # offers analysed at the same time (automatic model switching only); requests one model serves at once: it starts at
    # ai_per_model and learns what it accepts, up to ai_per_model_max (llm.call_json); every model at its limit: the offers
    # wait in the queue up to ai_wait_max seconds for the first one to be free again
    "ai_workers": 8, "ai_per_model": 2, "ai_per_model_max": 6, "ai_wait_max": 1800,
    "thin_job_chars": 800, "job_text_chars": 9000, "ai_nav_max_steps": 150, "ai_filter_max_steps": 8,
}


def run_config(cfg: dict) -> dict:
    """User settings + fixed behaviour: the dict every crawler / analysis function receives. Fixed values win over
    anything an older version of the app saved."""
    return {**cfg, **LIMITS}


PROFILE_DEFAULT = {
    "description": "Applied research in machine learning, computer vision, audio/speech and signal processing, robotics.",
    "keywords": [
        "data scientist", "data science", "artificial intelligence", "ai engineer", "machine learning",
        "deep learning", "computer vision", "image processing", "applied ai", "applied scientist",
        "research engineer", "research scientist", "r&d engineer", "audio processing", "speech processing",
        "speech recognition", "signal processing", "robotics", "autonomous systems", "multimodal",
        "neural network", "intelligent systems", "ml engineer", "ingenieur en intelligence artificielle",
        "ingenieur machine learning", "ingenieur en apprentissage automatique", "ingenieur de recherche",
        "chercheur en ia", "vision par ordinateur", "traitement du signal", "traitement de l'image",
        "traitement audio", "traitement de la parole", "reconnaissance vocale", "ingenieur r&d",
        "ingenieur ia", "ia", "ai", "nlp", "llm", "mlops", "ml ops", "ml model", "ai model",
        "model deployment", "generative ai", "genai", "ia generative", "apprentissage profond",
        "apprentissage automatique", "reseau de neurones", "deploiement de modeles",
        # job titles
        "machine learning engineer", "machine learning scientist", "ml scientist", "ai scientist", "ai researcher",
        "ml researcher", "ai developer", "developpeur ia", "datascientist", "algorithm engineer", "ingenieur algorithme",
        "ingenieur algorithmes", "algorithmie", "perception engineer", "ingenieur perception", "ingenieur vision",
        "ingenieur robotique", "roboticien", "dsp engineer", "ingenieur dsp", "ingenieur traitement d'images",
        "chercheur en intelligence artificielle", "chercheur en apprentissage automatique", "consultant data",
        "consultant ia",
        # topics
        "slam", "3d vision", "vision 3d", "point cloud", "nuage de points", "lidar", "sensor fusion", "fusion de capteurs",
        "fusion de donnees", "image analysis", "analyse d'images", "medical imaging", "imagerie medicale",
        "video analysis", "analyse video", "remote sensing", "teledetection", "earth observation", "embedded ai",
        "edge ai", "ia embarquee", "tinyml", "speech synthesis", "synthese vocale", "text-to-speech",
        "speaker recognition", "acoustique", "acoustics", "audio dsp", "foundation models", "large language models",
        "diffusion models", "generative models", "modeles generatifs", "ai agents", "agents ia", "agentic ai",
        "trustworthy ai", "ia de confiance", "explainable ai", "ia explicable", "time series", "series temporelles",
        "anomaly detection", "detection d'anomalies", "predictive maintenance", "maintenance predictive",
        "autonomous driving", "vehicule autonome", "conduite autonome"],
    "exclude_titles": ["accountant", "comptable", "sales", "commercial", "recruiter", "recruteur", "marketing",
                       "juridique", "paie", "payroll", "customer success", "support client", "it support"],
    "offer_types": ["job"],  # job | internship | apprenticeship | phd_postdoc
    "keywords_rev": 4,  # the defaults' keyword revision this profile has received (see upgrade_profile)
}
# keywords added to the defaults after profiles were saved, by revision. A saved profile receives each revision once: the
# user's own keywords stay, and a keyword the user deletes afterwards is not added back.
_KEYWORDS_ADDED = {2: ["mlops", "ml ops", "ml model", "ai model", "model deployment", "generative ai", "genai", "ia generative",
                       "apprentissage profond", "apprentissage automatique", "reseau de neurones", "deploiement de modeles"],
                   3: None}  # 3: every keyword after 'deploiement de modeles' in PROFILE_DEFAULT (filled below)
_kw = PROFILE_DEFAULT["keywords"]
_KEYWORDS_ADDED[3] = _kw[_kw.index("deploiement de modeles") + 1:]
# 4 (24 Dec 2026, the user's choice: robotics jobs, searched on the boards too, so few and strong)
_KEYWORDS_ADDED[4] = ["robotique", "ingenieur robotique", "robotics engineer", "roboticien", "robotique mobile", "ros2"]
_kw += [k for k in _KEYWORDS_ADDED[4] if k not in _kw]


SETTINGS_REV = 3  # kept OUT of CONFIG_DEFAULT: saved settings are merged with the defaults before upgrade_config reads it


def upgrade_config(cfg: dict) -> tuple[dict, bool]:
    """Settings saved by an older version: 'respect_robots' was a fixed value written into every saved config, never the
    user's choice; from revision 2 it is a setting, off by default. -> (config, changed)"""
    rev = int(cfg.get("settings_rev") or 1)
    if rev >= SETTINGS_REV:
        return cfg, False
    if rev < 2:
        cfg = {**cfg, "respect_robots": CONFIG_DEFAULT["respect_robots"]}
    # revision 3 (8 Dec 2026, the user's choice): LinkedIn and Indeed searched by default, settings saved before included
    return {**cfg, "jobspy": True, "linkedin_account": True, "settings_rev": SETTINGS_REV}, True


def upgrade_profile(profile: dict) -> tuple[dict, bool]:
    """A profile saved before keywords were added to the defaults receives them once. -> (profile, changed)"""
    rev = int(profile.get("keywords_rev") or 1)
    if rev >= PROFILE_DEFAULT["keywords_rev"]:
        return profile, False
    kws = list(profile.get("keywords") or [])
    for r in sorted(_KEYWORDS_ADDED):
        if r > rev:
            kws += [k for k in _KEYWORDS_ADDED[r] if k not in kws]
    return {**profile, "keywords": kws, "keywords_rev": PROFILE_DEFAULT["keywords_rev"]}, True
APPLICANT_DEFAULT = {"name": "", "address": "", "email": "", "phone": "", "linkedin": "", "website": "",
                     "signoff": "Veuillez agréer, Madame, Monsieur, l'expression de mes salutations distinguées.",
                     # application forms ('Open and fill the application'): never a password
                     "civility": "", "first_name": "", "last_name": "", "postal_code": "", "city": "", "country": "France",
                     "nationality": "", "degree": "", "school": "", "grad_year": "", "field_of_study": "",
                     "work_authorization": "",  # 'yes' (allowed to work in France) | 'visa' (needs sponsorship) | '' (not said)
                     "how_heard": "Site carrière de l'entreprise",
                     # questions many forms ask (20 Nov 2026): '' leaves them to the user
                     "salary_expectation": "",  # gross per year in euros, e.g. '38000'
                     "availability": "",  # 'immediately' | '1 month' | '3 months'
                     "english_level": "",  # 'B2' | 'C1' | 'C2'
                     "current_position": "",  # current or last job title ('Poste actuel')
                     # answers to the questions forms ask again and again (27 Nov 2026); '' leaves each one to the user
                     "french_level": "",  # 'native' | 'C2' | 'C1' | 'B2'
                     "years_experience": "",  # professional experience, in years ('1')
                     "full_time": "",  # 'yes' | 'no': looking for a full-time role
                     "onsite": "",  # 'yes': on-site and hybrid work in the user's city are fine
                     "current_employer": "",  # current company ('' when none)
                     "applied_before": "",  # 'no': never applied or interviewed at the companies asking
                     "public_official": "",  # 'no': neither the user nor close family a public official
                     "accommodation": "",  # 'no': no adjustment needed for the interviews
                     "eeo": "",  # 'decline': 'I don't wish to answer' to voluntary diversity questions
                     "ai_drafts": True,  # open questions drafted by AI from the CV (only with the CV consent), for the user to check

                     # accounts the app creates on the websites (a password per website, in data/accounts.json)
                     "account_email": "",  # '' = the email above
                     "accept_terms": False}  # the app ticks a website's terms box only when the user allowed it
