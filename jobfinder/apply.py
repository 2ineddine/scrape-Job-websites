"""apply.py - 'Open and fill the application': the offer's application form opened in a browser window the app controls, on
the user's own computer, with the user's details and a short message written for the offer filled in.

Accounts: when a website asks the candidate to sign in, the app signs in with the account it created there before, or
creates one (the user's account email, a strong password generated for that website alone, kept in data/accounts.json on
this computer only). The window keeps its own browser profile (data/apply_browser), so sessions last.

What the window never does: submit an application, attach a file (the CV and the letter are the user's), get around a
captcha, tick a newsletter or partner-offers box, or tick a website's terms box unless the user allowed it in Settings. It
fills only EMPTY fields, so a value the website or the user gave is never replaced. Pages its rules do not understand are
read once by the Claude API (claude_forms.py: structure only, never the user's details), and the answer is saved.

The window lives in one worker thread (Playwright's objects belong to the thread that made them): the app sends it
requests and reads back what happened."""
from __future__ import annotations

import json
import os
import re
import secrets
import string
import sys
import threading
import time
import unicodedata
from collections import deque
from pathlib import Path
from urllib.parse import urlparse

from . import claude_forms
from .config import DATA_DIR, LOG

PROFILE_DIR = DATA_DIR / "apply_browser"


# --------------------------------------------------------------------------- the user's details, as the forms ask them
def _fold(s) -> str:
    """lower case, no accents, one space: 'Prénom *' -> 'prenom *'."""
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", s).strip()


def split_name(name: str) -> tuple[str, str]:
    """'Jean-Marc Dupont Moretti' -> ('Jean-Marc', 'Dupont Moretti'): the first word is the first name."""
    parts = (name or "").split()
    return (parts[0], " ".join(parts[1:])) if parts else ("", "")


# France's regions by department (the first 2 digits of a postal code; 3 overseas): an address's 'État' / 'State' / 'Région'
# (Eightfold, 18 Dec 2026: STMicroelectronics' required 'État', its list holding the regions and the departments)
_REGIONS = {"Auvergne-Rhône-Alpes": "01 03 07 15 26 38 42 43 63 69 73 74",
            "Bourgogne-Franche-Comté": "21 25 39 58 70 71 89 90", "Bretagne": "22 29 35 56",
            "Centre-Val de Loire": "18 28 36 37 41 45", "Corse": "20", "Grand Est": "08 10 51 52 54 55 57 67 68 88",
            "Hauts-de-France": "02 59 60 62 80", "Île-de-France": "75 77 78 91 92 93 94 95", "Normandie": "14 27 50 61 76",
            "Nouvelle-Aquitaine": "16 17 19 23 24 33 40 47 64 79 86 87",
            "Occitanie": "09 11 12 30 31 32 34 46 48 65 66 81 82", "Pays de la Loire": "44 49 53 72 85",
            "Provence-Alpes-Côte d'Azur": "04 05 06 13 83 84", "Guadeloupe": "971", "Martinique": "972", "Guyane": "973",
            "La Réunion": "974", "Mayotte": "976"}
_REGION_OF = {d: r for r, ds in _REGIONS.items() for d in ds.split()}
# the departments, for a list of them only (Thales on Phenom, 18 Dec 2026: its required 'state*' lists 'Ain', 'Aisne'…)
_DEPARTMENTS = dict(x.split(":") for x in re.split(r"\s+(?=\d)", 
    "01:Ain 02:Aisne 03:Allier 04:Alpes-de-Haute-Provence 05:Hautes-Alpes 06:Alpes-Maritimes 07:Ardèche 08:Ardennes "
    "09:Ariège 10:Aube 11:Aude 12:Aveyron 13:Bouches-du-Rhône 14:Calvados 15:Cantal 16:Charente 17:Charente-Maritime "
    "18:Cher 19:Corrèze 2A:Corse-du-Sud 2B:Haute-Corse 21:Côte-d'Or 22:Côtes-d'Armor 23:Creuse 24:Dordogne 25:Doubs "
    "26:Drôme 27:Eure 28:Eure-et-Loir 29:Finistère 30:Gard 31:Haute-Garonne 32:Gers 33:Gironde 34:Hérault "
    "35:Ille-et-Vilaine 36:Indre 37:Indre-et-Loire 38:Isère 39:Jura 40:Landes 41:Loir-et-Cher 42:Loire 43:Haute-Loire "
    "44:Loire-Atlantique 45:Loiret 46:Lot 47:Lot-et-Garonne 48:Lozère 49:Maine-et-Loire 50:Manche 51:Marne "
    "52:Haute-Marne 53:Mayenne 54:Meurthe-et-Moselle 55:Meuse 56:Morbihan 57:Moselle 58:Nièvre 59:Nord 60:Oise 61:Orne "
    "62:Pas-de-Calais 63:Puy-de-Dôme 64:Pyrénées-Atlantiques 65:Hautes-Pyrénées 66:Pyrénées-Orientales 67:Bas-Rhin "
    "68:Haut-Rhin 69:Rhône 70:Haute-Saône 71:Saône-et-Loire 72:Sarthe 73:Savoie 74:Haute-Savoie 75:Paris "
    "76:Seine-Maritime 77:Seine-et-Marne 78:Yvelines 79:Deux-Sèvres 80:Somme 81:Tarn 82:Tarn-et-Garonne 83:Var "
    "84:Vaucluse 85:Vendée 86:Vienne 87:Haute-Vienne 88:Vosges 89:Yonne 90:Territoire de Belfort 91:Essonne "
    "92:Hauts-de-Seine 93:Seine-Saint-Denis 94:Val-de-Marne 95:Val-d'Oise 971:Guadeloupe 972:Martinique 973:Guyane "
    "974:La Réunion 976:Mayotte"))


def _french_code(postal_code: str, country: str) -> str:
    """'75011' -> '75', '97400' -> '974', '20090' -> '2A' (Corsica: 200-201 south, 202-206 north); '' abroad."""
    pc = re.sub(r"\s", "", postal_code or "")
    if not re.fullmatch(r"\d{5}", pc) or (country and not re.search(r"france", country, re.I)):
        return ""
    if pc.startswith("97"):
        return pc[:3]
    if pc.startswith("20"):
        return "2A" if pc[2] in "01" else "2B"
    return pc[:2]


def region_of(postal_code: str, country: str = "France") -> str:
    """'75011' -> 'Île-de-France': the region of a French postal code ('' abroad or unknown)."""
    code = _french_code(postal_code, country)
    return _REGION_OF.get("20" if code in ("2A", "2B") else code, "")


def department_of(postal_code: str, country: str = "France") -> str:
    """'75011' -> 'Paris', '92100' -> 'Hauts-de-Seine': the department of a French postal code ('' abroad or unknown)."""
    return _DEPARTMENTS.get(_french_code(postal_code, country), "")


def form_values(ap: dict) -> dict:
    """The applicant's settings -> the value of every kind of form field ('' when not given)."""
    first, last = ap.get("first_name") or "", ap.get("last_name") or ""
    if not (first or last):
        first, last = split_name(ap.get("name", ""))
    lines = [x.strip() for x in (ap.get("address") or "").splitlines() if x.strip()]
    m = re.search(r"\b(\d{5})\s+([^\n,]+)", ap.get("address") or "")  # '75011 Paris' in the letter's address
    street = next((x for x in lines if not re.match(r"\d{5}\b", x)), "")
    auth = ap.get("work_authorization") or ""
    return {
        "first_name": first, "last_name": last, "full_name": f"{first} {last}".strip(),
        "email": ap.get("email", ""), "phone": ap.get("phone", ""),
        "address": street, "postal_code": ap.get("postal_code") or (m[1] if m else ""),
        "city": ap.get("city") or (m[2].strip() if m else ""), "country": ap.get("country", ""),
        "region": region_of(ap.get("postal_code") or (m[1] if m else ""), ap.get("country") or "France"),
        # (no field of its own: a 'region' list holding the departments only takes it)
        "department": department_of(ap.get("postal_code") or (m[1] if m else ""), ap.get("country") or "France"),
        "linkedin": ap.get("linkedin", ""), "website": ap.get("website", ""),
        "civility": ap.get("civility", ""), "nationality": ap.get("nationality", ""),
        "degree": ap.get("degree", ""), "school": ap.get("school", ""), "grad_year": str(ap.get("grad_year") or ""),
        "field_of_study": ap.get("field_of_study", ""), "how_heard": ap.get("how_heard", ""),
        # yes / no questions: '' leaves them to the user
        "work_authorization": "yes" if auth == "yes" else "no" if auth == "visa" else "",
        "sponsorship": "no" if auth == "yes" else "yes" if auth == "visa" else "",
        # questions many forms ask: '' leaves them to the user
        "salary": re.sub(r"\D", "", str(ap.get("salary_expectation") or "")),
        "availability": {"immediately": "Immédiatement", "1 month": "Sous 1 mois", "3 months": "Sous 3 mois"}.get(
            ap.get("availability") or "", ap.get("availability") or ""),
        "english": {"B2": "Professionnel (B2)", "C1": "Courant (C1)", "C2": "Bilingue (C2)"}.get(
            ap.get("english_level") or "", ap.get("english_level") or ""),
        "language": {"B2": "Professionnel (B2)", "C1": "Courant (C1)", "C2": "Bilingue (C2)"}.get(
            ap.get("english_level") or "", ap.get("english_level") or ""),  # a language list: English, at that level
        "current_position": ap.get("current_position", ""),
        "phone_code": "+33" if re.search(r"france", ap.get("country") or "France", re.I) else "",
        "phone_type": "Mobile" if ap.get("phone") else "",  # Workday's 'Phone Device Type': Mobile / Landline
        "worked_before": "",  # answered from the user's CV when the app gives it (_cv_text): _worked_before
        "subject": "",  # 'Candidature : <the offer>' once the offer's title is known (values['position'])
        # 'are you an employee of <the company> / a candidate from its group?': no employer in the settings, so no
        "employee": "" if (ap.get("current_employer") or "").strip() else "no",
        "relocation": "yes" if (ap.get("city") or (m[2].strip() if m else "")) else "",  # only where it names the city
        # the user's answers to questions forms ask again and again (Settings, 27 Nov 2026); '' leaves them to the user
        "french": _LEVEL_WORDS.get(ap.get("french_level") or "", ""),
        "eu_national": "yes" if _EU_NATIONALITY.search(_fold(ap.get("nationality") or "")) else
        ("no" if (ap.get("nationality") or "").strip() else ""),
        "years_experience": re.sub(r"\D", "", str(ap.get("years_experience") or "")),
        "full_time": ap.get("full_time") or "",
        "contract_type": "CDI" if ap.get("full_time") == "yes" else "",
        "onsite": ap.get("onsite") or "",
        "current_company": ap.get("current_employer") or "",
        "applied_before": ap.get("applied_before") or "",
        "public_official": ap.get("public_official") or "",
        "accommodation": ap.get("accommodation") or "",
        "eeo": "decline" if ap.get("eeo") == "decline" else "",
    }


_LEVEL_WORDS = {"native": "Langue maternelle (natif)", "C2": "Bilingue (C2)", "C1": "Courant (C1)", "B2": "Professionnel (B2)"}
_EU_NATIONALITY = re.compile(r"^(?:franc|french|allemand|german|belg|ital|espagnol|spanish|portug|neerland|dutch|luxemb|autrich|"
                             r"austria|irland|irish|grec|greek|polon|polish|roumain|romanian|bulgar|tcheque|czech|slovaq|slovak|"
                             r"sloven|croat|hongr|hungar|suedois|swedish|danois|danish|finland|finnish|eston|leton|latvian|"
                             r"lituan|lithuan|maltais|maltese|chypr|cypriot|suisse|swiss|norveg|norweg|island|iceland|liechten)")


# --------------------------------------------------------------------------- which field asks for what
# the browser's own autofill names (the most reliable sign when a form gives it)
_AUTOCOMPLETE = {"given-name": "first_name", "family-name": "last_name", "name": "full_name", "email": "email",
                 "tel": "phone", "tel-national": "phone", "postal-code": "postal_code", "address-level2": "city",
                 "country": "country", "country-name": "country", "street-address": "address",
                 "address-line1": "address", "url": "website", "honorific-prefix": "civility"}
# label / name / id / placeholder words, on the folded text; the first that matches wins (the most specific first)
_SKILL = r"(?!.{0,25}\b(?:with|using|in|on|of|avec|en|sur)\s+(?!(?:a |an |un |une |the |this |ce |cette )?(?:similar|similaire|poste|role|position|field|domaine|industry|professional|total)))"  # (years of experience in general, never with one skill: 'with C#')
_RULES = [
    # never answered by the app, whatever else they say: who used AI to apply, an arbitration agreement (the user's)
    ("never", r"arbitrat|without (?:using |the use of |the help of )?(?:any )?(?:ai\b|artificial)|ai.generated|generated by ai|"
              r"sans (?:utiliser |l.aide de |recours a )?(?:l.)?(?:ia\b|intelligence artificielle)|class action"),
    # voluntary diversity questions (27 Nov 2026, US forms on Greenhouse: 'VeteranStatus', 'Race', 'Disability Status'):
    # 'I don't wish to answer' when the user chose so
    ("eeo", r"veteran|\brace\b|ethnic|hispanic|latino|disabilit|sexual orientation|transgender|travailleur handicape|\brqth\b"),
    ("salary", r"salair|salary|pretention|remuneration (?:souhait|attendu|envisag)|compensation|expected (?:pay|package)|"
               # 'Quelles sont vos attentes salariales ?' (Pennylane, 27 Nov 2026)
               r"package (?:souhaite|attendu)|desired pay|attentes? (?:salariales?|de (?:salaire|remuneration))|salarial"),
    ("availability", r"disponibilit|\bavailability\b|start date|date de (?:debut|demarrage|prise de poste)|when (?:can|could) you start|"
                     r"available to start|earliest start|notice period|preavis|when (?:are|would) you (?:be )?available|"
                     # 'À partir de quelle date êtes-vous disponible ?', 'Quand serais-tu disponible pour commencer ?' (27 Nov)
                     r"(?:quand|quelle date|a partir de quand).{0,40}disponible|disponible (?:a partir|des le|pour commencer)|"
                     # 'When is the earliest you would want to start working with us?'
                     r"earliest.{0,40}start|start working with us|quand (?:pourriez|pouvez|pourrais|peux).(?:vous|tu) commencer|"
                     # 'Are you able to start your internship in January?' (Mirakl, 27 Nov 2026): yes when available now
                     r"(?:able|available|ready) to (?:start|begin|commence)"),
    ("english", r"anglais|english"),
    # an address's region, asked alone: 'État', 'State*', 'State/Province', 'Région' (never 'Région souhaitée', 'État civil',
    # 'State your motivation': only these words, and a list's 'Sélectionner')
    ("region", r"^(?:etat|state|province|region)(?:\s*(?:/|or|ou)\s*(?:province|region|state|etat|departement))?[\s*:]*"
               r"(?:(?:selectionn|select|choisi|choos|pick)\w*[\s.]*)?$"),
    # 'What is your French level?', 'Do you speak fluent French?' (never a French citizen, a French bank, a French company,
    # nor the French state: 18 Dec 2026, STMicroelectronics' 'vérification … auprès du gouvernement français ?' read as a
    # language question)
    ("french", r"(?<!gouvernement )(?<!etat )(?<!territoire )(?<!administration )(?<!autorites )"
               r"(?:\bfrench\b|\bfrancais\b|langue francaise)(?!\s*(?:citizen|national|nationality|passport|bank|company|"
               r"entity|law|social|tax|govern|state\b|authorit|administration|territor))"),
    ("eu_national", r"national of (?:a|an|one of the) (?:member state|eu\b|european)|\beu(?:ropean union)? (?:citizen|national)|"
                    r"citoyen(?:ne)? (?:de l.union europeenne|europeen)|ressortissant|\beea\b|espace economique europeen"),
    # 'Combien d'années d'expérience professionnelle as-tu dans un poste similaire ?' (Theodo): in general only
    ("years_experience", r"(?:how many|combien d.?)\s*(?:years?|annees?|ans)\s+(?:of\s+|d.)?(?:(?:total|professional|relevant|work)\s+)?"
                         r"(?:experience|exp)(?:\s+professionnelle)?(?:\s+(?:do you have|have you got|avez.vous|as.tu))?"
                         r"(?:\s+(?:in (?:a |this |the )?(?:similar )?(?:role|position|job)|dans un poste similaire|au total|"
                         r"in total|overall))?[\s?*:]*$|"
                         r"^\W*(?:(?:total|professional|relevant|work) )?(?:years of (?:(?:professional|relevant|work|total) )?experience|"
                         r"(?:nombre d.)?annees d.experience(?: professionnelle)?)[\s?*:]*$"),
    ("full_time", r"(?:seeking|looking for|interested in|available for|recherchez|cherchez).{0,30}(?:full.?time|temps plein|\bcdi\b)|"
                  r"(?:full.?time|temps plein) (?:role|position|job|poste|emploi)\s*\?"),
    # 'We are in office 5 days a week. Does this work for you?', 'This role is hybrid…' (an office elsewhere: the user's)
    ("onsite", r"(?:in|at|from) (?:the|our) office|office.{0,30}\b(?:days?|jours?)\b|\bon.?site\b|\bhybrid|presentiel|"
               r"sur site|\d (?:days?|jours?) (?:a|per|par) (?:week|semaine)|office.based|in.office|"
               # 'Are you open to working in-person in one of our offices 25% of the time?' (Anthropic, 27 Nov 2026)
               r"\bin.person\b|(?:in|from|at) one of our offices"),
    # (Alan on Ashby, 18 Dec 2026: 'Current or last company')
    ("current_company", r"current (?:or (?:last|latest|most recent|previous) )?(?:company|employer|organi[sz]ation)|"
                        r"most recent (?:company|employer)|(?:entreprise|societe|employeur) actuel|"
                        r"derni(?:er|ere) (?:employeur|entreprise)"),
    # 'Quel type de contrat recherchez-vous ?' (Parrot, 27 Nov 2026): a permanent job when the user looks for one
    ("contract_type", r"type de contrat|types? of contract|contract type|kind of contract|contrat (?:recherche|souhaite|vise)"),
    ("applied_before", r"(?:have|did) you (?:ever |previously |already )?(?:applied|interviewed)|same position within|"
                       r"(?:applied|interviewed)\b.{0,50}\b(?:before|previously|in the (?:last|past))|"
                       r"(?:avez|as).(?:vous|tu) deja (?:postule|candidate|passe)"),
    ("public_official", r"public official|politically exposed|politiquement expose"),
    ("accommodation", r"reasonable accom|accommodations?\b.{0,30}(?:interview|application|process)|"
                      r"amenagements? (?:raisonnables?|pour l.entretien|du processus)"),
    # 'Have you ever worked at MongoDB before?' (27 Nov 2026): no, unless the user's CV names that company (_worked_before)
    ("worked_before", r"(?:have|did) you (?:ever |previously |already )?(?:worked|been employed|been an? (?:employee|intern|"
                      r"contractor)) (?:at|for|with|by|in)\b|(?:avez|as).(?:vous|tu) (?:deja |precedemment )?(?:travaille|ete "
                      r"(?:salarie|employe|stagiaire)) (?:chez|pour|a|au sein)|\bformer (?:employee|intern)\b|"
                      r"ancien(?:ne)? (?:salarie|collaborat|employe|stagiaire)"),
    ("employee", r"(?:currently |already |presently )?(?:an? )?(?:employee|staff member) (?:at|of|with)\b|"
                 r"candidate from the .{1,40} group|internal candidate|candidat(?:e)? interne|(?:etes|es).vous (?:deja |actuellement )?"
                 r"(?:salarie|collaborat|employe)"),
    ("country", r"(?:which|what|in which) country|(?:quel|dans quel) pays"),
    # 'In what cities are you available to work?' (Datadog, 27 Nov 2026: a list of its offices): the user's city
    ("city", r"where are you (?:currently )?(?:based|located)|(?:which|what|in which|in what) cit(?:y|ies)|"
             r"(?:quelle|dans quelle)s? villes?"),
    ("phone_type", r"(?:phone|telephone) (?:device )?type|type de (?:telephone|numero)|device type"),
    # a visa asked with options that speak of relocating (Qonto on Ashby, 18 Dec 2026: 'Do you need a visa sponsorship to work
    # in one of our locations?' - 'Yes - I need a visa and I would like to relocate' / 'No - I already have a visa or a
    # European nationality'): the visa question, never a relocation
    # whether the user may work WITHOUT a sponsorship is the right to work, 'Yes' (Akeneo on Teamtailor, 18 Dec 2026: 'Are you
    # currently authorized to work in this job location without requiring visa sponsorship now or at any point in the
    # future?' read as the sponsorship question and answered 'No': the website then locked its form, a screening failed)
    ("work_authorization", r"(?:authori[sz]ed|eligible|able|allowed|permitted|entitled|right|legally) (?:\w+ ){0,3}to work\b"
                           r"[^?]{0,90}\bwithout (?:\w+ ){0,4}(?:sponsor|visa)|(?:can|could|may) you (?:legally )?work\b[^?]{0,90}"
                           r"\bwithout (?:\w+ ){0,4}(?:sponsor|visa)|autorise.{0,25}travailler[^?]{0,90}\bsans (?:\w+ ){0,4}"
                           r"(?:visa|parrainage|sponsor)"),
    ("sponsorship", r"(?:need|require)s? (?:a |an |any )?(?:work )?(?:visa|sponsorship)|visa sponsorship|sponsorship (?:to|for) "
                    r"work|besoin d.(?:un )?(?:visa|parrainage)"),
    ("relocation", r"relocat|demenag|based in|currently (?:located|living|residing) in|located in|base(?:e)? a |vivez.vous (?:a|en)|"
                   r"habitez.vous (?:a|en)|resid(?:e|ez) (?:a|en)"),
    ("current_position", r"current (?:position|job title|job|role|title|occupation)|poste actuel|fonction actuelle|^\W*headline\b|"
                         r"emploi actuel|dernier poste|last (?:position|job title)|(?:votre |your )?titre actuel"),
    ("phone_code", r"indicatif|country code|code pays|code du pays|dial(?:ling)? code|phone prefix|prefixe"),
    # a message's subject (a form sent as an email, 27 Nov 2026: 'Objet (obligatoire)'): 'Candidature : <the offer>'
    ("subject", r"^\W*(?:objet|subject)(?: (?:du message|de (?:votre|la) (?:demande|candidature)|of (?:your|the) "
                r"(?:message|email|application)))?\W*(?:\(?(?:obligatoire|required)\)?)?\W*$"),
    ("position", r"poste (?:recherche|souhaite|vise|convoite)|intitule du poste|position (?:applied|sought|desired)|"
                 r"desired (?:position|role|job)|job (?:applied|you are applying)|poste pour lequel"),
    ("cover_letter", r"cover letter|lettre de motivation|\bmotivations?\b|message (?:to|au|pour le) recrut|"
                     r"^\W*(?:votre |your |un |a )?message\b|"
                     r"why (?:do you want|are you interested|would you like|you)|pourquoi (?:souhaitez|voulez|vous)|"
                     r"tell us (?:about yourself|why|more about you)|parlez.nous de vous|presentez.vous"),
    ("how_heard", r"how did you (?:\w+ )?(?:hear|find|learn|discover|come across)|where did you (?:\w+ )?(?:hear|find|learn|see)|"
                  r"comment as.tu (?:connu|entendu|trouve|decouvert)|entendu parler de|heard (?:about|of) us|how (?:did|do) you know about|comment avez.vous (?:connu|entendu|trouve|decouvert)|"
                  r"ou avez.vous (?:vu|trouve|connu)|(?<!open-)(?<!open )\bsource\b|referral source|canal|"
                  # 'Please can you tell us how you found us?'
                  r"how you (?:found|heard|learned) (?:about |of )?us|comment nous (?:avez.vous|as.tu) (?:connu|trouve)"),  # never 'open-source'
    ("sponsorship", r"sponsor|\bvisa\b"),
    ("work_authorization", r"authori[sz]|right to work|legally (?:able|eligible|allowed)|eligible to work|"
                           r"autorise.{0,25}travailler|autorisation de travail|permis de travail|titre de sejour|work permit|permit to work"),
    ("nationality", r"nationalit|citizenship"),
    ("email", r"e.?mail|courriel|adresse electronique|\bmail\b|your.mail"),
    ("linkedin", r"linked.?in"),
    ("website", r"website|site (?:web|internet|personnel)|portfolio|github|gitlab|personal (?:site|page|url)"),
    # both names in one field ('Nom et prénom'), before the rules for each name
    ("full_name", r"full.?name|legal name|nom complet|nom (?:et|&|,)? ?prenom|prenom (?:et|&|,)? ?nom|first and last name"),
    ("first_name", r"first.?name|given.?name|fore.?name|\bprenom|\bfname\b"),
    ("last_name", r"last.?name|family.?name|sur.?name|nom de famille|\blname\b|^nom\b(?! complet)|\bnom\s*\*?$"),
    ("full_name", r"full.?name|nom complet|nom et prenom|prenom et nom|^name\b|^your name|votre nom"),
    # (never 'tel que' / 'tel qu'il': 'such as', ICM's 'conservation de ma candidature … tel que cela est présenté', 18 Dec 2026)
    # never 'spell out your name phonetically' (Akeneo on Teamtailor, 18 Dec 2026: the phone number typed there)
    ("phone", r"phone(?!ti)|telephone|\bmobile\b|portable|\btel\b(?! qu)|cellulaire"),
    ("postal_code", r"\bpostal\b|code postal|post ?code|\bzip\b|\bcp\b"),  # never 'adresse postale' (an address)
    ("city", r"\bcity\b|\bville\b|\btown\b|localite|commune|\blocation\b|localisation|lieu de residence|"
             r"where are you (?:based|located)|ou (?:etes|habitez).vous"),
    ("country", r"country|\bpays\b"),
    ("address", r"address|adresse|\bstreet\b|\brue\b"),
    ("civility", r"civilite|civility|salutation|\bgenre\b(?!\s+d)|\bgender\b|\bsexe\b|(?<!job )(?<!position )(?<!poste )(?<!post )\btitle\b(?! (?:of|du|de))|"
                 r"(?<!job )(?<!poste )\btitre\b(?! (?:du|de|of))"),
    ("language", r"^langue|\blangue ?\d|\blangues?\b|language|langueniveau"),
    ("grad_year", r"graduation|annee d.obtention|annee de (?:diplome|sortie)|year of (?:graduation|completion)|promotion|"
                  # 'En quelle année as-tu/vas-tu recevoir ton diplôme ?' (Theodo, 27 Nov 2026)
                  r"(?:quelle|which|what) (?:annee|year).{0,40}(?:diplom|graduat|degree)|"
                  # 'When is your graduate date?' (Harmattan AI, 27 Nov 2026)
                  r"graduat\w* date|date (?:of|de) (?:graduation|diplom)|when (?:is|was|will) (?:be )?your graduat"),
    ("field_of_study", r"field of study|\bmajor\b|discipline|specialit|domaine d.etudes|filiere"),
    ("school", r"school|universit|\becole\b|etablissement|institution|college"),
    ("degree", r"degree|diplome|diploma|niveau d.etudes|niveau de formation|education level|highest (?:level|qualification)|"
               r"\bqualifications?\b"),
]
_RULES = [(k, re.compile(rx)) for k, rx in _RULES]
# the first rules are questions, checked before _OTHER: up to the user's own details (email first). Counted, never a fixed
# number (27 Nov 2026: 3 rules added before 'relocation' moved 'sponsorship' out of the questions; '…require employer
# sponsorship?' then read as a field about an employer)
_QUESTIONS = next(i for i, (k, _) in enumerate(_RULES) if k == "email")
# a field about someone else, or a company: never filled with the user's details
_OTHER = re.compile(r"entreprise|company|societe|employ(?:er|eur|e|ee)\b|recruteur|\breferent|manager|\breference|parrain|"
                    r"\br[eé]f[eé]r[eé]|\breferred|\breferral|coopt|"
                    r"piece jointe|pieces jointes|attachment|nom du fichier|file ?name|nom du document|"
                    r"\bref\b|code promo|captcha|search|recherch|code pays|country code|indicatif|password|mot de passe|"
                    r"utilisateur|user.?name|identifiant|\blogin\b")
_PLACEHOLDER = re.compile(r"^$|^-+|select|choisi|selectionn|choose|veuillez|please|^\.\.\.")
_YES, _NO = re.compile(r"^\s*(oui|yes)\b", re.I), re.compile(r"^\s*(non|no)\b", re.I)


def _kinds_said(text: str, tag: str) -> list:
    """What a field's words ask for: every detail rule that matches, in the rules' order (the first is the answer); []
    when they say nothing known; [False] for a field about someone else or a company (never the user's)."""
    if tag == "textarea":  # a free text box: the cover letter, or a yes / no question asked there (Algolia: sponsorship)
        r = dict(_RULES)
        if r["cover_letter"].search(text):
            return ["cover_letter"]
        if r["sponsorship"].search(text):
            return ["sponsorship"]
        if r["work_authorization"].search(text):
            return ["work_authorization"]
        if len(text) <= 80:  # a short fact asked in a box (Workable, 27 Nov 2026: '* Linkedin', '* Github profile';
            # Lever, BlaBlaCar: 'What is your level of English?', 'Are you based in Paris or ready to relocate?')
            return next(([k] for k in ("never", "linkedin", "website", "salary", "availability", "how_heard", "english", "french",
                                       "eu_national", "years_experience", "full_time", "contract_type", "onsite",
                                       "current_company",
                                       "applied_before", "public_official", "accommodation", "relocation", "city", "country")
                         if r[k].search(text)), [])
        if len(text) <= 160:  # salary and start date, with how to write them ('…a gross annual range in Euros (EUR)')
            return next(([k] for k in ("never", "salary", "availability", "accommodation") if r[k].search(text)), [])
        return []
    for kind, rx in _RULES[:_QUESTIONS]:  # questions may name the company ('how did you hear about our company?')
        if rx.search(text):
            return [kind]
    if _OTHER.search(text):
        return [False]
    out = []
    for kind, rx in _RULES[_QUESTIONS:]:
        if rx.search(text) and not (kind == "address" and re.search(r"e.?mail|courriel|electronique", text)):
            out.append(kind)
    if "grad_year" in out:  # the year of the degree is asked ('En quelle année vas-tu recevoir ton diplôme ?'), not the degree
        out = [k for k in out if k != "degree"]
    return out


def field_kind(f: dict) -> str | None:
    """A field's description (from the page) -> what it asks for, or None."""
    ac = (f.get("autocomplete") or "").lower().split()
    for token in ac:
        if token in _AUTOCOMPLETE:
            return _AUTOCOMPLETE[token]
    if f.get("type") in ("radio", "checkbox"):
        said = _kinds_said(_fold(f.get("group")), f.get("tag"))
        if not said and f.get("type") == "radio":  # Chronopost: 'Madame*' 'Monsieur*' named 'id_civilite'
            said = _kinds_said(_fold(f"{f.get('name') or ''} {f.get('elid') or ''}"), f.get("tag"))
        return (said[0] or None) if said else None
    # the words a person reads first (label, placeholder), the page's technical names second: 'Prénom' with a technical
    # name ending in 'Nom' is no 'Prénom Nom' field
    for keys in (("label", "aria", "placeholder"), ("name", "elid")):
        own = _fold(" ".join(f.get(k) or "" for k in keys))
        said = _kinds_said(own, f.get("tag")) if own else []
        if said:
            return said[0] or None  # False (someone else's field) -> None
    near = _fold(f.get("near"))  # no label: the words beside the field ('Full name *' above an input whose placeholder
    # is 'John Doe'), only when they name one thing (a row 'Prénom Nom' names two). A text box's question may be longer: its
    # rules keep to the facts ('What are your salary expectations? Please provide a gross annual range…', BlaBlaCar)
    # (a date picker takes nothing but a date: its question may be long too - Ashby's 'Potential Start Date When would you
    # be available for this new job ?', 1 Dec 2026)
    longer = f.get("tag") == "textarea" or re.search(_DATE_PICKER, f.get("placeholder") or "", re.I)
    if near and (len(near) <= 60 or (longer and len(near) <= 160)):
        said = _kinds_said(near, f.get("tag"))
        if len(set(said)) == 1:
            return said[0] or None
    if f.get("tag") == "input":  # the field's own type, when no word said anything
        return {"email": "email", "tel": "phone"}.get(f.get("type"))
    return None


_HOLDS_PERMIT = re.compile(r"(?:have|hold|i am|i'm)\b.{0,30}(?:permit|authori[sz]|allowed|eligible|right) (?:to work|de travail)|"
                           r"(?:permit|authori[sz]\w*|allowed|eligible|right) to work|autorise.{0,20}travailler|"
                           r"(?:j.ai|dispose d.un|possede) (?:un |le )?(?:permis|titre|droit)", re.I)
_NEEDS_PERMIT = re.compile(r"need|require|request|besoin|demander|sponsor|not\b|pas\b|n.ai pas", re.I)


# a language's levels, highest first: an option is chosen at the user's level or the nearest below, never above ('Native'
# never for a C2: 27 Nov 2026, the English list's 'Native' was taken for 'Bilingue (C2)')
_LEVELS = [r"natif|native|maternel|mother tongue|langue natale|first language", r"\bc2\b|bilingu|full professional",
           r"\bc1\b|courant|fluent|fluency|advanced|avance", r"\bb2\b|professionn|upper.intermediate|intermediaire (?:avance|superieur)"]


def _level_index(want: str):
    if re.search(r"natif|native|maternel|mother", want):
        return 0
    m = re.search(r"\b([abc][12])\b", want)
    if m:
        return {"c2": 1, "c1": 2, "b2": 3}.get(m[1])
    return 1 if "bilingu" in want else 2 if re.search(r"courant|fluent", want) else None


def _level_choice(options, opts, want) -> int | None:
    start = _level_index(want)
    if start is None:
        return None
    yes = next((i for i, o in enumerate(options) if _YES.match(o)), None)
    if yes is not None:  # 'Do you speak fluent French?': yes from C1 up
        return yes if start <= 2 else None
    for rx in _LEVELS[start:]:
        hit = next((i for i, o in enumerate(opts) if i and re.search(rx, o) and not re.search(r"\bnot\b|\bpas\b|\bnon\b", o)), None)
        if hit is not None:
            return hit
    return None


def pick_option(options: list[str], kind: str, value: str) -> int | None:
    """The index of the select option that says the value, or None. Never the empty first option."""
    want = _fold(value)
    if not want:
        return None
    opts = [_fold(o) for o in options]
    if kind == "civility":
        rx = re.compile(r"^(m\.?|mr\.?|monsieur|mister|homme|masculin|male|man)$") if want in ("m.", "m", "monsieur", "mr") else \
            re.compile(r"^(mme\.?|mrs\.?|ms\.?|madame|mlle|femme|feminin|female|woman)$")
        return next((i for i, o in enumerate(opts) if rx.match(re.sub(r"[\s*:]+$", "", o))), None)  # 'Monsieur*'
    if kind in ("english", "french", "language") and _level_index(want) is not None and \
            any(re.search(r"\b[abc][12]\b|natif|native|maternel|bilingu|courant|fluent|advanced|avance|intermedi|debutant|beginner|"
                          r"proficien|notions|^yes|^oui", o) for o in opts):
        return _level_choice(options, opts, want)
    if kind == "eeo":  # 'I don't wish to answer', 'Decline To Self Identify'
        return next((i for i, o in enumerate(opts) if i and re.search(
            r"declin|don.?t wish|do not wish|prefer not|choose not|not (?:to )?(?:answer|disclose|say|self.identify)|"
            r"ne (?:souhaite|veux) pas|sans reponse|i don.?t want", o)), None)
    if kind == "onsite" and want == "yes":  # yes / no, or the ways of working ('onsite with 2 days remote', '100% remote')
        yes = next((i for i, o in enumerate(options) if _YES.match(o)), None)
        return yes if yes is not None else next((i for i, o in enumerate(opts) if i and re.search(
            r"on.?site|sur site|presentiel|hybrid|bureau|office", o) and not re.search(
            r"100 ?%|full(?:y)? remote|entierement|complet|remote only|only remote", o)), None)
    if kind == "years_experience" and want.isdigit():  # '0-2', '1 à 3 ans', 'Moins de 2 ans', '5+', 'Plus de 10 ans'
        n = int(want)
        for i, o in enumerate(opts):
            r = re.search(r"(\d+)\s*(?:-|–|a|à|to)\s*(\d+)", o)
            lt = re.search(r"(?:less than|moins de|under|fewer than|<)\s*(\d+)", o)
            gt = re.search(r"(\d+)\s*(?:\+|ans? et plus|years? (?:and|or) more)|(?:more than|plus de|over|>)\s*(\d+)", o)
            if i and ((r and int(r[1]) <= n <= int(r[2])) or (lt and n < int(lt[1])) or
                      (gt and n >= int(gt[1] or gt[2]) + (1 if gt[2] else 0)) or
                      (not (r or lt or gt) and re.fullmatch(r"\D*(\d+)\D*", o) and int(re.sub(r"\D", "", o)) == n)):
                return i
        return None
    if kind == "contract_type" and want == "cdi":  # 'CDI', 'Permanent', 'Full-time permanent', never a CDD or an internship
        return next((i for i, o in enumerate(opts) if i and re.search(r"\bcdi\b|permanent|indetermin|open.ended", o)
                     and not re.search(r"\bcdd\b|temporar|fixed|stage|intern|alternan|apprenti|freelance", o)), None)
    if kind == "nationality" and re.match(r"franc|french", want):
        return next((i for i, o in enumerate(opts) if i and re.match(r"(?:francais|francaise|french|france)\b", o)), None)
    if kind in ("work_authorization", "sponsorship", "relocation", "employee", "eu_national", "full_time", "applied_before",
                "public_official", "accommodation", "worked_before"):
        rx = _YES if want == "yes" else _NO
        hit = next((i for i, o in enumerate(options) if rx.match(o)), None)
        if hit is None and kind == "work_authorization" and want == "yes":
            # the answer in words (Lemonway, 26 Nov 2026: 'I have a permit to work in France' / 'I would need to request
            # authorization'): the one saying the right is held, never one asking for it
            hit = next((i for i, o in enumerate(opts) if i and _HOLDS_PERMIT.search(o) and not _NEEDS_PERMIT.search(o)), None)
        return hit
    if kind == "phone_type":
        return next((i for i, o in enumerate(opts) if i and re.search(r"mobile|portable|cell", o)), None)
    if kind == "degree":  # 'bac +4/5' for a Master, 'Bac+3' for a Licence (Neurones, 26 Nov 2026)
        level = 8 if re.search(r"doctor|phd|these", want) else 5 if re.search(r"master|ingenieur|engineer|msc|mba|dea|dess", want) \
            else 3 if re.search(r"licence|bachelor|bsc", want) else 2 if re.search(r"bts|dut|deug", want) else 0
        for i, o in enumerate(opts):
            m = re.search(r"bac\s*\+\s*(\d)(?:\s*(?:/|a|-|ou)\s*(\d))?", o)
            if i and level and m and int(m[1]) <= level <= int(m[2] or m[1]):
                return i
    if kind == "english":  # 'fluent in English?' yes / no, or a level list (C2, 'Bilingue', 'Courant')
        return _level_choice(options, opts, want)
    if kind == "phone_code":  # 'France (+33)', '+33', 'FR +33'
        return next((i for i, o in enumerate(opts) if i and re.search(r"\+\s?33\b|^france\b|\bfr\b.{0,4}33", o)), None)
    if kind == "language":  # a level list ('Bilingue', 'Courant') or a language list ('Anglais')
        if any(re.search(r"bilingu|courant|fluent|native|natif|intermedi|debutant|notions|operationnel|\b[abc][12]\b", o)
               for o in opts):
            return pick_option(options, "english", value)
        return next((i for i, o in enumerate(opts) if i and re.match(r"(?:anglais|english)\b", o)), None)
    if kind == "availability" and want == "immediatement" and any(_YES.match(o) for o in options[1:]):
        return next(i for i, o in enumerate(options) if i and _YES.match(o))  # 'able to start in January?': yes, available now
    if kind == "availability":
        # (a notice period asked as a list: 'Aucun' / 'None' / 'Pas de préavis' is available now)
        rx = {"immediatement": r"immediat|des que possible|asap|now|tout de suite|right away|^0\b|^aucun|^none\b|^no notice|"
                               r"pas de preavis|sans preavis"}.get(want, re.escape(want.split()[-1]))
        return next((i for i, o in enumerate(opts) if i and re.search(rx, o)), None)
    if kind == "salary":  # a range list: the one holding the amount
        amount = int(want) if want.isdigit() else 0
        for i, o in enumerate(opts):
            nums = [int(x.replace(" ", "")) * (1000 if len(x.replace(" ", "")) <= 3 else 1)
                    for x in re.findall(r"\d[\d ]*", o) if x.strip()]
            if i and len(nums) >= 2 and nums[0] <= amount <= nums[1]:
                return i
        return None
    exact = next((i for i, o in enumerate(opts) if o == want), None)
    if exact is not None:
        return exact
    if kind == "region":  # 'Ile de France', 'ILE-DE-FRANCE', 'Ardeche': the same letters; else the one list entry ending so
        key, letters = re.sub(r"[^a-z]", "", want), [re.sub(r"[^a-z]", "", o) for o in opts]  # ('Ville de Paris')
        same = next((i for i, o in enumerate(letters) if i and o == key), None)
        ends = [i for i, o in enumerate(letters) if i and o.endswith(key)]
        return same if same is not None else (ends[0] if len(ends) == 1 else None)
    if kind == "how_heard":  # 'Site carrière de l'entreprise' / 'Company website' / 'Careers page' / 'Le site Theodo'
        # (Artefact on Greenhouse, 18 Dec 2026: "Artefact's Website", 'LinkedIn', …, 'Others')
        rx = re.compile(r"site.{0,20}(?:carriere|entreprise|societe)|career|company (?:website|site)|our website|site web|"
                        r"site internet|^(?:le |notre |our |the )?(?:site|website)\b(?! d.emploi)|"
                        r"^[^,]{1,30}(?:'s|s'|') (?:website|web site|site)\b|^[a-z0-9&.-]+ (?:website|web site)$")
        site = next((i for i, o in enumerate(opts) if rx.search(o) and not re.search(r"emploi|job ?board|linkedin|indeed|"
                                                                                       r"glassdoor|jungle|teaser", o)), None)
        # no 'company website' in its list (WeScale, 27 Nov 2026: required, left empty): its 'Autre' / 'Other', the truth
        return site if site is not None else next((i for i, o in enumerate(opts) if i and re.match(r"(?:autres?|others?)\b", o)),
                                                  None)
    hits = [i for i, o in enumerate(opts) if o and (want in o or (len(o) > 3 and o in want))]
    if len(hits) == 1:
        return hits[0]  # only an unambiguous match
    if kind == "school" and not hits:  # the user's school not in the website's list (Theodo): its 'other school'
        return next((i for i, o in enumerate(opts) if i and re.match(r"(?:autre|other)\b", o)), None)
    return None


# --------------------------------------------------------------------------- the page side (Playwright)
_COLLECT = r"""() => {
  const fields = [], buttons = []; let n = 0, m = 0;
  // the page and the open shadow roots of its web components (ADP: the sign-in form drawn inside 'sdf-' elements)
  const roots = [document];
  for (let k = 0; k < roots.length && k < 400; k++)
    for (const el of roots[k].querySelectorAll('*')) if (el.shadowRoot) roots.push(el.shadowRoot);
  const all = sel => roots.flatMap(r => [...r.querySelectorAll(sel)]);
  const labelFor = el => { const r = el.getRootNode(); const l = el.id && r.querySelector ? r.querySelector(`label[for="${CSS.escape(el.id)}"]`) : null;
                           return l; };
  // the marks of an earlier reading go first: a field it marked and this one skips (now hidden, read-only) would share
  // its number with another field, and the fill or click meant for one would find two
  for (const el of all('[data-jf]')) el.removeAttribute('data-jf');
  for (const el of all('[data-jb]')) el.removeAttribute('data-jb');
  for (const el of all('[data-jff]')) el.removeAttribute('data-jff');
  const textOf = el => (el ? (el.innerText || el.textContent || '') : '').replace(/\s+/g, ' ').trim();
  const shown = el => { const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
  // file fields (hidden ones too: a styled 'upload' button hides its input): which one takes the CV
  const files = []; let q = 0;
  for (const el of all('input[type=file]')) {
    if (el.disabled) continue;
    let label = '';
    if (el.id) { const l = labelFor(el); if (l) label = textOf(l); }
    if (!label && el.closest('label')) label = textOf(el.closest('label'));
    let near = ''; let p = el.parentElement;
    for (let i = 0; i < 4 && p && !near; i++, p = p.parentElement) { const t = textOf(p); if (t && t.length < 160) near = t; }
    const id = 'jff' + (q++);
    el.setAttribute('data-jff', id);
    files.push({id, label, near, name: el.name || '', elid: el.id || '', aria: el.getAttribute('aria-label') || '',
                accept: el.accept || '', has: !!(el.files && el.files.length)});
  }
  for (const el of all('input, textarea, select')) {
    const type = (el.getAttribute('type') || el.tagName).toLowerCase();
    if (['hidden','submit','button','image','reset','file','search'].includes(type)) continue;
    if (!shown(el) && type !== 'radio' && type !== 'checkbox') continue;
    // 'readonly' does nothing on a radio or a box (HTML): they stay clickable (Eightfold, 18 Dec 2026: every radio of
    // STMicroelectronics' form is marked readonly, its questions and its background-check consent were never read)
    if (el.disabled || (el.readOnly && type !== 'radio' && type !== 'checkbox')) continue;
    let label = '';
    if (el.id) { const l = labelFor(el); if (l) label = textOf(l); }
    if (!label && el.closest('label')) label = textOf(el.closest('label'));
    const lb = el.getAttribute('aria-labelledby');
    if (!label && lb) label = lb.split(/\s+/).map(i => textOf(document.getElementById(i))).join(' ');
    if (!label && type !== 'radio' && type !== 'checkbox') {  // Lever's custom questions (28 Nov 2026: 'cards[…][field0]'
      // left empty on 8 websites): the question is its block's label, not a <label> ('En quelle année … diplôme ?')
      const q = el.closest('li.application-question');
      const t = q && q.querySelector('.application-label .text, .application-label');
      if (t) label = textOf(t).replace(/[✱*]/g, '').trim();
    }
    let near = '';
    if (!label) {  // the words around it, without its own (a list's options: Lever's question sits above its select)
      const own = el.tagName === 'SELECT' ? textOf(el) : '';
      let p = el.parentElement;
      for (let i = 0; i < 4 && p && !near; i++, p = p.parentElement) {
        let t = textOf(p); if (own) t = t.replace(own, '').replace(/\s+/g, ' ').trim();
        if (t && t.length < (el.tagName === 'TEXTAREA' ? 200 : 120)) near = t;  // (a box's question may say how to answer)
      }
    }
    let group = '';
    if (type === 'radio' || type === 'checkbox') {
      const fs = el.closest('fieldset, [role=radiogroup], [role=group]');
      // the biggest block around it holding no other field: its question and its answers (WeRecruit, 27 Nov 2026: one
      // fieldset around the whole form, 'Title * Mrs. Mr. Mx Last name * E-mail *…' read as the email)
      let blk = null;
      for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
        const other = [...p.querySelectorAll('input, select, textarea')].some(x => x.type !== 'hidden' &&
          !((x.type === 'radio' || x.type === 'checkbox') && el.name && x.name === el.name));
        if (other) break;
        blk = p;
      }
      const answers0 = el.name ? [...document.getElementsByName(el.name)].map(x => textOf(x.closest('label')) ||
        textOf(x.id ? labelFor(x) : null)).join(' ') : '';
      if (fs && blk && fs.contains(blk) && blk !== fs && textOf(blk).length > answers0.length + 3 && textOf(blk).length < 300) {
        group = textOf(blk);
      } else if (fs) {  // its legend, or the question it names (Workable: a radiogroup 'aria-labelledby' its question; its own
                 // text is only 'YES NO')
        const lb = fs.getAttribute('aria-labelledby'), root = fs.getRootNode(), doc = root.getElementById ? root : document;
        let named = lb ? lb.split(/\s+/).map(i => textOf(doc.getElementById(i))).join(' ').trim() : '';
        // a label naming the group by its id (Eightfold, 18 Dec 2026: its 'aria-labelledby' names an element that does not
        // exist; read 'Oui, je consens Non', STMicroelectronics' background-check consent was never recognised)
        if (!named && fs.id) named = textOf(doc.querySelector(`label[for="${CSS.escape(fs.id)}"]`));
        group = textOf(fs.querySelector('legend')) || (named ? named + ' ' + textOf(fs).slice(0, 120) : '') ||
                fs.getAttribute('aria-label') || textOf(fs).slice(0, 240);
      }
      else {  // the first block around it that says more than its answers ('Yes' 'No'): the question
        const answers = el.name ? [...document.getElementsByName(el.name)].map(x => textOf(x.closest('label')) || '').join(' ') : '';
        for (let p = el.parentElement, i = 0; p && i < 6 && !group; p = p.parentElement, i++) {
          const t = textOf(p);
          if (t.length > answers.length + 8 && t.length < 300) group = t;
        }
        if (!group) group = textOf((el.closest('div') || {}).parentElement).slice(0, 240);
      }
    }
    const id = 'jf' + (n++);
    el.setAttribute('data-jf', id);
    fields.push({id, tag: el.tagName.toLowerCase(), type, name: el.name || '', elid: el.id || '', placeholder: el.placeholder || '',
                 aria: el.getAttribute('aria-label') || '', autocomplete: el.getAttribute('autocomplete') || '', label, near, group,
                 role: el.getAttribute('role') || '',
                 value: type === 'password' ? (el.value ? '•' : '') : (el.value || ''), checked: !!el.checked, required: !!el.required || el.getAttribute('aria-required') === 'true',
                 chosen: el.tagName === 'SELECT' && el.selectedIndex >= 0 ? (el.options[el.selectedIndex].text || '').trim() : '',
                 chosenIndex: el.tagName === 'SELECT' ? el.selectedIndex : -1,
                 options: el.tagName === 'SELECT' ? [...el.options].map(o => o.text.trim()) : []});
  }
  // a checkbox drawn by a web component (ADP's 'sdf-checkbox'): its role says it; one that wraps a real box is that box
  for (const el of all('[role=checkbox]')) {
    if (el.tagName === 'INPUT' || el.querySelector('input[type=checkbox]') ||
        (el.shadowRoot && el.shadowRoot.querySelector('input[type=checkbox]')) || !shown(el)) continue;
    let label = (el.getAttribute('aria-label') || textOf(el) || '').slice(0, 300);
    const lb = el.getAttribute('aria-labelledby');
    if (!label && lb) label = lb.split(/\s+/).map(i => textOf(document.getElementById(i))).join(' ');
    const id = 'jf' + (n++);
    el.setAttribute('data-jf', id);
    fields.push({id, tag: el.tagName.toLowerCase(), type: 'checkbox', name: el.getAttribute('name') || '', elid: el.id || '',
                 placeholder: '', aria: '', autocomplete: '', label, near: '', group: '', role: 'checkbox', value: '',
                 checked: el.getAttribute('aria-checked') === 'true',
                 required: el.getAttribute('aria-required') === 'true' || el.hasAttribute('required'),
                 chosen: '', chosenIndex: -1, options: []});
  }
  // the fields a form would send: a button that submits a form holding them is never an 'apply' button to press
  const formFields = f => [...f.querySelectorAll('input, textarea, select')].filter(e => {
    const t = (e.getAttribute('type') || e.tagName).toLowerCase();
    return !['hidden','submit','button','image','reset','search'].includes(t) && (t === 'file' || shown(e)); }).length;
  for (const el of all('button, input[type=submit], input[type=button], a[href], [role=button], [role=link]')) {
    if (!shown(el)) continue;
    let text = (textOf(el) || el.value || el.getAttribute('aria-label') || el.title || '').replace(/\s+/g, ' ').trim();
    if (!text && el.tagName === 'A') {  // Lever: its 'Apply' link shows no text; its address says it
      try { if (/\/(apply|postuler|candidater?|candidature|application)\/?$/i.test(new URL(el.href, location.href).pathname)) text = 'Apply'; }
      catch (e) {}
    }
    if (!text || text.length > 80) continue;
    const id = 'jb' + (m++);
    el.setAttribute('data-jb', id);
    const form = el.form || null, submits = !!form && (el.type === 'submit' || el.type === 'image');
    let href = '', up = false, frag = false;
    if (el.tagName === 'A') { try { const u = new URL(el.href, location.href);
      // a link to a place of this very page ('#open_form'): it shows or scrolls, it never loads nor sends anything
      frag = u.host === location.host && u.pathname === location.pathname && u.search === location.search && u.hash.length > 1;
      // a link to a parent of this page (Michelin's menu 'Apply' -> the job list above the offer): back, never forward
      const lp = u.pathname.replace(/\/+$/, ''), here = location.pathname.replace(/\/+$/, '');
      up = u.host === location.host && lp.length > 1 && here.startsWith(lp + '/');
      if (u.protocol === 'mailto:') href = 'mailto:' + decodeURIComponent(u.pathname);
      else if (!(u.host === location.host && u.pathname === location.pathname && u.search === location.search))
        href = (u.host !== location.host ? u.host : '') + u.pathname + u.search;  // '' for a link within this page
    } catch (e) {} }
    buttons.push({id, tag: el.tagName.toLowerCase(), text, type: (el.getAttribute('type') || '').toLowerCase(),
                  nav: !!el.closest('nav, header, [role=navigation], [role=menubar], [role=menu]'),
                  hint: ['data-action', 'data-automation-id', 'data-testid', 'data-ph-at-id', 'data-qa', 'id']
                        .map(k => el.getAttribute(k) || '').join(' ').slice(0, 160),
                  href: href.slice(0, 160), frag, submits, formFields: submits ? formFields(form) : 0,
                  // ASP.NET (Talentsoft): ONE form holds the whole page (header sign-in, search, the offer's 'Je postule')
                  wholePage: submits && !!form.querySelector('input[name="__VIEWSTATE"]'),
                  up,
                  formFile: submits ? !!form.querySelector('input[type=file]') : false});
  }
  // a captcha the user must solve: a widget on screen. Never reCAPTCHA's invisible badge ('size=invisible', the corner
  // logo: Parrot, 26 Nov 2026) nor a button that carries it ('<button class="g-recaptcha" data-sitekey>')
  const captcha = [...document.querySelectorAll('iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="turnstile"], ' +
                                                '.g-recaptcha, .h-captcha, .cf-turnstile, [data-sitekey]')].some(el => {
    if (/size=invisible/.test(el.getAttribute('src') || '') || el.getAttribute('data-size') === 'invisible') return false;
    if (el.closest('.grecaptcha-badge') || /^(BUTTON|INPUT|A|FORM)$/.test(el.tagName)) return false;
    const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
    return r.width > 30 && r.height > 30 && cs.visibility !== 'hidden' && cs.display !== 'none' && cs.opacity !== '0';
  });
  return {fields, buttons, files, captcha, title: document.title || '', uploads: all('input[type=file]').length,
          heading: textOf(document.querySelector('h1')).slice(0, 160),
          mails: (() => { const t = document.body ? document.body.innerText || '' : '', out = [];
                          for (const m of t.matchAll(/[\w.+-]+@[\w-]+(?:\.[\w-]+)+/g)) {
                            out.push({addr: m[0], before: t.slice(Math.max(0, m.index - 160), m.index).replace(/\s+/g, ' ')});
                            if (out.length >= 8) break; }
                          return out; })(),
          body: (document.body ? document.body.innerText || '' : '').replace(/\s+/g, ' ').slice(0, 700)};
}"""
_IDENTITY = {"email", "first_name", "last_name", "full_name", "phone"}
# the button that opens the offer's application, the surest first (apply_rank). Never one that SENDS a form, a sign-in
# with another website, a page about how to apply, another offer ('Apply now <its title>') or a spontaneous application.
_APPLY_MANUAL = re.compile(r"^\s*(?:apply manually|postuler manuellement|candidater manuellement|saisie manuelle|"
                           r"start (?:your |an? )?(?:new )?application|commencer (?:ma|votre|une) candidature|"
                           r"d[ée]marrer (?:ma|votre|une) candidature|enter (?:my |your )?(?:details |information )?manually|"
                           r"fill (?:in |out )?(?:the form )?manually|saisir manuellement|remplir manuellement|"
                           r"continue without (?:a )?(?:resume|cv)|continuer sans (?:cv|mon cv))\s*[→›»>]?\s*$", re.I)
_APPLY = re.compile(r"^\s*(?:je (?:postule|candidate)|postule[rz]|candidate[rz]|apply|d[ée]poser (?:ma|une|votre) candidature|"
                    r"faire acte de candidature|jetzt bewerben|bewerben|online bewerben|postular|aplicar|inscribirse|"
                    r"candidatar(?:se)?|candidati|candidatura)(?:\s+\S+){0,4}\s*[→›»>]?\s*$", re.I)
# the phrase anywhere in a short button ('S'inscrire et postuler à cette offre', Chronopost)
# ('PROPOSER SA CANDIDATURE OU DEMANDER DES RENSEIGNEMENTS': LURPA's lab page, 26 Nov 2026 - found by an AI reading on 22 Nov,
# not on 26 Nov: the app's own rules now know it)
_APPLY_PHRASE = re.compile(r"postuler (?:[àa] )?(?:cette|l'|l’)\s?offre|candidater (?:[àa] )?cette offre|"
                           r"proposer (?:sa|ma|votre|une) candidature|"
                           r"apply (?:to|for) this (?:job|offer|position|role|vacancy)", re.I)
_APPLY_HINT = re.compile(r"showformoverlay|apply[-_]?(?:button|btn|now|link|cta)|\bapply\b|adventurebutton|"
                         r"postuler|candidater|job-?apply", re.I)
_APPLY_WORD = re.compile(r"\b(?:postule[rz]|je postule|candidate[rz]|apply|bewerben)\b", re.I)  # 'send Postuler': an icon first
_APPLY_HREF = re.compile(r"/(?:apply|postuler|candidater|candidature|application)(?:[/?#]|\.html?|$)|applications/new|"
                         r"[?&](?:apply|postuler)=", re.I)  # a whole step of the address ('/application-engineering': no)
_INTERESTED = re.compile(r"^\s*(?:i'?m interested|je suis int[ée]ress[ée]e?|ça m'int[ée]resse)\s*[→›»>]?\s*$", re.I)
# a BUTTON saying 'join us' on an offer page (Teamtailor's own wording: 'Rejoins-nous !'); a link saying it is a menu
_JOIN = re.compile(r"^\s*(?:rejoins.nous|rejoignez.nous|join us|join (?:the|our) team)\s*[!→›»>]?\s*$", re.I)
_NOT_APPLY = re.compile(r"linkedin|indeed|google|facebook|apple|xing|viadeo|\bseek\b|github|comment postuler|how to apply|"
                        r"search (?:&|and) apply|recherch|spontan|unsolicited|\bhelp\b|\baide\b|submit|soumettre|envoyer|"
                        r"\bsend (?:my |your |the |an? )?(?:application|candidature|cv|resume)|valider|confirm|termin|"
                        r"finish|alert|partag|share|sauvegard|\bsave\b|enregistr|d[ée]connex|d[ée]connecter|log ?out|"
                        r"sign ?out|cookie|\bretour\b|\bback to\b|return to|en (?:un|1) clic|one[- ]click|1[- ]click|quick apply|candidature express|"
                        # a members' area is no application (GdR IASIS, 27 Nov 2026: 'Accès à l'intranet GdR IASIS' pressed)
                        r"intranet|extranet|espace (?:membres?|adh[ée]rents?|priv[ée]|agents?)|members?(?:'s)? (?:area|only|portal)|"
                        r"webmail|\bwp-admin\b|"
                        # the website's home or list, away from the offer (Fabriq on Homerun, 18 Dec 2026: the closed offer's
                        # 'Go to career site' pressed, then another offer filled)
                        # (only the whole button: 'Postuler sur le site carrière' / 'Apply on our career site' do apply)
                        r"^\W*(?:go to |visit |voir |visiter |aller sur |acc[ée]der au )?(?:the |our |le |notre )?"
                        r"(?:career (?:site|page)s?|site carri[eè]res?|careers?)\W*$|"
                        r"^\W*(?:voir |see |view |browse |d[ée]couvrir )?(?:toutes |all |other |autres |more )(?:les |nos |our |"
                        r"the )?(?:offres|jobs|postes|openings|positions|opportunit\w*|job (?:listings|offers))\b|job listings",
                        re.I)
# a link to ANOTHER offer of the website ('Head of Professional Services Temps plein'): a job's title, no word of applying
_JOB_TITLE_LINK = re.compile(r"\b(?:temps (?:plein|partiel)|full[- ]time|part[- ]time|cdi|cdd|stage|internship|alternance|"
                             r"apprentissage|freelance|[hf]\s*/\s*[hfx]|m\s*/\s*[fw])\b", re.I)


def _other_offer(b: dict) -> bool:
    t = b.get("text") or ""
    return b.get("tag") == "a" and not re.search(r"postul|candidat|apply|bewerb|int[ée]ress", t, re.I) and \
        bool(_JOB_TITLE_LINK.search(t))


def _sends_form(b: dict) -> bool:
    """A button that would send a form (a submit of a form holding fields or a file, or saying it sends the application):
    never pressed to open an application, whoever chose it (the rules, an AI reading, a remembered button)."""
    t = b.get("text") or ""
    return bool(_FINAL_SEND.search(t) or (b.get("submits") and (b.get("formFile") or (b.get("formFields", 0) >= 2 and not (
        b.get("wholePage") and (_APPLY.match(t) or (len(t.split()) <= 9 and _APPLY_PHRASE.search(t))))))))


# 'Send an application' as a LINK to a place of this page (U-Space in English, 18 Dec 2026: <a href="#open_form">, its form
# hidden until then): it opens the form; the same words on a button, or on a link to another address, may send - never
_OPEN_FORM_LINK = re.compile(r"^\s*(?:send (?:an |your |my )?(?:application|cv|resume)|envoyer (?:une |ma |votre )?"
                             r"(?:candidature|cv))\s*[→›»>]?\s*$", re.I)


def _opens_form_link(b: dict) -> bool:
    return b.get("tag") == "a" and bool(b.get("frag")) and not b.get("href") and not b.get("submits") and \
        bool(_OPEN_FORM_LINK.match(b.get("text") or ""))


def apply_rank(b: dict) -> int | None:
    """How surely a button opens the offer's application: 0 (Workday's 'Apply Manually') to 4 ('I'm interested'). None
    when it is not one, or when it would SEND a form: a submit button whose form has fields or a file field."""
    t = b.get("text") or ""
    href = b.get("href") or ""
    sends = b.get("submits") and (b.get("formFile") or (b.get("formFields", 0) >= 2 and not (
        b.get("wholePage") and (_APPLY.match(t) or (len(t.split()) <= 9 and _APPLY_PHRASE.search(t))))))
    if _opens_form_link(b):
        return 1
    if _NOT_APPLY.search(t) or sends or href.startswith("mailto:") or _DOC.search(href) or b.get("up"):
        return None  # an email address to write to (see by_email) or a document to read: no page to open
    if _APPLY_MANUAL.match(t):
        return 0
    if _APPLY.match(t) or (len(t.split()) <= 9 and _APPLY_PHRASE.search(t)):
        return 1
    if len(t.split()) <= 3 and _APPLY_WORD.search(t):
        return 2
    if _APPLY_HINT.search(b.get("hint") or "") and not b.get("nav"):
        return 2  # the platform marks it in its code, whatever it says (Teamtailor 'Join your next adventure')
    if _APPLY_HREF.search(href) and len(t.split()) <= 4:
        return 3
    if (_INTERESTED.match(t) or (_JOIN.match(t) and b.get("tag") != "a")) and not b.get("nav"):
        return 4  # (in the website's menu, 'Join us' opens the menu: never)
    return None


_BY_EMAIL = re.compile(r"postul|apply|candidat|cv|resume|bewerb|recrut|recruit|jobs?@|emploi|career|carriere|rh@|hr@", re.I)


_MAIL_WORDS = re.compile(r"candidat|\bcv\b|postul|apply|application|contact|envoy|send|lettre|motivation|\brh\b|recrut|"
                         r"recruit|r[ée]f[ée]rences?|questions?", re.I)
_NOT_A_MAILBOX = re.compile(r"^(?:no-?reply|ne-?pas-?repondre|support|dpo|privacy|rgpd|gdpr|webmaster|abuse|postmaster|"
                            r"cookies?|legal|donnees)[.@-]|^[^@]*(?:donnees-?personnelles|dpo|rgpd|gdpr|privacy|"
                            r"dataprotection|data-?protection|protection-?donnees|cnil)[^@]*@|@(?:o2switch|example)\.", re.I)


_MAIL_IN_TEXT = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def _document_bytes(url: str) -> bytes:
    import requests
    r = requests.get(url, timeout=30, stream=True, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) JobFinder"})
    r.raise_for_status()
    return r.raw.read(10 * 1024 * 1024 + 1, decode_content=True)


def document_contact(url: str, get=None) -> str:
    """An offer published as a document (a research lab's PDF): the address it asks to apply to, read in it ('Contact :
    …@lab.fr', 'Envoyer CV et lettre à …'), by the rules of an offer's page (never a support or data-protection
    address), or ''. 27 Nov 2026: four lab offers were PDFs, the window only said 'a document'."""
    from .pagereader import pdf_text
    try:
        text = pdf_text((get or _document_bytes)(url) or b"")
    except Exception:
        return ""
    mails = [{"addr": m.group(0), "before": text[max(0, m.start() - 200):m.start()]} for m in _MAIL_IN_TEXT.finditer(text)]
    return by_email([(None, {"buttons": [], "mails": mails})])


def email_draft(mail: str, title: str, letter: str) -> dict:
    """The email of an offer applied to by email, ready in the user's mail program: its address, a subject naming the
    offer (in the letter's language) and the letter as its text. -> {url (mailto:), subject, body}. The CV and the letter
    are attached by the user (an email link cannot carry files)."""
    from urllib.parse import quote
    french = bool(re.search(r"\b(?:madame|monsieur|candidature|je |vous )", _fold(letter or "")[:400])) or not (letter or "").strip()
    title = re.sub(r"\s+", " ", title or "").strip()[:120]
    subject = (f"Candidature : {title}" if french else f"Application: {title}") if title else \
        ("Candidature spontanée" if french else "Application")
    body = (letter or "").strip()
    return {"url": f"mailto:{quote(mail, safe='@.+-_')}?subject={quote(subject)}&body={quote(body)}", "subject": subject,
            "body": body}


def by_email(scans, mine=()) -> str:
    """The address an offer asks to apply to by email ('Postuler par mail', a recruiting mailbox, or an address the
    offer's text gives beside 'contact', 'CV', 'candidature'...), or ''. Never a support or data-protection address, never
    one of the user's own (`mine`: signed in, the website shows the account's email on the page)."""
    own = {x.strip().lower() for x in mine if x}
    for _, sc in scans:
        for b in sc["buttons"]:
            h = b.get("href") or ""
            addr = h[7:].split("?")[0].strip()
            if h.startswith("mailto:") and "@" in h and _BY_EMAIL.search(f"{b.get('text', '')} {h}") \
                    and not _NOT_A_MAILBOX.search(addr) and addr.lower() not in own:
                return addr
    for _, sc in scans:
        for m in sc.get("mails") or []:
            addr = m["addr"].rstrip(".")
            if _MAIL_WORDS.search(m.get("before", "")[-120:]) and not _NOT_A_MAILBOX.search(addr) and addr.lower() not in own:
                return addr
    return ""


def _button_id(b: dict) -> tuple:
    """A button as the next scan of the same page sees it (its data-jb number may change)."""
    return b.get("tag", ""), b.get("text", ""), b.get("href", "")


def apply_candidates(scans, tried=()) -> list[tuple]:
    """[(frame, button)] that may open the application, surest first, in any frame (iCIMS shows the offer in one),
    without those already pressed on this page (a 'Postuler' that opens a menu is not pressed again)."""
    shown = sum(1 for _, sc in scans for f in sc["fields"] if f["type"] not in ("checkbox", "radio"))
    form_here = shown >= 2 and any(sc.get("uploads") for _, sc in scans)  # fields AND a file field: an application form
    # the user's details asked on the page (not a header sign-in or a search): its submit buttons may send them
    details = any(field_kind(f) in ("first_name", "last_name", "full_name", "phone", "address") for _, sc in scans
                  for f in sc["fields"])
    out = []
    for fr, sc in scans:
        for b in sc["buttons"]:
            r = apply_rank(b)
            if r is None or _button_id(b) in tried:
                continue
            if form_here and r > 0 and b["tag"] != "a":
                continue  # its 'Postuler' button may be the one that sends it: only a link may still be followed
            if shown and _opens_form_link(b):
                continue  # a form already shown: 'Send an application' is never pressed then
            if b.get("wholePage") and b.get("submits") and (details or form_here):
                continue  # a page-wide form asking the user's details: its 'Postuler' may send them
            out.append((r, fr, b))
    out.sort(key=lambda x: (x[0], bool(x[2].get("nav"))))  # the page's own order within a rank, its menu last
    return [(fr, b) for _, fr, b in out]


# a cookie banner over the page: its 'refuse' choice (never 'accept'), so the page's own buttons can be pressed
_REJECT = re.compile(
    r"^\s*(?:tout refuser|refuser tout|tout rejeter|rejeter tout|refuser(?: et fermer)?|je refuse|rejeter|"
    r"refuser (?:tous )?les cookies(?: (?:facultatifs|optionnels|non essentiels|non n[ée]cessaires|d'analyse))?|"
    r"continuer sans accepter|continue without accepting|non merci|"
    r"reject(?: all)?(?: (?:optional |non-essential |non-necessary |unnecessary |additional )?cookies)?|"
    r"decline(?: all)?(?: (?:optional |non-essential |non-necessary |unnecessary |additional )?cookies)?|deny(?: all)?|"
    r"disagree(?: and close)?|refuser les cookies non (?:essentiels|n[ée]cessaires)|"
    r"(?:use |allow |accept )?(?:only )?(?:strictly )?(?:necessary|essential|required) (?:cookies )?only|"
    r"only (?:necessary|essential|required)(?: cookies)?|"
    r"(?:utiliser |accepter )?(?:uniquement |seulement )?les cookies (?:strictement )?n[ée]cessaires(?: uniquement)?|"
    r"n[ée]cessaires uniquement)\s*[→›»>]?\s*$", re.I)
_BANNER = re.compile(r"cookie|consent|didomi|onetrust|axeptio|tarteaucitron|\bcmp|gdpr|rgpd|privacy|usercentrics|truste|"
                     r"cookiebot|sp_message", re.I)


_BANNER_BOX = ", ".join(f"[{a}*={w} i]" for w in ("cookie", "consent", "rgpd", "gdpr", "didomi", "onetrust", "axeptio",
                                                   "tarteaucitron", "cmp", "privacy") for a in ("id", "class", "aria-label"))


def refuse_cookies(page) -> bool:
    """Press a cookie banner's 'refuse' choice (its open shadow trees and frames included): a button or a link, or any
    element saying it inside the banner (a plain 'REFUSER' text the banner's script listens to). -> True when one was."""
    for fr in page.frames[:8]:
        finds = [lambda: fr.get_by_role("button", name=_REJECT), lambda: fr.get_by_role("link", name=_REJECT),
                 lambda: fr.locator(_BANNER_BOX).get_by_text(_REJECT)]
        for find in finds:
            try:
                loc = find()
                for i in range(min(loc.count(), 3)):
                    if loc.nth(i).is_visible():
                        loc.nth(i).click(timeout=3000)
                        page.wait_for_timeout(500)
                        return True
            except Exception:
                continue
    return False


# pages with nothing to fill: the offer is gone, or the website turned the window away (never got around: the user decides)
_GONE = re.compile(r"\b404\b|page (?:not found|introuvable|non trouv[ée]e)|n'existe (?:pas|plus)|n.est plus (?:disponible|en ligne)|"
                   r"(?:offre|annonce|poste|job|position|vacancy)s? (?:is no longer|has expired|a expir[ée]|expir[ée]e?|"
                   r"not found|introuvable|d[ée]j[aà] pourvue?)|no longer (?:available|accepting applications|exists)|"
                   r"has been (?:filled|closed|removed)|a [ée]t[ée] (?:pourvue?|supprim[ée]e?|cl[ôo]tur[ée]e?)", re.I)
# said in the page's text, not its title (SuccessFactors, Greiner on 26 Nov 2026: 'You can't view this job because it's not
# available at this time'): only on a page that holds little, and only these plain sentences
_GONE_BODY = re.compile(r"(?:can.?t|cannot|unable to) view this (?:job|offer|position|posting)|(?:this|the) (?:job|offer|position|"
                        r"posting|vacancy)(?: (?:post|posting|ad|offer|listing))? is (?:not|no longer) (?:available|online|"
                        r"active|open)|cette (?:offre|annonce) n.est (?:pas|plus) (?:disponible|en ligne)|"
                        r"(?:this|the) (?:job|offer|position|posting) (?:has|have) (?:expired|been closed)", re.I)
_HOME_PATH = re.compile(r"^/(?:(?:fr|en|de|fr-fr|en-us|en-gb)/?)?(?:accueil|home|index|default|welcome)?"
                        r"(?:\.(?:aspx|html?|php|jsp))?/?$", re.I)
_BLOCKED = re.compile(r"acc[eè]s (?:temporairement )?(?:restreint|refus[ée]|bloqu[ée]|interdit)|access (?:temporarily )?"
                      r"(?:restricted|denied|blocked|forbidden)|unusual traffic|trafic inhabituel|request (?:was |has been )?"
                      r"blocked|you have been blocked|vous avez [ée]t[ée] bloqu|attention required|\b403\b\W{0,3}forbidden|"
                      r"^\s*forbidden\b|error 403|erreur 403|acc[eè]s refus[ée]|\bhttp 429\b|too many requests|"
                      r"\bralentissez\b|rate.?limit|requ[eê]te a [ée]t[ée] bloqu[ée]e", re.I)
# a robot check served in a frame of its own (DataDome, Cloudflare, Radware, hCaptcha, reCAPTCHA's challenge)
_CHECK_FRAME = re.compile(r"captcha-delivery\.com|challenges\.cloudflare\.com|perfdrive\.com|hcaptcha\.com/captcha|"
                          r"recaptcha/api2/bframe|recaptcha/enterprise/bframe", re.I)
# a website checking that a person is there (a check the user passes in the window; the app never does)
_CHECKING = re.compile(r"cloudflare|just a moment|checking (?:your browser|if the site connection)|verify(?:ing)? (?:that )?"
                       r"you(?:'re| are) (?:a )?human|v[ée]rifi\w* que vous [eê]tes|are you a (?:robot|human)|"
                       r"[eê]tes.vous (?:un )?(?:robot|humain)|testing whether you are a human|what code is in the image|"
                       r"tiger ?protect|v[ée]rification de s[ée]curit[ée]|security check|ddos protection", re.I)


def _type(el, value: str, tag: str = "input"):
    """A text set in a field; typed key by key when the page drops text set at once (a masked field: Workable's date
    'MM/DD/YYYY'; a web component's input: ADP's sign-in)."""
    el.fill(value, timeout=3000)
    if tag == "input" and value and not el.input_value(timeout=2000):
        el.click(timeout=3000)
        el.press_sequentially(value, delay=25, timeout=10000)
        el.press("Escape")


_PICKER = r"""e => {  // the country picker beside a phone field: a list, a button or a combobox saying 'US', '+1', a flag
  for (const old of document.querySelectorAll('[data-jpc]')) old.removeAttribute('data-jpc');
  let node = e;
  for (let up = 0; up < 6 && node; up++) {
    node = node.parentElement || (node.getRootNode && node.getRootNode().host) || null;
    if (!node) break;
    const roots = [node]; if (node.shadowRoot) roots.push(node.shadowRoot);
    for (let k = 0; k < roots.length && k < 200; k++)  // every component nested under it (ADP: the picker two levels down)
      for (const d of roots[k].querySelectorAll('*')) if (d.shadowRoot) roots.push(d.shadowRoot);
    for (const r of roots) for (const c of r.querySelectorAll('select, [role=combobox], [role=button], button, [class*=flag], [class*=country]')) {
      if (c === e || c.contains(e)) continue;
      const t = (c.innerText || c.value || c.getAttribute('aria-label') || c.title || '').trim();
      const cls = String(c.className || '');
      if (c.tagName === 'SELECT' ? [...c.options].some(o => /\+\s?33|france/i.test(o.text)) :
          (/^(\+\s?\d{1,3}|[A-Z]{2})\b/.test(t) || /flag|country|dial|iti__/i.test(cls))) {
        c.setAttribute('data-jpc', '1');
        return {kind: c.tagName === 'SELECT' ? 'select' : 'click', text: t.slice(0, 20)};
      }
    }
  }
  return null; }"""


def _phone_country(frame, el, number: str, country: str) -> bool:
    """The phone's country set to the user's (France, +33) where a picker sits beside the field (ADP: 'US'; intl-tel-input:
    a flag). Its list chosen when it can be; else the number typed in its international form (+33 ...), which such pickers
    read. -> True when the country is said one way or the other."""
    if not re.search(r"france|\bfr\b", country or "", re.I):
        return False
    try:
        found = el.evaluate(_PICKER)
    except Exception:
        found = None
    if not found:
        return False
    if re.search(r"\+\s?33\b|^FR\b", found.get("text") or ""):
        return True  # already France
    pick = frame.locator("[data-jpc]").first
    try:
        if found["kind"] == "select":
            opts = pick.evaluate("s => [...s.options].map(o => o.text)")
            i = next((k for k, o in enumerate(opts) if re.search(r"\+\s?33\b|^france\b", o.strip(), re.I)), None)
            if i is not None:
                pick.select_option(index=i, timeout=3000)
                return True
        else:
            pick.click(timeout=3000)
            frame.wait_for_timeout(600)
            search = frame.locator("input[type=search]:visible, [role=searchbox]:visible, [role=dialog] input:visible, "
                                   "[class*=pane] input:visible, [class*=dropdown] input:visible").first
            if search.count():
                try:
                    search.fill("France", timeout=2000)
                    frame.wait_for_timeout(500)
                except Exception:
                    pass
            opt = frame.locator("[role=option]:visible, li:visible, [role=menuitem]:visible").filter(
                has_text=re.compile(r"^\s*(?:🇫🇷\s*)?France\b|\+\s?33\b", re.I)).first
            if opt.count():
                opt.click(timeout=3000)
                return True
            frame.page.keyboard.press("Escape")
    except Exception:
        pass
    # the picker could not be set: the number in its international form, which it reads
    digits = re.sub(r"\D", "", number or "")
    if digits.startswith("0") and len(digits) == 10:
        try:
            el.fill("", timeout=2000)
            _type(el, "+33 " + " ".join([digits[1]] + [digits[k:k + 2] for k in range(2, 10, 2)]))
            return True
        except Exception:
            pass
    return False


# --------------------------------------------------------------------------- the user's own answers, remembered
# 27 Nov 2026: the questions no rule knows ('What is your French level?', 'Combien d'années d'expérience ?', 'Quel est votre
# préavis ?') were left to the user on every website, again and again. The answers the user gives in the window are kept
# on this computer (data/answers.json, never sent anywhere) when they click 'Continue', and filled the next time a website
# asks the same question. Never a password, a consent, a code, a file, a long text, nor a question about someone else.
ANSWERS_FILE = DATA_DIR / "answers.json"
_NEVER_REMEMBER = re.compile(r"consent|accept|agree|privacy|confidentialit|rgpd|gdpr|terms|conditions|cgu|newsletter|marketing|"
                             r"certif|declar|captcha|password|mot de passe|\bcode\b|verification|signature", re.I)
_ANSWERS_CACHE: dict = {}


def _question_of(f: dict, fields: list) -> str:
    """The question a field asks, as a person reads it: a choice's question without its answers."""
    if f["type"] in ("radio", "checkbox"):
        q = f.get("group") or ""
        for g in fields:  # its answers' own words out ('Q 1/3 : … ? Immédiatement de 1 à 3 mois' -> the question)
            if g["type"] == f["type"] and g.get("name") == f.get("name") and g.get("label"):
                q = q.replace(g["label"], " ")
        q = q if q.strip() else (f.get("label") or "")
    else:
        q = f.get("label") or f.get("aria") or f.get("near") or f.get("placeholder") or ""
    return re.sub(r"\s+", " ", q).strip(" *✱:")[:160]


def _qkey(question: str) -> str:
    """A question written the same way whatever its form: no accents, marks, 'required', numbering ('Q 1/3 :')."""
    t = _fold(question)
    t = re.sub(r"\((?:obligatoire|required|optional|facultatif)\)|\brequired\b|\bq ?\d+ ?/ ?\d+\b|^\d+[.)]\s", " ", t)
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]", " ", t)).strip()[:160]


def load_answers(path=None) -> dict:
    p = Path(path or ANSWERS_FILE)
    try:
        stamp = p.stat().st_mtime
    except OSError:
        return {}
    if _ANSWERS_CACHE.get("stamp") != (str(p), stamp):
        try:
            _ANSWERS_CACHE.update(stamp=(str(p), stamp), data=json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return {}
    return _ANSWERS_CACHE.get("data") or {}


def _rememberable(f: dict, question: str) -> bool:
    key = _qkey(question)
    return (len(key) >= 6 and f["type"] not in ("password", "file", "hidden") and field_kind(f) is None
            and not _NEVER_REMEMBER.search(key) and not _OTHER.search(key) and not code_fields([f]))


def remember_answers(page, site: str = "", path=None) -> int:
    """The answers the user gave on this page to the questions the app does not know, kept for the next websites.
    -> how many were kept."""
    p = Path(path or ANSWERS_FILE)
    store = dict(load_answers(p))
    kept, now = 0, time.strftime("%Y-%m-%d")
    for _, sc in scan_page(page):
        fields, done = sc["fields"], set()
        for f in fields:
            q = _question_of(f, fields)
            if not _rememberable(f, q):
                continue
            key = _qkey(q)
            if f["type"] in ("radio", "checkbox"):
                if (f["type"], f.get("name"), key) in done:
                    continue
                done.add((f["type"], f.get("name"), key))
                chosen = [g["label"] for g in fields if g["type"] == f["type"] and g.get("name") == f.get("name")
                          and g["checked"] and g.get("label")]
                if not chosen or len(" ".join(chosen)) > 150:
                    continue
                answer, kind = chosen if f["type"] == "checkbox" else chosen[0], "choice"
            elif f["tag"] == "select":
                if f["chosenIndex"] <= 0 or _PLACEHOLDER.search(_fold(f["chosen"])):
                    continue
                answer, kind = f["chosen"], "choice"
            else:
                answer, kind = (f["value"] or "").strip(), "text"
                if not answer or len(answer) > 150:  # a long text (a motivation) is written for one company
                    continue
            if store.get(key, {}).get("answer") != answer:
                kept += 1
            store[key] = {"question": q, "kind": kind, "answer": answer, "site": site, "when": now}
    if kept:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(list(store.items())[-500:]), ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)
    return kept


def save_answers(store: dict, path=None) -> None:
    """The remembered answers, as the user corrected or removed them in Settings."""
    p = Path(path or ANSWERS_FILE)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(store, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def _remembered(question: str, store: dict) -> dict | None:
    """The user's earlier answer to this question: the same words, or nearly (another website's wording, 9 in 10 alike)."""
    import difflib
    key = _qkey(question)
    if len(key) < 6 or not store:
        return None
    if key in store:
        return store[key]
    best = difflib.get_close_matches(key, list(store), n=1, cutoff=0.9)
    return store[best[0]] if best else None


def _fill_remembered(frame, f: dict, fields: list, store: dict) -> bool:
    """Fills one field the rules do not know with the user's remembered answer. -> filled."""
    q = _question_of(f, fields)
    if not _rememberable(f, q):
        return False
    hit = _remembered(q, store)
    if not hit:
        return False
    el = frame.locator(f'[data-jf="{f["id"]}"]')
    want = hit["answer"] if isinstance(hit["answer"], list) else [hit["answer"]]
    folded = [_fold(a) for a in want]
    if f["type"] in ("radio", "checkbox"):
        if f["checked"] or _fold(f.get("label") or "") not in folded:
            return False
        _tick(el)
        return True
    if f["tag"] == "select":
        if f["chosenIndex"] > 0 and not _PLACEHOLDER.search(_fold(f["chosen"])):
            return False
        i = next((k for k, o in enumerate(f.get("options") or []) if k and _fold(o) in folded), None)
        if i is None:
            return False
        el.select_option(index=i, timeout=3000)
        return True
    if (f["value"] or "").strip() or hit.get("kind") != "text":
        return False
    _type(el, want[0], f["tag"])
    return True


_REQUIRED_CHOSEN = """el => { const box = el.closest('[class*="container"], [class*="select"]');
  const v = box && box.querySelector('[class*="single-value"], [class*="singleValue"], [class*="multi-value"]');
  return !!(v && (v.textContent || '').trim()); }"""


def still_to_answer(page) -> list[str]:
    """The required questions of the page left empty once the app is done: what the user still has to answer."""
    out = []
    for fr, sc in scan_page(page):
        fields, seen = sc["fields"], set()
        for f in fields:
            if not f.get("required") or f["type"] in ("hidden", "file", "password", "submit", "button"):
                continue
            q = _question_of(f, fields) or f.get("name") or ""
            if re.search(r"without domain|sans domaine", q, re.I):
                continue  # a field hidden from people (Teamtailor's anti-spam trap): never answered
            if f["type"] in ("radio", "checkbox"):
                if (f["type"], f.get("name")) in seen:
                    continue
                seen.add((f["type"], f.get("name")))
                if any(g["checked"] for g in fields if g["type"] == f["type"] and g.get("name") == f.get("name")):
                    continue
            elif f["tag"] == "select":
                if f["chosenIndex"] > 0 and not _PLACEHOLDER.search(_fold(f["chosen"])):
                    continue
            elif f.get("role") == "combobox":
                try:
                    if fr.locator(f'[data-jf="{f["id"]}"]').evaluate(_REQUIRED_CHOSEN):
                        continue
                except Exception:
                    pass
            elif (f["value"] or "").strip():
                continue
            q = q[:90]
            if q and q not in out:
                out.append(q)
    return out


_BOX_KINDS = ("how_heard", "years_experience", "eeo", "availability", "english", "french", "onsite", "full_time",
              "contract_type", "degree")
_RADIO_KINDS = ("work_authorization", "sponsorship", "civility", "relocation", "english", "availability", "salary", "employee",
                "worked_before",
                "how_heard", "degree", "phone_type", "city", "french", "eu_national", "years_experience", "full_time", "onsite",
                "applied_before", "public_official", "accommodation", "eeo", "nationality", "contract_type")
_YES_NO_TEXT = ("work_authorization", "sponsorship", "relocation", "eu_national", "full_time", "onsite", "applied_before",
                "public_official", "accommodation", "worked_before")


# countries a right to work or a visa may be asked for, besides France. An EU / EEA national may work in the first ones
_EU_EEA = (r"germany|allemagne|deutschland|spain|espagne|italy|italie|netherlands|pays.bas|holland|belgium|belgique|ireland|"
           r"irlande|portugal|poland|pologne|sweden|suede|denmark|danemark|finland|finlande|austria|autriche|luxembourg|"
           r"greece|grece|czech|tcheque|hungary|hongrie|romania|roumanie|bulgaria|bulgarie|croatia|croatie|slovakia|"
           r"slovaquie|slovenia|slovenie|estonia|estonie|latvia|lettonie|lithuania|lituanie|malta|malte|cyprus|chypre|"
           r"norway|norvege|iceland|islande|liechtenstein|the eu\b|european union|union europeenne|\beea\b|\bee[ae]\b")
_ELSEWHERE = (r"\b(?:the )?(?:uk|u\.k\.|united kingdom|royaume.uni|great britain|grande.bretagne|britain|england|angleterre|"
              r"scotland|ecosse|u\.s\.a?\.?|usa|united states|etats.unis|america|amerique|canada|australia|australie|"
              r"new zealand|singapore|singapour|india|inde|brazil|bresil|switzerland|suisse|japan|japon|china|chine|"
              r"israel|dubai|uae|emirates|mexico|mexique|morocco|maroc|tunisia|tunisie|algeria|algerie|lebanon|liban|"
              r"qatar|saudi|hong kong|south africa|afrique du sud|sao paulo|brasil)\b|\bin the us\b|\bthe us\b")


def _other_country(asked: str, values: dict) -> bool:
    """A right to work or a visa asked for another country than France: the user's answer (their own is about France).
    An EU / EEA country is the same for an EU national."""
    if re.search(_ELSEWHERE, asked):
        return True
    return bool(re.search(_EU_EEA, asked)) and values.get("eu_national") != "yes"


# a date picker saying nothing of its format (Ashby's 'Potential Start Date', 1 Dec 2026: 'Pick date...', keeps 2026-11-28 as
# 11/28/2026 and refuses 28/11/2026): the ISO date
_DATE_PICKER = r"pick (?:a )?date|select (?:a )?date|choose (?:a )?date|choisi(?:r|ssez) une date|s.lectionne(?:r|z) une date"
_ARTICLE = {"la", "le", "l", "les"}  # 'travaillé à la Société Générale': the name follows
_NOT_A_COMPANY = {"a", "an", "un", "une", "des", "another", "any", "such", "similar", "other", "same", "startup", "start"}
_US = {"us", "nous", "ici", "here"}
_OURS = {"our", "this", "the", "notre", "cette", "votre", "your"}
_FIRM = {"company", "organization", "organisation", "entreprise", "societe", "groupe", "group", "firm", "team", "business"}
_NAME_STOP = {"before", "previously", "in", "or", "and", "any", "its", "as", "en", "ou", "et", "auparavant", "par", "dans",
              "group", "groupe", "company", "entreprise", "inc", "sas", "sa", "ltd", "llc", "including", "y", "compris"}


def _worked_before(asked: str, values: dict) -> str:
    """'Have you ever worked at MongoDB before?': 'no' when the user's CV (values['_cv_text'], given by the app) never names
    that company - the one the question names, or the offer's employer for 'worked for us / this company'. The company in
    the CV, no CV known, or no company asked about ('worked at a startup?'): '' (the user's to answer)."""
    cv = " " + re.sub(r"[^a-z0-9]+", " ", _fold(values.get("_cv_text") or "")) + " "
    if not cv.strip():
        return ""
    m = re.search(r"\b(?:at|for|with|by|of|chez|pour|au sein d\w*)\s+([a-z0-9][\w&.' -]{0,60})", asked) or \
        re.search(r"\ba\s+([a-z0-9][\w&.' -]{0,60})", asked)  # (French 'à', only when nothing else names it)
    words = [w for w in re.split(r"[^a-z0-9&]+", m.group(1)) if w] if m else []
    while words and words[0] in _ARTICLE:
        words = words[1:]
    if not words or words[0] in _NOT_A_COMPANY:
        return ""
    if words[0] in _US or (words[0] in _OURS and len(words) > 1 and words[1] in _FIRM):
        names = [re.sub(r"[^a-z0-9]+", " ", _fold(values.get("_employer") or "")).strip()]
    elif words[0] in _OURS:
        return ""
    else:
        name = []
        for w in words:
            if w in _NAME_STOP:
                break
            name.append(w)
        names = [" ".join(name)]
    names = [n for n in names if len(n) >= 2]
    if not names:
        return ""
    return "" if any(f" {n} " in cv or f" {n.split()[0]} " in cv for n in names) else "no"


def _subject(asked: str, values: dict) -> str:
    """A message's subject: 'Candidature : <the offer>' ('Application: …' on an English form)."""
    title = (values.get("position") or "").strip()
    if not title:
        return ""
    return f"Application: {title}" if re.match(r"\W*subject", asked) else f"Candidature : {title}"


_PLACE = r"[A-ZÀ-Þ][\wÀ-ÿ'-]*"


def _office_elsewhere(raw: str, city: str) -> bool:
    """The office a question names is in another city than the user's ('commute into our NYC office', 'from our office at
    São Paulo'); 'our Paris or Bordeaux offices' names the user's."""
    places = re.findall(rf"(?:our|the|notre|nos|in|at|into|to|au|aux)\s+((?:{_PLACE}\s+(?:or|and|ou|et|/)\s+)?{_PLACE})\s+"
                        r"(?:office|offices|bureaux?|locaux|campus)\b", raw)
    places += re.findall(rf"\b(?:office|offices|bureaux?|locaux|campus|site)\s+(?:at|in|of|à|de|du|d'|located in|based in|en)\s+"
                         rf"(?:the |our )?({_PLACE}(?:\s+{_PLACE})?)", raw)
    places = [p for p in places if _fold(p) not in ("our", "the", "head", "main", "local", "hq")]
    home = _fold(city or "paris")
    if re.search(rf"\b{re.escape(home)}\b", _fold(raw)):
        return False  # the user's city among the offices ('based in our Paris or our Lisbon office': Dashlane)
    return bool(places) and not any(home in _fold(p) or re.search(r"ile.de.france|\bfrance\b", _fold(p)) for p in places)


# a website asking for answers written without AI (or naming its AI policy): its open questions stay the user's
_NO_AI_WANTED = re.compile(r"without (?:using |the use of |the help of )?(?:any )?(?:ai\b|artificial|generative)|ai.generated|"
                           r"(?:not|never|no) (?:use|using) (?:of )?(?:ai\b|generative|chatgpt|llms?)|"
                           r"sans (?:utiliser |l.aide de |recours a )?(?:l.)?(?:ia\b|intelligence artificielle)|"
                           r"\b(?:ai|ia) (?:policy|policies|guidelines)|politique (?:d.utilisation )?(?:de l.)?ia\b", re.I)
_OPEN_QUESTION = re.compile(r"\?|\b(?:why|what|how|describe|tell us|explain|share|pourquoi|quel(?:le)?s?|comment|decri|"
                            r"parle|presente|explique)\b")


def _draft_open_questions(page, scans, job, note) -> list[str]:
    """The required open questions no rule and no remembered answer filled ('What are you looking for in a role?', 'Why
    Anthropic?'): drafted by the AI from the user's CV and letter, typed, and named in the result for the user to read
    and correct (27 Nov 2026). At most 4 a form; none where the website asks for answers written without AI; a question
    the CV does not answer stays empty. -> the questions drafted."""
    said = " ".join(f"{sc.get('heading', '')} {sc.get('body', '')} " + " ".join(_text(f) for f in sc["fields"]) for _, sc in scans)
    if _NO_AI_WANTED.search(_fold(said)):
        note("this website asks for answers written without AI: its open questions are left to you")
        return []
    todo = []
    for fr, sc in scans:
        for f in sc["fields"]:
            if not f.get("required") or (f["value"] or "").strip() or f.get("role") == "combobox" or \
                    not (f["tag"] == "textarea" or (f["tag"] == "input" and f["type"] in ("text", "", "input"))):
                continue
            if field_kind(f) is not None:
                continue  # a detail the app knows (or one never answered by it)
            q = re.sub(r"\s+", " ", _question_of(f, sc["fields"]) or "").strip()
            if len(q) >= 12 and _OPEN_QUESTION.search(_fold(q)) and q not in [x[2] for x in todo]:
                todo.append((fr, f, q))
    todo = todo[:4]
    if not todo:
        return []
    try:
        answers = job["ai_draft"]([q for _, _, q in todo], {"title": job["values"].get("position", ""),
                                                             "letter": job.get("letter", "")})
    except Exception as e:  # no model now, no consent for the CV: the questions stay the user's
        note(f"AI drafts: {str(e)[:120]}")
        return []
    done = []
    for (fr, f, q), a in zip(todo, answers):
        if (a or "").strip():
            try:
                _type(_el(fr, f), a.strip(), f["tag"])
                done.append(q)
            except Exception:
                continue
    if done:
        note(f"{len(done)} open question(s) drafted by AI from the CV")
    return done


# a list of legal situations (Vestiaire Collective on Lever, 18 Dec 2026: 'Which of the following best describes your current
# situation?' - 'EU Citizen' / 'Permanent Resident/Work Permit Holder' / 'Require Sponsorship'): for an EU national (the
# settings' nationality) the citizen's option, a French citizen's first when the list has one. Only on a list that also offers
# a permit, a visa or a sponsorship (a list of legal situations, nothing else); never 'Non-EU citizen'.
_EU_CITIZEN_OPT = re.compile(r"\beu(?:ropean union)? (?:citizen|national)|\beuropean (?:union )?(?:citizen|national)|"
                             r"citoyen(?:ne)? (?:de l.union europeenne|europeen)|ressortissant(?:e)? (?:de l.|d.un (?:pays|etat) "
                             r"(?:membre )?de l.)?(?:ue|union europeenne)|nationalite (?:europeenne|de l.ue)|\beu nationality|"
                             r"european nationality")
_FR_CITIZEN_OPT = re.compile(r"\bfrench (?:citizen|national)|citoyen(?:ne)? francais|nationalite francaise")
_STATUS_OTHER_OPT = re.compile(r"permit|visa|sponsor|resident|titre de sejour|authori[sz]|autorisation|non.?eu\b|hors (?:ue|union)")
_NOT_CITIZEN_OPT = re.compile(r"\bnon.?(?:eu|european|ue)\b|\bnot (?:an? )?(?:eu|european)|hors (?:ue|union)|\bsans\b|\bwithout\b")


def _citizen_option(options: list[str], values: dict) -> int | None:
    """The option of a legal-situation list that says the user's citizenship, or None."""
    if values.get("eu_national") != "yes":
        return None
    opts = [_fold(o) for o in options]
    if not any(_STATUS_OTHER_OPT.search(o) for o in opts):
        return None
    french = re.match(r"franc|french", _fold(values.get("nationality") or ""))
    for rx in ((_FR_CITIZEN_OPT, _EU_CITIZEN_OPT) if french else (_EU_CITIZEN_OPT,)):
        hit = next((i for i, o in enumerate(opts) if rx.search(o) and not _NOT_CITIZEN_OPT.search(o)), None)
        if hit is not None:
            return hit
    return None


def _group_choice(f, fields, kind, value) -> bool:
    """A radio or a box of a group (same name) is the one to tick: the group's options read together (a level list read
    one radio at a time ticked each level up to the user's, the last one staying ticked)."""
    group = [g for g in fields if g["type"] == f["type"] and f.get("name") and g.get("name") == f.get("name")] or [f]
    i = pick_option([""] + [g.get("label") or "" for g in group], kind, value)
    return bool(i) and group[i - 1] is f


def fill_frame(frame, values: dict, letter: str, scan=None, plan_roles=None) -> list[str]:
    """Fill one frame's empty fields with the user's details. -> the kinds filled. plan_roles: {field_key: role} that
    Claude gave for fields the rules do not know."""
    done = []
    fields = (scan or frame.evaluate(_COLLECT))["fields"]
    store = load_answers() if values.get("_remember", True) else {}
    for f in fields:
        if f["type"] == "password":
            continue  # only the account steps fill a password
        role = (plan_roles or {}).get(claude_forms.field_key(f))
        kind = role if role is not None else field_kind(f)  # Claude read the whole page: its answer comes first
        if kind is None and (f["tag"] == "select" or f["type"] == "radio") and values.get("eu_national") == "yes":
            group = [g for g in fields if g["type"] == "radio" and f.get("name") and g.get("name") == f.get("name")] or [f]
            i = _citizen_option(f.get("options") or [] if f["tag"] == "select" else [g.get("label") or "" for g in group], values)
            if i is not None:  # a list of legal situations: the user's citizenship (_citizen_option)
                el = frame.locator(f'[data-jf="{f["id"]}"]')
                try:
                    if f["tag"] == "select":
                        if i != f["chosenIndex"] and (f["chosenIndex"] <= 0 or _PLACEHOLDER.search(_fold(f["chosen"]))):
                            el.select_option(index=i, timeout=3000)
                            try:
                                el.evaluate(_REDRAW_LIST)
                            except Exception:
                                pass
                            done.append("eu_national")
                    elif group[i] is f and not f["checked"]:
                        _tick(el)
                        done.append("eu_national")
                except Exception:
                    pass
                continue
        if kind is None and store:  # a question no rule knows, answered by the user on another website: their answer
            try:
                if _fill_remembered(frame, f, fields, store):
                    done.append("remembered")
            except Exception:
                pass
            continue
        if kind not in values and kind != "cover_letter":
            continue
        if not kind:
            continue
        value = letter if kind == "cover_letter" else values.get(kind, "")
        asked = _fold(f"{_text(f)} {f.get('group') or ''}")  # a radio's question is its group's text
        if kind == "relocation" and not any(v and _fold(v) in asked for v in (values.get("city"), values.get("country"))):
            value = ""  # 'based in Paris or ready to relocate?': yes; any other move is the user's to answer
        if kind == "onsite" and _office_elsewhere(f"{_text(f)} {f.get('group') or ''}", values.get("city") or ""):
            value = ""  # an office named in another city ('our NYC office', '…at São Paulo'): the user's to answer
        if kind == "language" and (f["tag"] != "select" or re.search(
                r"(?:^|\D)[2-9](?:\D|$)|second|correspondan|communication|preferred|maternelle|native", asked)):
            value = ""  # only a list, the first language: never a second one, nor the language to write to the user in
        if kind == "salary" and re.search(r"actuel|current|dernier|last|previous|present|brut actuel", asked):
            value = ""  # the salary they have now: never the expectation
        if kind in ("work_authorization", "sponsorship") and value and _other_country(asked, values):
            value = ""  # 'the right to work in the UK?' (Aircall, 28 Nov 2026): the user's answer is about France
        if kind == "worked_before":
            value = _worked_before(asked, values)
        if kind == "subject":
            value = _subject(asked, values)
        if kind == "availability" and re.search(r"deplacement|travel|week.?end|horaire|shift|astreinte|interview|entretien",
                                                asked):
            value = ""  # available to travel, for shifts, for an interview: never the start date
        if kind == "availability" and value and (f["type"] == "date" or re.search(
                r"[mj]{2}/[dj]{2}/(?:yyyy|aaaa)|[dj]{2}/[mj]{2}/(?:yyyy|aaaa)|yyyy-mm-dd|" + _DATE_PICKER, _text(f), re.I)):
            # a start date asked as a date (Workable: 'MM/DD/YYYY'): available now, so today, in the field's own format
            if not re.match(r"imm", _fold(value)):
                value = ""
            else:
                import datetime as _dt
                d, ph = _dt.date.today(), _text(f).lower()
                value = d.isoformat() if f["type"] == "date" or "yyyy-mm-dd" in ph or re.search(_DATE_PICKER, ph) else \
                    d.strftime("%m/%d/%Y") if re.search(r"mm/dd", ph) else d.strftime("%d/%m/%Y")
        if kind == "salary" and value and f["tag"] != "select" and f["type"] not in ("number", "radio") and not re.search(
                r"chiffres|digits|numbers? only|nombre entier|sans unite|uniquement (?:la valeur|des chiffres)|numeric", asked):
            english = re.search(r"\b(?:what|your|expect\w*|salary|range|annual)\b", asked) and \
                not re.search(r"\b(?:quel|votre|vos|pretention|salaire|annuel)\b", asked)
            value = f"{int(value):,} EUR gross per year" if english else \
                f"{int(value):,} € brut annuel".replace(",", " ")  # (a field asking digits only gets the number)
        if kind == "french" and value and f["tag"] in ("textarea", "input") and f["type"] not in ("radio", "checkbox"):
            english = bool(re.search(r"\b(?:what|your|level|do you|are you|proficien)\b", asked))
            if re.search(r"\b(?:do|are|can) you\b|parlez.vous|parles.tu|etes.vous|maitrisez", asked):  # a yes / no question
                value = ("Yes" if english else "Oui") if _level_index(_fold(value)) in (0, 1, 2) else ""
            elif english:
                value = {"Langue maternelle (natif)": "Native", "Bilingue (C2)": "Bilingual (C2)", "Courant (C1)": "Fluent (C1)",
                         "Professionnel (B2)": "Professional working proficiency (B2)"}.get(value, value)
        if kind == "english" and value and f["tag"] in ("textarea", "input") and f["type"] not in ("radio", "checkbox") and \
                re.search(r"\b(?:what|your|level|english)\b", asked) and not re.search(r"\b(?:quel|votre|niveau)\b", asked):
            value = {"Bilingue (C2)": "Bilingual (C2)", "Courant (C1)": "Fluent (C1)",
                     "Professionnel (B2)": "Professional working proficiency (B2)"}.get(value, value)  # (English form)
        if not value:
            continue
        el = frame.locator(f'[data-jf="{f["id"]}"]')
        try:
            if f["type"] == "radio":  # yes / no questions and civility: the radio whose label says the answer
                if kind in _RADIO_KINDS and not f["checked"] and _group_choice(f, fields, kind, value):
                    _tick(el)  # (Greenly on Welcome Kit, 18 Dec 2026: its styled radios 'outside of the viewport' for a click)
                    done.append(kind)
                continue
            if f["type"] == "checkbox":
                # consents, newsletters, terms: always the user's. 'How did you hear about us?' asked with boxes (Theodo,
                # 27 Nov 2026: required): the one box saying the user's answer ('Le site Theodo')
                # (and the years of experience asked with boxes: Theodo's '0-2', '3-5'…: the one box)
                # 28 Nov 2026: Recruitee draws a one-answer question as boxes ('When would you be available to join us?':
                # 'Right away' / 'In less than 3 months'…; an English level list): the box saying the user's answer. Never
                # the legal status (right to work, nationality): a box 'permit to work (titre de séjour)' is not a citizen's
                if kind in _BOX_KINDS and not f["checked"] and _group_choice(f, fields, kind, value):
                    _tick(el)
                    done.append(kind)
                continue
            if f["tag"] == "select":
                i = pick_option(f["options"], kind, value)
                if i is None and kind == "region":  # a list of the departments (Thales)
                    i = pick_option(f["options"], kind, values.get("department", ""))
                if i is not None and i != f["chosenIndex"] and (f["chosenIndex"] <= 0 or _PLACEHOLDER.search(_fold(f["chosen"]))):
                    el.select_option(index=i, timeout=3000)
                    try:  # a styled list over it (bootstrap-select: SNCF, select2, chosen) shows the choice too
                        el.evaluate(_REDRAW_LIST)
                    except Exception:
                        pass
                    done.append(kind)
                continue
            if (f["value"] or "").strip():
                continue  # already filled: never replaced
            if kind in _YES_NO_TEXT and value in ("yes", "no"):
                english = re.search(r"\b(?:you|are|will|do|the|your)\b", _text(f) + " " + (f.get("group") or ""), re.I)
                value = {"yes": "Yes" if english else "Oui", "no": "No" if english else "Non"}[value]
            if f.get("role") == "combobox":  # Greenhouse, react-select: its list's option, never typed text alone
                if _combo(frame, el, lambda texts: _combo_pick(texts, kind, value) or (
                        _combo_pick(texts, kind, values.get("department", "")) if kind == "region" else None),
                          typed=value if kind in ("country", "city", "nationality", "school") else ""):
                    done.append(kind)
                continue
            _type(el, value, f["tag"])
            if kind == "phone":  # the user lives in France: the phone's country picker beside it on France (+33)
                _phone_country(frame, el, value, values.get("country") or "France")
            if kind == "city":  # a place search (Lever's 'Current location'): its suggestion for the city, chosen
                _suggestion(frame, el, value)
            done.append(kind)
        except Exception:
            continue  # a field the page hides or rebuilds: the others are still filled
    return done


_CV_FILE = re.compile(r"\bcv\b|curriculum|resume|r[ée]sum[ée]|lebenslauf|curr[ií]culo", re.I)
_NOT_CV_FILE = re.compile(r"lettre|cover|motivation|letter|photo|portrait|dipl[oô]m|transcript|relev[ée]|autres?\b|other|"
                          r"additional|compl[ée]mentaire|identit|passport|passeport", re.I)


_YES_NO_KINDS = ("work_authorization", "sponsorship", "relocation", "english", "civility", "employee")
# the answer that agrees: 'I agree', 'Oui', and the acknowledgements Greenhouse's lists give ('Acknowledge', 'I understand',
# 'I certify', 27 Nov 2026: 'GDPR Notice', Datadog's 'I certify that the information provided…' left empty). Never 'No, …'
_AGREE = re.compile(r"^\W*(?:i |je |yes,? (?:i )?)?(?:agree|accept|consent|j.accepte|oui|yes|i have read|j.ai lu|acknowledg|"
                    r"understood|understand|j.ai compris|confirm|certif|je confirme|je reconnais|j.atteste|d.accord)", re.I)
# a required list about the user's data or an attestation of the application: answered when the user allows the terms.
# Never a marketing question (checked with _MARKETING where it is used)
_COMBO_CONSENT = re.compile(r"personal data|resume data|donn[ée]es personnelles|gdpr|rgpd|privacy|confidentialit|consent|"
                            r"data (?:processing|protection|retention)|traitement de (?:mes|vos) donn|\bi certify|\bi confirm|"
                            r"acknowledg|i understand (?:that )?(?:my|the|your)|processed in accordance|je certifie|"
                            r"je reconnais|j.atteste|j.ai pris connaissance|\bi hereby (?:certify|confirm)|\bpolicy\b|"
                            r"\bpolicies\b|guidelines|\bnotice\b(?! period)|code of conduct|\bcharte\b", re.I)
# never agreed to by the app, even allowed: an arbitration (rights given up). A website's AI policy is agreed to when the
# user allows the terms (the user's choice, 1 Dec 2026: 'AI Policy for Application', Anthropic); a statement that the
# answers were written WITHOUT AI is never made (the app's own message is written by AI: rule 'never' in _RULES)
_NEVER_AGREE = re.compile(r"arbitrat|class action|without (?:using |the use of |the help of )?(?:any )?(?:ai\b|artificial)|"
                          r"ai.generated|generated by ai|sans (?:utiliser |l.aide de |recours a )?(?:l.)?(?:ia\b|"
                          r"intelligence artificielle)", re.I)


def _consent_choice(texts) -> int | None:
    """1-based: a consent list's answer that agrees; a list of one answer that refuses nothing, that one (Valtech, 27 Nov
    2026: 'Review Valtech Recruitment Privacy Policy*', its only answer 'Valtech Recruitment Notice')."""
    agree = next((k + 1 for k, t in enumerate(texts) if _AGREE.match(t)), None)
    if agree is None and len(texts) == 1 and not _NO.match(texts[0]) and \
            not re.search(r"\bnot?\b|\bpas\b|\bne\b|refus|declin|disagree", texts[0], re.I):
        return 1
    return agree


_SUGGESTIONS = ("[role=option]:visible, .dropdown-results > *:visible, .pac-item:visible, "
                "[class*=suggestion] li:visible, [class*=autocomplete] li:visible, [class*=suggest-item]:visible")


def _suggestion(frame, el, value) -> bool:
    """A place typed in a search box that wants one of its suggestions (Lever, Google Places): the first suggestion that
    starts with the place, clicked. None shown in 2 s: the typed text stays."""
    want = _fold(value)
    try:  # its search starts on a key typed (Lever), not on the text set at once
        el.press("End")
        el.press_sequentially(" ", delay=30)
        el.press("Backspace")
    except Exception:
        pass
    for _ in range(4):
        frame.wait_for_timeout(500)
        try:
            items = frame.locator(_SUGGESTIONS)
            texts = items.all_inner_texts()[:30]
        except Exception:
            return False
        k = next((i for i, t in enumerate(texts) if _fold(t).strip().startswith(want)), None)
        if k is not None:
            try:
                items.nth(k).click(timeout=3000)
                return True
            except Exception:
                return False
    return False


def _combo_pick(texts, kind, value):
    """1-based: the option of a combobox's list that says the value ('France +33' for France, 'Paris, France' for Paris)."""
    i = pick_option([""] + texts, kind, value)
    if i is None and kind in ("country", "city", "nationality"):
        want = _fold(value)
        i = next((k + 1 for k, t in enumerate(texts) if _fold(t).startswith(want)), None)
    return i


def _combo(frame, el, choose, typed="") -> bool:
    """A combobox (Greenhouse, react-select): opened, the option `choose(texts)` gives (1-based; 0 / None: none) clicked.
    -> True when one was chosen. Nothing chosen: closed again."""
    try:
        el.click(timeout=3000)
        if typed:
            el.fill(typed, timeout=3000)
        texts, opts = [], None
        for _ in range(6):  # its options come at once, or after a search (Greenhouse's city: about 1.5 s)
            frame.wait_for_timeout(500)
            own = el.get_attribute("aria-controls") or el.get_attribute("aria-owns") or ""
            # the list it opened, never another one of the page (Greenhouse: the phone's hidden list of countries)
            opts = frame.locator(f'[id="{own}"] [role=option]') if own and frame.locator(f'[id="{own}"]').count() else \
                frame.locator("[role=option]:visible")
            texts = [t.strip() for t in opts.all_inner_texts()][:200]
            if texts:
                break
        i = choose(texts) if texts else None
        if i:
            opts.nth(i - 1).click(timeout=3000)
            return True
        el.press("Escape")
        if typed:
            el.fill("", timeout=2000)
    except Exception:
        pass
    return False


_REDRAW_LIST = """e => { try { const $ = window.jQuery; if (!$) return; const j = $(e);
  if (j.data('selectpicker')) j.selectpicker('refresh'); if (j.data('select2')) j.trigger('change.select2');
  if (j.data('chosen')) j.trigger('chosen:updated'); } catch (x) {} }"""


_LETTER_FILE = re.compile(r"lettre|cover|motivation|letter|anschreiben", re.I)


def attach_letter(scans, letter_path, note=lambda m: None, name: str = "") -> int:
    """The offer's cover letter (its PDF, written in the app) into the form's letter field: a file field that says
    'Lettre de motivation' / 'Cover letter', never a CV field, never one already holding a file. Never sent.
    letter_path may be a function making the letter (the AI writes it, LaTeX compiles it): called only when the form
    has such a field, so a letter is written only for the forms that take one."""
    if not letter_path or (not callable(letter_path) and not Path(letter_path).exists()):
        return 0
    done = 0
    for fr, sc in scans:
        for f in sc.get("files", []):
            text = " ".join(f.get(k) or "" for k in ("label", "aria", "name", "elid", "near"))
            own = f.get("label") or f.get("aria") or text
            if f.get("has") or not _LETTER_FILE.search(own) or (_CV_FILE.search(own) and not _LETTER_FILE.search(f.get("label") or "")):
                continue
            if callable(letter_path):  # the form takes a letter: written now, once
                note("this form takes a cover letter: writing it (AI)…")
                try:
                    letter_path = letter_path() or ""
                except Exception as e:  # noqa: BLE001 - no letter: the field is left to the user
                    LOG.info("cover letter not made: %s", e)
                    letter_path = ""
                if not letter_path or not Path(letter_path).exists():
                    note("no cover letter could be written: its field is left to you")
                    return 0
            try:
                fr.locator(f'[data-jff="{f["id"]}"]').set_input_files(
                    {"name": name or Path(letter_path).name, "mimeType": "application/pdf",
                     "buffer": Path(letter_path).read_bytes()}, timeout=5000)
                done += 1
            except Exception:
                continue
    if done:
        note("cover letter attached")
    return done


def cv_filename(values: dict) -> str:
    """The name the recruiter sees: 'CV_Jean_Dupont.pdf' (the stored file is named by its fingerprint)."""
    who = "_".join(re.sub(r"[^\w-]+", "-", values.get(k) or "").strip("-") for k in ("first_name", "last_name"))
    return f"CV_{who.strip('_')}.pdf" if who.strip("_") else "CV.pdf"


def attach_cv(scans, cv_path, note=lambda m: None, name: str = "") -> int:
    """The CV chosen for the offer into the form's CV field (the user's request, 19 Nov 2026): a field that says CV /
    résumé, or the page's only file field when it says nothing else. Never a letter, photo or diploma field, never one
    already holding a file. The form is never sent. -> the number of fields that took it."""
    if not cv_path or not Path(cv_path).exists():
        return 0
    if Path(cv_path).name.startswith("CV_"):  # the offer's tracked CV, named after its headline: the name it was made with
        name = Path(cv_path).name  # (24 Dec 2026: uploaded as 'CV_First_Last.pdf', unlike the same CV downloaded)
    done = 0
    every = [(fr, f) for fr, sc in scans for f in sc.get("files", [])]
    for fr, f in every:
        text = " ".join(f.get(k) or "" for k in ("label", "aria", "name", "elid", "near"))
        named = _CV_FILE.search(text) and not _NOT_CV_FILE.search(f.get("label") or f.get("aria") or text)
        alone = len(every) == 1 and not _NOT_CV_FILE.search(text)
        if f.get("has") or not (named or alone):
            continue
        try:
            data = Path(cv_path).read_bytes()
            fr.locator(f'[data-jff="{f["id"]}"]').set_input_files(
                {"name": name or Path(cv_path).name, "mimeType": "application/pdf", "buffer": data}, timeout=5000)
            done += 1
        except Exception:
            continue
    if done:
        note("CV attached")
    return done


def fill_page(page, values: dict, letter: str) -> list[str]:
    done = []
    for fr in page.frames:
        try:
            done += fill_frame(fr, values, letter)
        except Exception:
            continue  # a frame from another website that refuses scripts, or gone
    return done


def has_form(page) -> bool:
    kinds = set()
    for fr in page.frames:
        try:
            kinds |= {field_kind(f) for f in fr.evaluate(_COLLECT)["fields"]}
        except Exception:
            continue
    return len(kinds & _IDENTITY) >= 2


# --------------------------------------------------------------------------- accounts on the websites
ACCOUNTS_FILE = DATA_DIR / "accounts.json"
_ACCOUNTS_LOCK = threading.Lock()
_SYMBOLS = "!#%*-_@"


def site_of(url: str) -> str:
    """The website an account belongs to: its host ('sanofi.wd3.myworkdayjobs.com'), without 'www.'."""
    u = urlparse(url or "")
    if u.scheme == "file":  # a page on this computer (tests): its folder stands for the website
        return "file:" + u.path.rsplit("/", 1)[0]
    h = (u.hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


_SHARED_ATS = re.compile(r"^(?:career|performancemanager|hcm)\d*\.(?:successfactors|sapsf)\.(?:eu|com)$")


def account_site(url: str) -> str:
    """Where an account lives: the website of its sign-in page; on a host many companies share (SAP SuccessFactors'
    career5.successfactors.eu...), that host and the company ('career5.successfactors.eu/atos'): each has its own accounts."""
    site = site_of(url)
    if _SHARED_ATS.match(site):
        m = re.search(r"[?&]company=([A-Za-z0-9_.-]+)", url or "")
        if m:
            return f"{site}/{m[1].lower()}"
    return site


# websites where the user has (or makes) a personal account themselves: the app never makes one there, nor signs in
_OWN_ACCOUNT = re.compile(r"(?:^|\.)(?:linkedin\.com|indeed\.(?:com|fr)|glassdoor\.(?:com|fr)|welcometothejungle\.com|"
                          r"hellowork\.com|apec\.fr|francetravail\.fr|pole-emploi\.fr|monster\.(?:com|fr)|jobteaser\.com|"
                          r"talent\.com|google\.com|facebook\.com|apple\.com|microsoft(?:online)?\.com|live\.com)$")


def own_account_site(url: str) -> bool:
    return bool(_OWN_ACCOUNT.search(site_of(url)))


# an offer applied for on a job board, where the user has their own account (DATAIA, 18 Dec 2026: 'Postuler via LinkedIn'
# to linkedin.com/jobs/view/…): never pressed by the app (a 'LinkedIn' button is often a sign-in), named to the user
_BOARD_NAME = {"linkedin.com": "LinkedIn", "indeed.com": "Indeed", "indeed.fr": "Indeed", "welcometothejungle.com":
               "Welcome to the Jungle", "hellowork.com": "Hellowork", "apec.fr": "Apec", "francetravail.fr": "France Travail",
               "jobteaser.com": "JobTeaser", "glassdoor.com": "Glassdoor", "glassdoor.fr": "Glassdoor", "monster.fr": "Monster"}
# each link, its words, and the words of the small menu or line holding it (France Travail, 18 Dec 2026: 'Postuler à l'offre'
# opens 'Choisissez le partenaire : APEC', its link to the offer on apec.fr)
_BOARD_LINKS = """() => [...document.querySelectorAll('a[href]')].filter(a => a.getClientRects().length).map(a => {
  const t = (a.innerText || a.getAttribute('aria-label') || a.title || '').replace(/\\s+/g, ' ').trim();
  let box = a.parentElement, around = '';
  for (let k = 0; k < 4 && box; k++, box = box.parentElement) {
    const w = (box.innerText || '').replace(/\\s+/g, ' ').trim();
    if (w.length > 400) break;
    around = w;
  }
  return [a.href, t, around]; }).filter(([h, t]) => /^https?:/.test(h) && t && t.length < 80)"""
_PARTNER = re.compile(r"choisissez (?:le|un) partenaire|postuler (?:sur|via|chez) (?:le site )?(?:du |de notre |d.un )?partenaire|"
                      r"apply (?:on|via) (?:our |the )?partner", re.I)


def apply_elsewhere(page) -> tuple[str, str] | None:
    """The job board this offer page sends its applicants to, by a link saying 'apply' (or the board's name in an apply
    menu) -> (board name, offer link)."""
    here = site_of(page.url)
    for fr in page.frames[:6]:
        try:
            links = fr.evaluate(_BOARD_LINKS)
        except Exception:
            continue
        for href, text, around in links:
            host = site_of(href)
            if ".".join(host.split(".")[-2:]) == ".".join(here.split(".")[-2:]):
                continue  # this website's own link (France Travail's 'Postuler à l'offre' on France Travail): not elsewhere
            name = next((n for d, n in _BOARD_NAME.items() if host == d or host.endswith("." + d)), "")
            path = urlparse(href).path.lower()
            if not re.search(r"job|emploi|offre|viewjob", path) or \
                    re.search(r"oauth|login|signin|sign-in|connexion|share|partag", href, re.I):
                continue
            short = re.sub(r"\W", "", text.lower())
            named = bool(name) and len(short) >= 3 and short in re.sub(r"\W", "", name.lower())  # 'APEC' for Apec
            if name and (_APPLY_WORD.search(text) or (named and (_PARTNER.search(around) or _APPLY_WORD.search(around)))):
                return name, href
            if not name and host != here and _PARTNER.search(around) and len(text) <= 40 and not _APPLY_WORD.search(text):
                return text, href  # the partner a public service sends its applicants to ('Choisissez le partenaire : X')
    return None


def _elsewhere_msg(board) -> str:
    return (f"This offer is applied for on {board[0]}: open its page there with your own account ({board[1][:120]}); "
            f"the app never signs in on {board[0]}.")


def new_password(n: int = 16) -> str:
    """A strong password for one website: at least 2 lower-case and 2 upper-case letters, 2 digits and 2 of the symbols
    most websites accept (Sorbonne Université's rule, 20 Nov 2026: 12 characters, 2 digits, 2 non-alphanumeric)."""
    alphabet = string.ascii_letters + string.digits
    while True:
        p = "".join(secrets.choice(alphabet) for _ in range(n - 2)) + "".join(secrets.choice(_SYMBOLS) for _ in range(2))
        p = "".join(secrets.SystemRandom().sample(p, len(p)))
        if sum(c.islower() for c in p) >= 2 and sum(c.isupper() for c in p) >= 2 and sum(c.isdigit() for c in p) >= 2:
            return p


def load_accounts(path=None) -> dict:
    try:
        return json.loads(Path(path or ACCOUNTS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_accounts(d: dict, path=None):
    p = Path(path or ACCOUNTS_FILE)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(d, indent=1, ensure_ascii=False), encoding="utf-8")
    p.chmod(0o600)  # this computer's user only


# words of a website's address that say nothing of the company ('akka-cand.talent-soft.com' is Akkodis, 'talent-soft' is not)
_GENERIC_WORDS = {"www", "com", "fr", "eu", "net", "org", "io", "co", "jobs", "job", "career", "careers", "carriere", "carrieres",
                  "cand", "candidat", "candidats", "recrute", "recrutement", "recruitment", "recruiting", "emploi", "emplois",
                  "talent", "talents", "soft", "talentsoft", "icims", "join", "apply", "offres", "offre", "portal", "global",
                  "france", "group", "groupe", "international", "digital", "solutions", "services", "consulting",
                  "technologies", "engineering", "systems", "login", "auth", "account", "accounts", "myjobs", "external"}


def _words(host: str) -> set:
    return {w for w in re.split(r"[.\-]", host.lower()) if len(w) >= 4 and w not in _GENERIC_WORDS and not w.isdigit()}


_ACCOUNT_LABELS = _GENERIC_WORDS | {"sso", "signin", "connexion", "identity", "idp", "rh", "hr", "my", "mon", "espace",
                                     # 'talentacquisition.3ds.com' for 3ds.com (27 Nov 2026)
                                     "talentacquisition", "acquisition", "candidates", "candidate", "hiring", "postuler",
                                     "candidature", "candidatures", "recrutements"}


def _account_address(host: str, base: str) -> bool:
    """The domain itself or one of its sign-in / career addresses ('login.ibm.com', 'emploi.cnrs.fr'), never another of
    its websites ('gdr-iasis.cnrs.fr', a lab)."""
    labels = host[: -len(base)].strip(".").split(".") if host.endswith(base) else [host]
    return all(not x or x in _ACCOUNT_LABELS or all(w in _ACCOUNT_LABELS for w in re.split(r"-", x)) for x in labels)


def _account_key(site: str, d: dict) -> str | None:
    """The key of the account held for a website: its own, else the same company's under another address (Akkodis:
    'talentsoft.akka-technologies.com' for 'akka-cand.talent-soft.com'; 'ibm.com' for 'login.ibm.com'). Workday and
    SuccessFactors keep an account per company tenant: their own key only."""
    if site in d:
        return site
    host = site.split("/")[0]
    if _SHARED_ATS.match(host) or re.search(r"myworkday(?:jobs|site)\.com$|icims\.com$", host) or host.startswith("file:"):
        return None
    mine = _words(host)
    base = ".".join(host.split(".")[-2:])
    for k in d:
        kh = k.split("/")[0]
        if _SHARED_ATS.match(kh) or re.search(r"myworkday(?:jobs|site)\.com$|icims\.com$", kh) or kh.startswith("file:"):
            continue
        if ".".join(kh.split(".")[-2:]) == base:
            # one domain: one account only between its own sign-in and career addresses ('login.ibm.com' and 'ibm.com';
            # 'emploi.cnrs.fr' and 'cnrs.fr'). An institution's other addresses are other websites with their own accounts
            # (27 Nov 2026: the CNRS account tried on the GdR IASIS intranet 'gdr-iasis.cnrs.fr', refused, then marked
            # 'wrong password' and its 'forgotten password' opened). Never the words they share: the domain's own name
            if base not in ("talent-soft.com", "successfactors.eu", "jobs.net") and _account_address(host, base) \
                    and _account_address(kh, base):
                return k
            continue
        theirs = _words(kh)
        if mine & theirs or any(len(a) >= 5 and len(b) >= 5 and (a in b or b in a) for a in mine for b in theirs):
            return k  # 'akka' in both; 'arkea' inside 'cmarkea'
    return None


def account(site: str, email: str, create: bool = False, path=None) -> dict | None:
    """The account the app holds on a website (or the same company's under another address), or a new one (a password
    made for that website alone) when create."""
    with _ACCOUNTS_LOCK:
        d = load_accounts(path)
        key = _account_key(site, d)
        if key or not create:
            return d.get(key) if key else None
        d[site] = {"email": email, "password": new_password(), "state": "creating", "created": _now()}
        _save_accounts(d, path)
        return d[site]


def set_account(site: str, path=None, **kw):
    with _ACCOUNTS_LOCK:
        d = load_accounts(path)
        key = _account_key(site, d)
        if key:
            d[key].update(kw)
            _save_accounts(d, path)


def _now() -> str:
    from datetime import datetime
    return datetime.now().isoformat(timespec="seconds")


# --------------------------------------------------------------------------- what kind of page, which button
_SIGNUP_TXT = re.compile(r"cr[ée]er (?:un |mon |votre )?compte|(?:me |vous )?cr[ée]e[rz]? (?:un |mon |votre )?(?:compte|espace|"
                         r"profil)|s'inscrire|je m'inscris|inscrivez.vous|\binscription\b|"
                         r"create (?:an |a |my |your )?(?:new )?account|sign ?up|\bregister\b|nouveau candidat|new (?:user|candidate)|"
                         r"pas encore inscrit|pas encore de compte|pas de compte|not (?:yet )?registered|no account yet|"
                         r"don.t have an account|new here",
                         re.I)
# Parrot (talentview, 26 Nov 2026): 'Déjà inscrit ? Connectez-vous' under its sign-up form
_SIGNIN_BTN = re.compile(r"^\s*(?:d[ée]j[àa] (?:inscrit|un compte|candidat)\s*\?\s*)?(?:se connecter|connexion|me connecter|je me connecte|"
                         r"connectez[- ]vous|identifiez[- ]vous|s.identifier|je m.identifie|sign ?in|log ?in|login|connect)"
                         r"\s*[→›»>]?\s*$",
                         re.I)
_CREATE_BTN = re.compile(r"^\s*(?:cr[ée]er (?:un |mon |votre )?(?:compte|espace(?: candidat)?|profil)|cr[ée]er|s'inscrire|"
                         r"je m'inscris|inscription|(?:s'|m')?enregistrer|je m'enregistre|valider (?:mon |l')?inscription|"
                         r"ouvrir (?:un |mon )?compte|create (?:an |a |my |your )?(?:new )?(?:account|profile)|sign ?up|"
                         r"register(?: now)?|valider|continuer|continue|suivant|next|submit|envoyer|save|terminer|"
                         r"modifier(?: mon| le)?(?: mot de passe)?|r[ée]initialiser(?: (?:mon |le )?mot de passe)?|changer(?: (?:mon |le )?"
                         r"mot de passe)?|(?:reset|update|change|set|save) (?:my |the )?(?:new )?password|confirmer|confirm|"
                         r"enregistrer (?:mon |le |votre )?(?:nouveau )?mot de passe|valider (?:mon |le )?(?:nouveau )?mot de passe)"
                         r"\s*[→›»>]?\s*$", re.I)  # (on an account form only: 'Enregistrer' there makes the account)
_VERIFY_BTN = re.compile(r"^\s*(?:v[ée]rifier|valider|confirmer|verify|confirm|submit|envoyer|continuer|continue|suivant|next)\b",
                         re.I)
_CODE_FIELD = re.compile(r"\bcode\b|\botp\b|v[ée]rification|verification|one.time|\bpin\b", re.I)
_USERNAME = re.compile(r"user.?name|identifiant|nom d.utilisateur|\blogin\b", re.I)
_TERMS = re.compile(r"(?:accepte|agree|accept|lu et|read and|consent).{0,90}(?:conditions|terms|cgu|politique|privacy|"
                    r"mentions|confidentialit|policy|donn[ée]es (?:personnelles|[àa] caract[eè]re personnel)|personal "
                    r"(?:data|information)|traitement)|conditions g[ée]n[ée]rales|terms (?:of use|and conditions|of service)|"
                    r"privacy policy|politique de confidentialit|"
                    # Welcome Kit (Station F, 18 Dec 2026): 'J'accepte que mes données soient traitées par Craft AI pour le
                    # compte du recruteur dans le cadre de ma candidature', not marked required
                    r"(?:accepte|agree|consent)s?\b.{0,30}(?:donn[ée]es|data)\b.{0,30}(?:trait[ée]es|process(?:ed|ing))", re.I)
# terms to read and accept through a link (SuccessFactors' privacy statement), then the window's 'accept' button
_TERMS_LINK = re.compile(r"^\s*(?:lire et accepter|read and accept|accepter|accept)\b.{0,60}(?:d[ée]claration|politique|"
                         r"privacy|confidentialit|conditions|terms|data|donn[ée]es)", re.I)
_TERMS_OK = re.compile(r"^\s*(?:accepter|j'accepte|accept|i accept|i agree|agree|j'ai lu et j'accepte|accept and close)\s*$",
                       re.I)
# 'create an account using any of these options' (Siemens): the one without a CV, the user's details typed in
# a link to the account form, by its address (SFR: 'Pas encore inscrit ?' -> /account/register)
_SIGNUP_HREF = re.compile(r"/(?:account/)?(?:register|signup|sign-up|inscription|creer-?(?:un-?)?compte|create-?account)\b", re.I)
# a captcha asked as a text to copy (an image of letters): the user's, like any other
_TEXT_CAPTCHA = re.compile(r"captcha|recopie[rz] (?:le texte|les caract[eè]res|le code)|code (?:de s[ée]curit[ée] )?(?:ci-dessus|affich[ée])|"
                           r"(?:type|enter) the (?:characters|text|code) (?:you see|shown|above|in the image)", re.I)
_SELF_FILL = re.compile(r"^\s*(?:self[- ]?complete|fill (?:it )?in manually|enter (?:your )?(?:details|information) manually|"
                        r"manually|saisie manuelle|saisir manuellement|remplir manuellement|manuellement|without (?:a )?(?:cv|"
                        r"resume)|sans cv)\b", re.I)
# an application shown once signed in, and its identity section
_APP_OPEN = re.compile(r"vous candidatez|votre candidature|formulaire de candidature|your application|apply(?:ing)? for this "
                       r"(?:job|position)|candidater? (?:a|à) l.offre", re.I)
_SECTION = re.compile(r"^\W*(?:ouvrir |open |afficher |show |compl[ée]ter |edit )?(?:vos |your |mes |my )?(?:informations? (?:d.identit[ée]|personnelles)|identit[ée]|coordonn[ée]es|"
                      r"[ée]tat civil|personal (?:details|information|data)|contact (?:details|information))\b", re.I)
_RESEND = re.compile(r"(?:envoyer|renvoyer) (?:le |l'|un )?(?:e-?mail|mail|lien|courriel)? ?(?:[àa] nouveau|de nouveau)|"
                     r"^\s*renvoyer|resend|send (?:the |a )?(?:new )?(?:e-?mail|link)? ?again|send (?:a )?new (?:link|e-?mail)", re.I)
_TERMS_SHOWN = re.compile(r"\bCGU\b|conditions g[ée]n[ée]rales|terms (?:of use|and conditions|of service)|privacy policy|"
                          r"politique de confidentialit|donn[ée]es personnelles|personal data", re.I)
# a required box about the website's information notice ('prendre connaissance des mentions d'information... cocher')
_CONSENT = re.compile(r"mentions|information|donn[ée]es|cocher la case|consent|accept|politique|cgu|conditions|privacy|"
                      r"confidentialit|i have read|j'ai lu|acknowledg|i understand|i certify|i confirm|je certifie|"
                      r"je confirme|je reconnais|j.ai pris connaissance|j.accepte de transmettre|donn[ée]es de candidature", re.I)
_MARKETING = re.compile(r"newsletter|offres? (?:commerciales|partenaires)|marketing|partenaires|partners|promotion|"
                        r"alertes?|job alerts?|recevoir|receive|communications? (?:commerciales|marketing)", re.I)
# a privacy agreement asked in a window over the form (Eightfold, 18 Dec 2026: STMicroelectronics, once the CV is read,
# 'Accord de confidentialité des données … veuillez cliquer sur « Accepter » pour continuer', 'Annuler' / 'Je suis d'accord';
# the window covered the form and its country list stayed empty): its button that agrees, pressed when the user allows the
# terms. Never a cookie banner (refused elsewhere), marketing, an arbitration, a window holding a form, nor a sending button
_PRIVACY_WINDOW = re.compile(r"confidentialit|donn[ée]es (?:personnelles|de candidature)|personal data|privacy|"
                             r"data (?:privacy|protection|processing)|\brgpd\b|\bgdpr\b|traitement de (?:vos|mes) donn", re.I)
_WINDOW_OK = re.compile(r"^\s*(?:je suis d.accord|d.accord|accepter|j.accepte|accept|i accept|i agree|agree)\s*$", re.I)
# a window whose words make its one button the agreement (STMicroelectronics' 'ST Recruiting Privacy Terms', 18 Dec 2026:
# 'By engaging with us (clicking one of the Call-To-Action buttons) you are subject to the Privacy Terms', its only button
# 'Find Your Next Adventure'); never a refusal, a closing cross nor a link to the policy itself
_WINDOW_ONE = re.compile(r"\b(?:by|en) (?:engaging|clicking|cliquant|continuing|continuant|poursuivant|using|utilisant)\b|"
                         r"click(?:ing)? .{0,40}(?:accept|agree|button)|cliqu\w* sur .{0,30}(?:accepter|bouton|continuer)", re.I)
_WINDOW_NO = re.compile(r"^\W*(?:no|non|annuler|cancel|refus\w*|declin\w*|reject\w*|rejeter|close|fermer|later|plus tard|x|×)?\W*$|"
                        r"^\W*(?:no|non|annuler|cancel|refus\w*|declin\w*|reject\w*|rejeter|close|fermer)\b", re.I)
# a window's button that ends something (the application's last step): never pressed as an agreement
_WINDOW_ENDS = re.compile(r"confirm|valid|termin|finish|finalis|complete|compl[ée]ter|done\b|soumet|subm", re.I)
_WINDOWS = r"""() => {
  for (const e of document.querySelectorAll('[data-jw]')) e.removeAttribute('data-jw');
  const out = [];
  [...document.querySelectorAll('[role=dialog], [role=alertdialog], [aria-modal=true]')].forEach((d, i) => {
    const r = d.getBoundingClientRect(), cs = getComputedStyle(d);
    if (!r.width || !r.height || cs.visibility === 'hidden' || cs.display === 'none') return;
    if (d.querySelector('input:not([type=hidden]), select, textarea')) return;  // a form in a window: never agreed for
    const buttons = [];
    [...d.querySelectorAll('button, [role=button], a')].forEach((b, j) => {
      if (!b.getBoundingClientRect().width) return;
      if (b.tagName === 'A' && b.target === '_blank') return;  // the policy itself, opened beside: never the agreement
      b.setAttribute('data-jw', i + '-' + j);
      buttons.push({id: i + '-' + j, text: (b.innerText || b.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim()});
    });
    out.push({text: (d.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 2000), buttons});
  });
  return out;
}"""


def _after_window(page):
    """The form once the window agreed to is gone: the website reads the CV only then and fills its form (ST: the country,
    then a region list drawn 1-2 s later), its requests done, 6 s at most."""
    page.wait_for_timeout(800)
    try:
        page.wait_for_load_state("networkidle", timeout=6000)
    except Exception:
        pass
    page.wait_for_timeout(700)


def _agree_privacy_window(page, note=lambda m: None) -> bool:
    """A window over the form asking to agree to the website's privacy terms: its 'I agree' pressed (_PRIVACY_WINDOW).
    Only called when the user allows the terms. -> True when one was pressed."""
    try:
        wins = page.evaluate(_WINDOWS)
    except Exception:
        return False
    for w in wins:
        said = w["text"]
        if not _PRIVACY_WINDOW.search(said) or re.search(r"cookie|traceur|tracker", said, re.I) or \
                _MARKETING.search(said) or _NEVER_AGREE.search(said):
            continue
        ok = next((b for b in w["buttons"] if _WINDOW_OK.match(b["text"])), None)
        some = [b for b in w["buttons"] if not _WINDOW_NO.match(b["text"])]
        if ok is None and len(some) == 1 and _WINDOW_ONE.search(said):
            ok = some[0]
        if not ok or _FINAL_SEND.search(ok["text"]) or _SENDS.search(ok["text"]) or _WINDOW_ENDS.search(ok["text"]):
            continue  # 'En cliquant sur Postuler, vous acceptez…' [Postuler]: that window sends the application, never pressed
        loc = page.locator(f'[data-jw="{ok["id"]}"]').first
        try:
            loc.click(timeout=3000)
        except Exception:
            try:
                loc.dispatch_event("click", timeout=2000)
            except Exception:
                continue
        note(f"the website's privacy agreement accepted ('{ok['text'][:30]}': you allowed its terms)")
        return True
    return False


def _text(f: dict) -> str:
    return " ".join(f.get(k) or "" for k in ("label", "aria", "placeholder", "name", "elid", "near"))


def code_fields(fields: list[dict]) -> list[dict]:
    """Fields asking for a code received by email (never a postal code, a promo code or a country code)."""
    return [f for f in fields if f["type"] in ("text", "number", "tel", "input") and _CODE_FIELD.search(_text(f))
            and not re.search(r"postal|zip|promo|pays|country|indicatif", _text(f), re.I) and field_kind(f) is None]


def page_kind(scan: dict) -> str:
    """application_form | sign_up | sign_in | email_code | offer_page | other, from the page's fields and buttons."""
    fields, buttons = scan["fields"], scan["buttons"]
    pw = [f for f in fields if f["type"] == "password"]
    kinds = {field_kind(f) for f in fields if f["type"] != "password"}
    if code_fields(fields) and not pw and len([f for f in fields if f["type"] not in ("checkbox", "radio")]) <= 3:
        return "email_code"
    signup = any(_SIGNUP_TXT.search(b["text"]) for b in buttons if b["tag"] != "a")
    identity = kinds & _IDENTITY
    if len(pw) >= 2 or (pw and signup and identity & {"first_name", "last_name", "full_name"}):
        return "sign_up"  # a password and its confirmation, or a 'create my account' button beside the details
    if pw and len(identity) <= 2:
        return "sign_in"  # an email (or user name) and a password
    # one password field among many details: an application form; its password stays the user's
    if len(kinds & _IDENTITY) >= 2:
        return "application_form"
    if any(apply_rank(b) is not None for b in buttons):
        return "offer_page"
    return "other"


def pick_button(buttons: list[dict], rx, prefer_submit=True) -> dict | None:
    """The page's button or link whose text says the action; a real button before a link."""
    hits = [b for b in buttons if rx.search(b["text"])]
    if prefer_submit:
        hits.sort(key=lambda b: (b["tag"] == "a", b["type"] != "submit"))
    return hits[0] if hits else None


def _el(frame, f: dict):
    return frame.locator(f'[data-jf="{f["id"]}"]')


_SEC_Q = re.compile(r"question (?:de s[ée]curit[ée]|secr[eè]te)|security question|secret question", re.I)
_SEC_A = re.compile(r"r[ée]ponse|answer", re.I)
SECURITY_QUESTION = "Code Job Finder ?"


def _tick(el):
    """A checkbox ticked: clicked, or (hidden under a styled box: Phenom, Orange) its own click() in the page, which the
    website's scripts see too."""
    try:
        el.check(force=True, timeout=3000)
    except Exception:
        el.evaluate("e => { if (!e.checked) e.click(); }")


_NEW_PW = re.compile(r"nouveau|nouvel|new|confirm|ressaisi|r[ée]p[ée]t|retype|repeat|again|v[ée]rif", re.I)


def fill_account(frame, scan: dict, acct: dict, allow_terms: bool, roles=None, reset=False) -> dict:
    """A sign-in or sign-up form: the account's email (or user name) and password in every password field, and a security
    question the website asks (a fixed question, an answer made for the website, kept with the password). -> what was
    done, whether a terms box is left to the user, and the security answer to keep ('security')."""
    done, terms_left, security = [], False, {}
    asks_q = any(_SEC_Q.search(_text(f)) for f in scan["fields"])
    fields = scan["fields"]
    if reset and any(f["type"] == "password" and _NEW_PW.search(_text(f)) for f in fields):
        # a page setting a new password (Arkéa): its 'new' and 'confirm' fields only, never the sign-in in its header
        fields = [f for f in fields if f["type"] == "password" and _NEW_PW.search(_text(f))]
    for f in fields:
        role = (roles or {}).get(claude_forms.field_key(f))
        try:
            if asks_q and f["type"] != "password" and (_SEC_Q.search(_text(f)) or _SEC_A.search(_text(f))):
                if f["value"] and f["tag"] != "select":
                    continue
                if _SEC_Q.search(_text(f)):
                    if f["tag"] == "select":  # the website's own questions: its first one
                        i = next((i for i, o in enumerate(f.get("options") or []) if i and not _PLACEHOLDER.search(_fold(o))), None)
                        if i is not None:
                            _el(frame, f).select_option(index=i, timeout=3000)
                            security["security_question"] = f["options"][i]
                    else:
                        _el(frame, f).fill(acct.get("security_question") or SECURITY_QUESTION, timeout=3000)
                        security["security_question"] = acct.get("security_question") or SECURITY_QUESTION
                else:
                    answer = acct.get("security_answer") or new_password(12).replace("@", "x").replace("!", "x")
                    _el(frame, f).fill(answer, timeout=3000)
                    security["security_answer"] = answer
                done.append("security question")
                continue
            if f["type"] == "password" or role in ("password", "password_confirm"):
                if not f["value"]:
                    _type(_el(frame, f), acct["password"], f["tag"])
                    done.append("password")
            elif f["type"] == "checkbox":
                text = f.get("label") or f.get("group") or f.get("near") or ""
                if f.get("label") and len(f["label"]) < 25 and f.get("group"):  # SII: 'Validation' under 'Consentement et
                    text = f"{f['label']} {f['group'][:200]}"                    # validation': its heading says what it is
                # Phenom: '* J'accepte...'; ICM (18 Dec 2026): '… des données personnelles … (case obligatoire)'
                required = f.get("required") or re.search(r"\*\s*$|^\W*\*|\((?:case |champ )?obligatoire\)|"
                                                          r"\((?:required|mandatory)\)", text.strip(), re.I)
                consent = _TERMS.search(text) or (required and _CONSENT.search(text))
                if role == "terms" or (consent and not _MARKETING.search(text)):
                    if not f["checked"]:
                        if allow_terms:
                            _tick(_el(frame, f))
                            done.append("terms")
                        else:
                            terms_left = True
            elif role in ("username", "email") or field_kind(f) == "email" or _USERNAME.search(_text(f)):
                if not f["value"]:
                    _type(_el(frame, f), acct["email"], f["tag"])
                    done.append("email")
        except Exception:
            continue
    return {"done": done, "terms_left": terms_left, "security": security}


_DOC = re.compile(r"\.(?:pdf|docx?|odt|rtf)(?:$|[?#])", re.I)


# what a page shows, in short: the same after a click that did nothing
_LOOK = "() => [...document.querySelectorAll('a, button, input, [role=button], [role=menu], [role=dialog]')].filter(e => " \
        "{ const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; }).length + ':' + " \
        "(document.body ? document.body.innerText.length : 0)"


def _frame_loading(page) -> bool:
    """A frame big enough to hold the offer or its form whose own document is still loading (no body yet)."""
    for fr in page.frames[1:]:
        try:
            if fr.is_detached():
                continue
            box = fr.frame_element().bounding_box()
            if box and box["width"] >= 200 and box["height"] >= 150 and fr.evaluate("document.readyState") == "loading":
                return True
        except Exception:
            continue
    return False


def settle(page, idle=5000, frames=12.0):
    """Let a page finish loading, and a page built by its scripts (Workday, Ashby...) show its content. A large frame
    still loading (iCIMS shows the offer and its 'Postuler' in one: Carrefour, 27 Nov 2026, the frame without a body yet,
    the page read without it and taken for 'nothing to do') is waited for, `frames` seconds at most."""
    for state, t in (("domcontentloaded", 15000), ("networkidle", idle)):
        try:
            page.wait_for_load_state(state, timeout=t)
        except Exception:
            pass
    try:
        page.wait_for_timeout(400)
        end = time.time() + frames
        while time.time() < end and _frame_loading(page):
            page.wait_for_timeout(500)
    except Exception:
        pass


# the last line of defence (CNRS, 20 Nov 2026: an AI reading took the application page for an offer and named its 'Envoyer ma
# candidature'): a button that says it SENDS the application is never clicked, whoever chose it
_FINAL_SEND = re.compile(r"(?:envoyer|soumettre|valider|finaliser|confirmer|transmettre|d[ée]poser) (?:ma |votre |la |cette )?"
                         r"candidature|(?:submit|send|complete|finish|confirm) (?:my |your |the |this )?application|"
                         r"submit (?:and|&) (?:apply|send)|je (?:confirme|valide|finalise) ma candidature|"
                         r"postuler maintenant et envoyer|bewerbung (?:absenden|senden)", re.I)


# the two waits shortened on 28 Nov 2026 (a click that opened its page in the same tab; a CV nothing reads): switches to
# measure them against the full waits
FAST_CLICK, FAST_CV = True, True


def _click(frame, b: dict, page):
    """Click a button or link; follow the tab it opens, if any. -> the page now shown. When something covers the button:
    the website's own click layer (Workday) takes a real click at its place; a banner or a scrolling box gets the click
    sent to the button itself. A button that sends the application is never clicked (_FINAL_SEND)."""
    if _FINAL_SEND.search(b.get("text") or ""):
        LOG.warning("refused to click %r: it sends the application", b.get("text"))
        return page
    ctx = page.context
    before, url0 = list(ctx.pages), page.url
    loc = frame.locator(f'[data-jb="{b["id"]}"]')
    try:
        href, blank = loc.evaluate("e => (e.tagName === 'A' && /^(https?|file):/i.test(e.href)) ? [e.href, e.target === '_blank']"
                                   " : ['', false]", timeout=2000)
    except Exception:
        href, blank = "", False
    look = _LOOK
    try:
        before_look = page.evaluate(look) if href else None
    except Exception:
        before_look = None
    try:
        loc.click(timeout=4000)
    except Exception as e:
        cover = next((ln for ln in str(e).splitlines() if "intercepts pointer events" in ln), "")
        try:
            if cover and not _BANNER.search(cover):
                loc.click(timeout=3000, force=True)
            else:
                loc.dispatch_event("click", timeout=3000)
        except Exception:
            pass
    try:
        for n in range(6):  # a new tab opens within a moment, or not at all
            new = [p for p in ctx.pages if p not in before and not p.is_closed()]
            # a tab showing a document (a privacy policy PDF the website opens beside) is not the application
            new = [p for p in new if not _DOC.search(p.url or "")]
            if new:
                page = new[-1]
                break
            if FAST_CLICK and n and not blank and page.url.split("#")[0] != url0.split("#")[0]:
                break  # the click opened its page in this tab: no tab opens beside (28 Nov 2026: 1.5 s saved per click)
            page.wait_for_timeout(300)
        else:
            # a link to another page whose click opened nothing (a new tab the browser held back as a popup, Cornerstone
            # at Hardis): its address is opened here
            if href and page.url == url0 and href.split("#")[0] != url0.split("#")[0] and not _DOC.search(href) \
                    and (blank or (before_look is not None and page.evaluate(look) == before_look)):
                # (only when the click changed nothing at all: a 'Postuler »' that opens a menu is no dead link, Alstom)
                page.goto(href, wait_until="domcontentloaded", timeout=45000)
    except Exception:
        pass
    settle(page)
    return page


def scan_page(page) -> list[tuple]:
    """[(frame, scan)] for the page itself (always: its title and text say 'check your email', 'page not found') and its
    frames that hold fields or buttons."""
    out = []
    for fr in page.frames:
        try:
            sc = fr.evaluate(_COLLECT)
        except Exception:
            continue
        if sc["fields"] or sc["buttons"] or fr == page.main_frame:
            out.append((fr, sc))
    return out


def _shape(scans) -> tuple:
    return tuple((len(sc["fields"]), len(sc["buttons"])) for _, sc in scans)


def _refill(page, values: dict, letter: str, roles: dict, rounds: int = 2) -> list[str]:
    """A website reading the CV just given to it locks, rebuilds or empties its form meanwhile (BPCE, Thales on 26 Nov
    2026: the name, email and phone left empty, only 'CV attached'): once it is quiet, the details the app knows and finds
    empty are typed again, twice at most."""
    done = []
    for _ in range(rounds):
        try:
            page.wait_for_load_state("networkidle", timeout=6000)
        except Exception:
            pass
        scans = _still_scan(page)
        empty = [f for _, sc in scans for f in sc["fields"] if f["type"] not in ("checkbox", "radio", "file", "hidden", "password")
                 and not (f["value"] or "").strip() and field_kind(f) in _IDENTITY and values.get(field_kind(f))]
        if not empty:
            break
        for fr, sc in scans:
            done += fill_frame(fr, values, letter, sc, roles)
    return done


def _late(page, values: dict, letter: str, roles: dict):
    """A question drawn after the form looked ready (Neurones on 28 Nov 2026: its degree list left empty twice while two
    applications were filled at once on a slow connection, filled every time alone): once the page is quiet, a required
    field the app has an answer for and finds empty gets it - only those fields, never a list already answered.
    -> (kinds filled, the page's reading now)."""
    try:
        page.wait_for_load_state("networkidle", timeout=3000)
    except Exception:
        pass
    scans = _still_scan(page)
    done = []
    for fr, sc in scans:
        fields = sc["fields"]

        def empty(f):
            if not f.get("required") or f["type"] in ("file", "hidden", "password", "checkbox") or f.get("role") == "combobox":
                return False
            k = field_kind(f)
            if not k or k == "cover_letter" or not values.get(k):
                return False
            if f["type"] == "radio":
                return k in _RADIO_KINDS and bool(f.get("name")) and not any(
                    g["checked"] for g in fields if g["type"] == "radio" and g.get("name") == f.get("name"))
            if f["tag"] == "select":
                return f["chosenIndex"] <= 0 or bool(_PLACEHOLDER.search(_fold(f["chosen"])))
            return not (f["value"] or "").strip()
        todo = [f for f in fields if empty(f)]
        if not todo:
            continue
        groups = {f.get("name") for f in todo if f["type"] == "radio"}
        part = [f for f in fields if f in todo or (f["type"] == "radio" and f.get("name") in groups)]
        try:
            done += fill_frame(fr, values, letter, {**sc, "fields": part}, roles)
        except Exception:
            continue
    return done, scans


_FORM_STATE = ("() => { const all = [...document.querySelectorAll('input:not([type=hidden]), textarea, select')];"
               " return [all.length, all.filter(e => e.disabled || e.readOnly).length,"
               " document.querySelectorAll('[aria-busy=true]').length]; }")


def _form_state(scans) -> list:
    """Each frame's fields: how many, how many locked, parts marked busy (a form a website locks while it reads the CV)."""
    out = []
    for fr, _ in scans:
        try:
            out.append(fr.evaluate(_FORM_STATE))
        except Exception:
            out.append(None)  # a frame gone: it changed
    return out


def _still_scan(page, tries=6, pause=700) -> list[tuple]:
    """The page once it holds still: a page its scripts are building (Workday, SuccessFactors) is read again until two
    readings in a row show the same fields and buttons."""
    scans = scan_page(page)
    for _ in range(tries):
        try:
            page.wait_for_timeout(pause)
        except Exception:
            break
        again = scan_page(page)
        if _shape(again) == _shape(scans):
            return again
        scans = again
    return scans


def _main(scans):
    """The frame that matters: the one whose fields are a form (the user's details, a password), else the one with the
    most fields (a search box in the page does not outweigh a sign-in form in a frame), else the page itself."""
    def weight(x):
        fs = x[1]["fields"]
        return sum(1 for f in fs if f["type"] == "password" or field_kind(f) in _IDENTITY), len(fs)
    return max(scans, key=weight) if scans else (None, {"fields": [], "buttons": [], "captcha": False, "title": "",
                                                       "uploads": 0, "heading": "", "body": ""})


_MEMORABLE = {"first_name", "last_name", "full_name", "email", "phone", "address", "postal_code", "city", "country", "linkedin",
              "website", "civility", "nationality", "degree", "school", "grad_year", "field_of_study", "work_authorization",
              "sponsorship", "how_heard", "cover_letter", "username", "email_code"}  # never a password: none is ever saved there
def _saved_button(scan, memory, step, skip=()):
    """The button that worked at this step on this website before, when the page shows it again ('apply': any of the
    buttons pressed in turn there, 'Postuler' then 'Postuler manuellement')."""
    want = (memory.get("buttons") or {}).get(step)
    texts = want if isinstance(want, list) else [want] if want else []
    hits = [b for b in scan["buttons"] if b["text"] in texts and _button_id(b) not in skip]
    if step != "apply":  # Inria: the header's 'Se connecter' link and the form's own 'Se connecter': the form's button
        hits.sort(key=lambda b: (not b.get("submits"), b["tag"] == "a"))
    return hits[0] if hits else None


_LEARN_ON = ("filled", "nothing", "dry_run", "needs_code", "needs_link", "account_ready")  # visits that went the right way


def drive(page, job: dict, note=lambda m: None, accounts_path=None, max_steps: int = 10):
    """From the offer's page to its filled application form: Postuler / Apply, signing in with the account the app holds
    on the website or creating it, the code received by email (job['code'], given by the user). Stops when the form is
    filled, or when the user has to act (captcha, terms, a code, a page nobody understands). -> (page now shown, status)
    What worked is kept for the next visits, each step under the website it happened on, only when the visit went the
    right way (a button pressed on a page that led nowhere is never learned)."""
    start = site_of(page.url)
    page, status = _drive(page, job, note, accounts_path, max_steps)
    ok = status.get("state") in _LEARN_ON
    if ok:
        for site, d in (job.get("_learn") or {}).items():
            claude_forms.learn(site, buttons=d.get("buttons"), fields=d.get("fields"))
    claude_forms.learn(start, route=job.get("_route") if ok else None, result=status.get("state", ""))
    memory = claude_forms.learned(start)
    if memory.get("route"):
        status["route"] = " → ".join(memory["route"])
    status.setdefault("site", account_site(page.url))
    return page, status


# a choice of ways to sign in (Workday: Apple, Google, email): the email one, never another website's account
_EMAIL_WAY = re.compile(r"^\s*(?:(?:sign in|log ?in|continue|connect|se connecter|connexion|continuer|s'identifier|"
                        r"postuler|apply)\s+(?:with|using|via|avec|par)\s+(?:(?:an?|my|your|votre|mon|une?)\s+)?"
                        r"(?:e-?mail|adresse e-?mail|courriel)(?: address)?|(?:use|utiliser)\s+(?:my |mon |an? |une? )?"
                        r"(?:e-?mail|adresse e-?mail))\s*[→›»>]?\s*$", re.I)
# a sign-in that asks the email first (iCIMS, Oracle, IBM): only on a page that says it is one, never a newsletter box
_LOGIN_PAGE = re.compile(r"log.?in|sign.?in|signin|auth|account|compte|connexion|identif|apply/email|candidate.?(?:home|portal)|"
                         r"hcmui/candidateexperience/.*/apply", re.I)  # (Oracle: the email, a code by email, no password)
_LOGIN_WORDS = re.compile(r"sign in|log in|login|connexion|connectez|se connecter|identifi|your account|votre compte|"
                          r"espace candidat|candidate (?:home|portal|account)|enter your e-?mail|saisissez votre (?:adresse )?e-?mail",
                          re.I)
_NEXT_BTN = re.compile(r"^\s*(?:next|continue|continuer|suivant|valider|sign in|se connecter|log ?in|connexion|ok|"
                       r"let's go|c'est parti|go)\s*[→›»>]?\s*$", re.I)


def email_first(scan, url: str) -> dict | None:
    """The 'next' button of a sign-in page that asks only the email first, or None."""
    fs = [f for f in scan["fields"] if f["type"] not in ("checkbox", "radio") and f["tag"] != "select"]  # (Soitec: a
    if len(fs) != 1 or any(f["type"] == "password" for f in scan["fields"]):  # consent's own list beside the email)
        return None
    if field_kind(fs[0]) != "email" and not re.search(r"e-?mail|ibm ?id|user ?id|username|identifiant|login", _text(fs[0]), re.I):
        return None  # (the one field is the account's email or user name: IBM's 'IBMid')
    code_way = pick_button(scan["buttons"], _SEND_CODE)
    if code_way and field_kind(fs[0]) == "email":  # Roche: 'verify your email address' - Email + 'Get OTP'
        return code_way
    if not (_LOGIN_PAGE.search(url or "") or _LOGIN_WORDS.search(f"{scan.get('title', '')} {scan.get('heading', '')}")):
        return None
    return pick_button(scan["buttons"], _NEXT_BTN)


# a button that sends a code to the email typed (the application starts by verifying it)
_SEND_CODE = re.compile(r"get (?:an? )?(?:otp|code)|send (?:me )?(?:an? |the )?(?:otp|code|verification)|"
                        r"(?:envoyer|recevoir|obtenir) (?:le |un |mon )?code|verify (?:my |your )?e-?mail|"
                        r"v[ée]rifier (?:mon |votre )?(?:e-?mail|adresse)", re.I)
_CHECK_MAIL = re.compile(r"check your (?:e-?mail|inbox|mailbox)|verify your (?:e-?mail|account|address)|confirm your "
                         r"(?:e-?mail|account|address|registration)|(?:e-?mail|link) (?:has been |was )?sent|activate your account|"
                         r"v[ée]rifi(?:ez|er) votre (?:e-?mail|adresse|compte|bo[iî]te)|confirm(?:ez|er) votre (?:e-?mail|adresse|"
                         r"compte|inscription)|(?:e-?mail|courriel|lien) (?:vous )?a [ée]t[ée] envoy[ée]|consultez votre (?:bo[iî]te|"
                         r"messagerie)|activ(?:ez|er) votre compte|lien d.activation|activation link|n.a pas (?:encore )?[ée]t[ée] "
                         r"activ[ée]|(?:is |has )?not (?:yet )?(?:been )?activated|email vous a [ée]t[ée] envoy[ée]|n.a pas (?:encore )?[ée]t[ée] "
                         r"valid[ée]e?|(?:e-?mail|address) (?:is |has )?not (?:yet )?(?:been )?(?:verified|validated|confirmed)|"
                         r"cliquer sur le lien contenu dans", re.I)
# the website says the account is ready (after its activation link, or at once)
_ACCOUNT_OK = re.compile(r"votre compte est (?:maintenant )?actif|compte (?:a [ée]t[ée] |est )(?:activ[ée]|cr[ée][ée]|valid[ée])|"
                         r"inscription est (?:termin[ée]e|finalis[ée]e|valid[ée]e)|account (?:is |has been )?(?:now )?"
                         r"(?:activated|active|confirmed|verified|created)|registration (?:is )?complete|mot de passe a (?:bien )?"
                         r"[ée]t[ée] (?:modifi[ée]|r[ée]initialis[ée]|chang[ée]|enregistr[ée])|(?:modification|changement) (?:de votre "
                         r"mot de passe )?a bien [ée]t[ée] (?:prise en compte|enregistr[ée]e)|password (?:has been |was )?(?:changed|"
                         r"reset|updated)", re.I)
_CV_FIRST = ("This website starts the application with your CV: drop your CV in the window (the website reads it and fills "
             "the form), then click 'Continue' and the app fills what is left.")
_CV_KEPT = re.compile(r"\bcv (?:actuel|existant|enregistr|d[ée]j[àa]|de (?:mon|votre) (?:espace|profil|compte))|"
                      r"(?:current|existing|saved) (?:cv|r[ée]sum[ée])|(?:cv|r[ée]sum[ée]) (?:on file|from (?:my|your) profile)",
                      re.I)
# 26 Nov 2026 (IBM, after a correct sign-in): 'Inscription à l'authentification multifacteur', choose a verification method.
# A security choice on the user's own account: the app never makes it, it says so
_MFA_SETUP = re.compile(r"authentification (?:multi-?\s?facteurs?|[àa] (?:deux|2) facteurs)|multi-?\s?factor auth|"
                        r"two[- ](?:step|factor) (?:verification|authentication)|\b2fa\b|v[ée]rification en (?:deux|2) [ée]tapes|"
                        r"double authentification", re.I)
_MFA_MSG = ("This website asks you to set up two-step verification on your account (how it sends you a code). Choose it "
            "in the window (a choice the app never makes), then click 'Continue'. At the next sign-ins, a code sent by email "
            "is typed in the box the app shows.")


def _shown(frame) -> bool:
    """A challenge frame on screen (a captcha to solve), not one kept hidden until a challenge is needed (invisible
    reCAPTCHA keeps its 'bframe' in the page)."""
    try:
        el = frame.frame_element()
        box = el.bounding_box()
        return bool(box and box["width"] > 50 and box["height"] > 50 and el.is_visible())
    except Exception:
        return True  # unknown: treated as shown (the user's to look at)


# Questions drawn as buttons with a circle / square icon instead of radio inputs (talentview: Parrot, 26 Nov 2026:
# 'A partir de quand êtes vous disponible... ?' then 'Immédiatement / Immediately', '1 to 3 months'...): one group per
# question, the question being the text just above its choices
_CHOICES = r"""() => {
  // a radio's or a box's own drawing only ('circle-question' is a help button: Parrot's 'Centre d'aide')
  const ICONS = /^(circle|circle-dot|dot-circle|circle-check|check-circle|square|square-check|check-square)$/;
  const isChoice = b => b.tagName === 'BUTTON' && (b.innerText || '').trim() && b.offsetParent !== null &&
    [...b.querySelectorAll('svg[data-icon]')].some(s => ICONS.test(s.getAttribute('data-icon')));
  const all = [...document.querySelectorAll('button')].filter(isChoice);
  const groups = [], seen = new Set();
  let k = 0;
  for (const b of all) {
    if (seen.has(b)) continue;
    let box = b.parentElement;
    while (box && [...box.querySelectorAll('button')].filter(c => isChoice(c) && !seen.has(c)).length < 2) box = box.parentElement;
    if (!box) continue;
    const opts = [...box.querySelectorAll('button')].filter(c => isChoice(c) && !seen.has(c));  // each in one group only
    opts.forEach(o => seen.add(o));
    let q = '', e = box;
    for (let i = 0; i < 4 && e && !q; i++, e = e.parentElement) {
      for (let s = e.previousElementSibling; s && !q; s = s.previousElementSibling) {
        const t = (s.innerText || '').trim();
        if (t && t.length < 500) q = t;
      }
    }
    groups.push({question: q.replace(/\s+/g, ' '), options: opts.map(o => {
      o.setAttribute('data-jfc', String(++k));
      const icon = [...o.querySelectorAll('svg[data-icon]')].map(s => s.getAttribute('data-icon')).find(i => ICONS.test(i)) || '';
      return {id: String(k), text: (o.innerText || '').trim().replace(/\s+/g, ' '),
              chosen: /dot|check/.test(icon) || o.getAttribute('aria-pressed') === 'true' ||
                      o.getAttribute('aria-checked') === 'true' || /\b(selected|active|checked|is-checked)\b/.test(o.className || '')};
    })});
  }
  return groups;
}"""
# the question written above a field that has no label of its own, with the hint under it ('(Entrez uniquement la
# valeur en chiffres)'): Parrot's questionnaire
_QUESTION_ABOVE = r"""(ids) => ids.map(id => {
  const el = document.querySelector(`[data-jf="${id}"]`);
  if (!el) return '';
  let q = '', e = el;
  for (let i = 0; i < 5 && e && !/\?/.test(q); i++, e = e.parentElement)
    for (let s = e.previousElementSibling; s && !/\?/.test(q); s = s.previousElementSibling) {
      const t = (s.innerText || '').trim();
      if (t && t.length < 400) q = `${t} ${q}`;
    }
  const after = (el.parentElement && el.parentElement.nextElementSibling) || el.nextElementSibling;
  const hint = after ? (after.innerText || '').trim().slice(0, 200) : '';
  return /\?/.test(q) ? `${q} ${hint}`.replace(/\s+/g, ' ').trim().slice(0, 600) : '';
})"""
# any form control at all, even one the page scan leaves out (hidden radios drawn over): never a 'step without field'
_ANY_CONTROL = r"""() => [...document.querySelectorAll('input:not([type=hidden]), select, textarea, [role=radio], [role=checkbox],
  [role=combobox], [contenteditable=true]')].filter(e => !/g-recaptcha-response|h-captcha-response/.test(
  `${e.className || ''} ${e.name || ''} ${e.id || ''}`)).length"""


def answer_choices(page, values: dict, note=lambda m: None) -> tuple[int, list]:
    """Each question drawn as choice buttons: answered with the user's own answer (the same rules as radio buttons), never
    guessed. -> (questions answered now, questions the app has no answer for)."""
    done, unknown = 0, []
    for fr in page.frames:
        try:
            groups = fr.evaluate(_CHOICES)
        except Exception:
            continue
        for g in groups:
            texts = [o["text"] for o in g["options"]]
            if any(o["chosen"] for o in g["options"]):
                continue
            kind = field_kind({"tag": "input", "type": "radio", "label": texts[0], "group": f"{g['question']} {' '.join(texts)}"})
            value = values.get(kind) or ""
            i = pick_option([""] + texts, kind, value) if kind and value else None
            if not i:
                unknown.append(g["question"][:160] or " / ".join(texts)[:160])
                continue
            try:
                fr.locator(f'[data-jfc="{g["options"][i - 1]["id"]}"]').click(timeout=4000)
                note(f"answered '{g['question'][:60]}': {texts[i - 1][:40]}")
                done += 1
            except Exception:
                unknown.append(g["question"][:160])
    return done, unknown


def _no_control(page) -> bool:
    for fr in page.frames:
        try:
            if fr.evaluate(_ANY_CONTROL) or fr.evaluate(_CHOICES):
                return False
        except Exception:
            continue
    return True


def _intro_step(scans):
    """A step of an application holding no field at all (a company video, a presentation) and its one 'Suivant / Next'
    button: pressed to reach the questions. Never 'Postuler' / 'Envoyer' (_SENDS_FINAL), never on a page with a field.
    -> (frame, button) or None."""
    if any(f["type"] not in ("hidden",) for _, sc in scans for f in sc["fields"]) or any(sc.get("files") for _, sc in scans):
        return None
    found = [(fr, b) for fr, sc in scans for b in sc["buttons"] if not b.get("nav") and b["tag"] != "a"  # (a list's pages)
             and _CV_NEXT.match(b["text"]) and not _SENDS_FINAL.search(b["text"])]
    return found[0] if len(found) == 1 else None


# a page between the job board and the recruiter's website (stage.fr, 18 Dec 2026: 'Tu vas quitter stage.fr pour postuler
# sur le site du recruteur ou de son partenaire.' [Continuer] [Revenir à l'offre]): its 'Continuer' only leads there
_LEAVING = re.compile(r"(?:tu vas|vous allez|you are about to|you(?:'re| are| will be)) (?:quitter|[êe]tre redirig|leave|"
                      r"leaving|be redirected)|redirig[ée]e?s? vers le site|redirected to (?:the|an?) (?:recruiter|employer|"
                      r"company|external|partner)", re.I)
_LEAVE_GO = re.compile(r"^\s*(?:continuer|continue|poursuivre|proceed|acc[ée]der au site|aller sur le site|visit (?:the )?"
                       r"(?:site|website)|go to (?:the )?(?:site|website))\s*[→›»>]?\s*$", re.I)


def _leave_step(scans):
    """A page with no field saying the application goes on at the recruiter's website, and its one 'Continuer': -> (frame,
    button) or None. Never a button that sends (_SENDS_FINAL)."""
    if any(f["type"] != "hidden" for _, sc in scans for f in sc["fields"]) or any(sc.get("files") for _, sc in scans):
        return None
    if not any(_LEAVING.search(f"{sc['title']} {sc.get('heading', '')} {sc.get('body', '')[:1500]}") for _, sc in scans):
        return None
    found = [(fr, b) for fr, sc in scans for b in sc["buttons"]
             if _LEAVE_GO.match(b["text"]) and not _SENDS_FINAL.search(b["text"])]
    return found[0] if len(found) == 1 else None


def _files_asked(scans, job, note=lambda m: None) -> dict:
    """Nothing the app fills on the page, a file field asked: a website that starts with the CV (_CV_FIRST), unless its
    only file fields are for the letter (SFR, 26 Nov 2026: 'Joindre le CV actuel de mon espace personnel' chosen,
    'Lettre de motivation*' a file field): an application form waiting for the letter, never a CV start."""
    if job.get("_cv_done"):
        return _files_given(job)
    # each file field's own words (its label), the words near it only without one: 'Lettre de motivation*' stands beside
    # the 'Joindre un nouveau CV' choice
    files = [f.get("label") or f.get("aria") or f.get("near") or f.get("name") or "" for _, sc in scans for f in sc.get("files", [])]
    if files and all(_LETTER_FILE.search(t) and not _CV_FILE.search(t) for t in files):
        if job.get("letter_path") and (not job.get("dry_run") or job.get("dry_cv")) and not job.get("_letter_done") and \
                attach_letter(scans, job["letter_path"], note, cv_filename(job["values"]).replace("CV", "Lettre", 1)):
            job["_letter_done"] = True
        kept = any(_CV_KEPT.search(f"{f.get('label') or ''} {f.get('near') or ''}") for _, sc in scans for f in sc["fields"]
                   if f["type"] == "radio" and f.get("checked"))
        done = bool(job.get("_letter_done"))
        return {"state": "filled" if done else "nothing", "filled": ["letter"] if done else [],
                "message": "The application form is open" + (" and the CV kept in your space on this website is chosen"
                                                             if kept else "") + ". " +
                ("Your cover letter is attached: check the form and submit it." if done else
                 "Attach your cover letter (the PDF on the offer's card: write it there first) and submit.")}
    return {"state": "needs_user", "filled": [], "message": _CV_FIRST}


_SUBMIT_SMALL = 4  # a sign-in form's own submit button: a form of a few fields (email, password, a box)


def _sign_in_button(scan, memory, planned, plan):
    b = _saved_button(scan, memory, "sign_in") or (planned if plan and plan.button_role == "sign_in" else None) or \
        pick_button(scan["buttons"], _SIGNIN_BTN)
    if b:
        return b
    # 'Valider', 'Continuer'...: the submit button of the small form that holds the password
    small = [x for x in scan["buttons"] if x.get("submits") and x.get("formFields", 0) <= _SUBMIT_SMALL
             and not _SIGNUP_TXT.search(x["text"])]
    return small[0] if len(small) == 1 else None


_ERRORS = r"""() => {
  const shown = el => { const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
                        return r.width > 0 && r.height > 0 && cs.visibility !== 'hidden' && cs.display !== 'none'; };
  const out = [];
  const sel = '[role=alert], [aria-live=assertive], .error, .errors, .invalid-feedback, .field-error, .help-block, ' +
              '[class*="error" i], [class*="erreur" i], [class*="invalid" i], [id*="error" i]';
  for (const el of document.querySelectorAll(sel)) {
    if (!shown(el) || el.querySelector('input, select, textarea')) continue;
    const t = (el.innerText || '').replace(/\s+/g, ' ').trim();
    if (t && t.length > 3 && t.length < 200 && !out.includes(t)) out.push(t);
  }
  for (const el of document.querySelectorAll('[aria-invalid=true]')) {
    const d = el.getAttribute('aria-describedby'), m = d && document.getElementById(d.split(' ')[0]);
    const t = m ? (m.innerText || '').replace(/\s+/g, ' ').trim() : '';
    if (t && t.length < 200 && !out.includes(t)) out.push(t);
  }
  return out.slice(0, 6);
}"""


# the website's CV reader turned the file down (Coexya / cvcatcher, 26 Nov 2026: 'Nous n'avons pas pu traiter votre CV. Merci
# de réessayer avec un autre fichier.', only 'Réessayer' left on the page)
_CV_REFUSED = re.compile(r"[^.!\n]{0,40}(?:pas pu|impossible d[e']|unable to|could not|couldn.t|failed to)\s*(?:traiter|lire|"
                         r"analyser|read|process|parse|analy[sz]e)\s+(?:votre |le |ton |your |the )?(?:cv|curriculum|"
                         r"resume|résumé|fichier|file)\b[^.!\n]{0,40}", re.I)


def cv_refused(page) -> str:
    """The sentence where the website says it could not read the CV given to it, or ''."""
    for fr in page.frames[:6]:
        try:
            m = _CV_REFUSED.search(fr.evaluate("() => document.body ? document.body.innerText : ''") or "")
        except Exception:
            continue
        if m:
            return re.sub(r"\s+", " ", m.group(0)).strip()[:120]
    return ""


def _cv_refused_state(page) -> dict:
    return {"state": "needs_user", "filled": [], "message": f"The website could not read the CV ('{cv_refused(page)}'): try "
            "again in the window (its 'Réessayer / Retry', or another file: a PDF made from a text document reads best), "
            "then click 'Continue'."}


def page_errors(page) -> list[str]:
    """What the website says is wrong (its error messages beside the fields), from every frame: shown to the user."""
    out = []
    for fr in page.frames[:6]:
        try:
            out += [t for t in fr.evaluate(_ERRORS) if t not in out]
        except Exception:
            continue
    return out[:4]


_BY_HAND = re.compile(r"(?:^|\.)(?:myworkdayjobs\.com|myworkdaysite\.com)$")  # account forms only the user can send
# a page setting a new password (a reset link from an email): its form is the account's, never a sign-in
_RESET_PAGE = re.compile(r"password-reset|reset-?password|r[ée]initialis\w* (?:du |de votre |votre )?mot de passe|"
                         r"modifier mon mot de passe|nouveau mot de passe|new password|choose a (?:new )?password", re.I)
_REFUSED = re.compile(r"(?:mot de passe|password|identifiant|login|e-?mail).{0,60}(?:incorrect|invalide|invalid|non reconnu|n.(?:est|sont) pas valides?|"
                      r"pas [ée]t[ée] reconnu|wrong|erron[ée])|(?:incorrect|invalid|wrong).{0,30}(?:password|credentials|"
                      r"login)|impossible de se connecter|identifiants? (?:incorrects?|invalides?)", re.I)
# a sign-in page's 'forgotten password' link, and the button of the page it opens that sends the reset email
_LOST_LINK = re.compile(r"mot de passe (?:perdu|oubli[ée])|r[ée]initialiser (?:votre |mon |le )?mot de passe|oubli[ée] (?:de )?(?:votre |mon |le )?mot de passe|forgot(?:ten)? "
                        r"(?:your |my )?password|reset (?:your |my )?password|lost (?:your |my )?password|identifiants? "
                        r"(?:perdus?|oubli[ée]s?)", re.I)
_LOST_SEND = re.compile(r"recevoir|r[ée]initialis|r[ée]cup[ée]rer|retrouver|envoyer|send|reset|recover|valider|submit|"
                        r"continuer|continue|^\s*ok\s*$", re.I)
# a new-password page's own button (Sorbonne: never the 'create an account' button remembered on the website)
_RESET_BTN = re.compile(r"(?:enregistrer|modifier|changer|r[ée]initialiser|valider|d[ée]finir|save|set|reset|change|update|"
                        r"confirm)\w*\b.{0,30}(?:mot de passe|password)", re.I)
# the website says an account exists for the email typed in its account form
_EXISTS = re.compile(r"(?:compte|adresse (?:e-?mail|mail|[ée]lectronique)|e-?mail|identifiant|login)[^.]{0,50}(?:existe d[ée]j[àa]|"
                     r"d[ée]j[àa] (?:utilis|enregistr|associ|pris|existant|inscrit))|d[ée]j[àa] inscrit|already (?:exists|"
                     r"registered|in use|taken|been registered|associated)|(?:an )?account (?:already )?exists? (?:with|for) "
                     r"(?:this|that|the) e-?mail|email (?:address )?is already", re.I)
_SENDS = re.compile(r"postul|apply|candidat|submit|soumettre|envoyer|send|bewerb|transmettre", re.I)


_TRACKERS = re.compile(r"google-analytics|googletagmanager|/collect\b|doubleclick|hotjar|segment\.(?:io|com)|sentry|"
                       r"datadog|newrelic|nr-data|clarity\.ms|facebook\.com/tr|linkedin\.com/(?:px|li)|matomo|piwik|"
                       r"mixpanel|amplitude|fullstory|optimizely|/beacon|/telemetry|/analytics", re.I)


class _Sent:
    """The requests a page sends from now on (a CV given: its upload, its reading). wait(): until they are answered and the
    page has been quiet 1 s (ICM, 18 Dec 2026: its CV uploaded then read in 5 s, its next step drawn after; the app read the
    page at 4 s and stopped), 12 s at most; nothing sent still open: no wait."""

    def __init__(self, page):
        self.page, self.urls, self.open, self.posted = page, [], set(), 0
        for ev, fn in self._events():
            page.on(ev, fn)

    def _events(self):
        return (("request", self._sent), ("requestfinished", self._done), ("requestfailed", self._done))

    def _sent(self, r):
        self.urls.append(r.url)
        if r.method != "GET":  # an upload, a form sent to be read (never the page's pictures and scripts)
            self.open.add(r)
            kind = getattr(r, "resource_type", "xhr")
            if kind in ("xhr", "fetch", "document", "other") and not _TRACKERS.search(r.url or ""):
                self.posted += 1  # an analytics beacon answered at once never ends the CV's reading wait

    def _done(self, r):
        self.open.discard(r)

    def wait(self, most: int = 12000) -> int:
        if not self.open:
            return 0
        quiet = spent = 0
        while spent < most and quiet < 1000:
            self.page.wait_for_timeout(250)
            spent += 250
            quiet = 0 if self.open else quiet + 250
        return spent

    def close(self):
        for ev, fn in self._events():
            try:
                self.page.remove_listener(ev, fn)
            except Exception:
                pass


def _read_cv_wait(page, sent, most: int = 4000):
    """The moment a CV-first website takes to read the CV given: 4 s at most, as always, but over as soon as what it
    sent (the upload, the reading) was answered and the page stayed quiet 1 s; nothing sent yet, the 4 s are kept
    (a website starting its upload late)."""
    spent = quiet = 0
    while spent < most:
        page.wait_for_timeout(250)
        spent += 250
        quiet = quiet + 250 if sent.posted and not sent.open else 0
        if quiet >= 1000 and spent >= 1250:
            break
    return spent


def _cv_first(page, scans, job, note) -> bool:
    """A website that starts with the CV (Taleez, Softy, Phenom): the CV chosen for the offer, once; the website reads it.
    -> True when it was given (the page is read again)."""
    if (job.get("dry_run") and not job.get("dry_cv")) or job.get("_cv_done") or not job.get("cv_path"):
        return False
    sent = _Sent(page)
    try:
        if not attach_cv(scans, job["cv_path"], note, cv_filename(job["values"])):
            return False
        job["_cv_done"] = job["_cv_first"] = True  # (the message at the end: the CV was given, never 'attach your CV')
        if job.get("letter_path") and attach_letter(scans, job["letter_path"], note,
                                                    cv_filename(job["values"]).replace("CV", "Lettre", 1)):
            job["_letter_done"] = True  # CNRS: 'Votre CV *' and 'Votre Lettre de Motivation *', files both
        _read_cv_wait(page, sent)
        sent.wait()  # still reading it: its answer awaited
    finally:
        sent.close()
    return True


_CV_UPLOAD = re.compile(r"^\s*(?:ajouter|t[ée]l[ée]verser|t[ée]l[ée]charger|importer|upload|charger|joindre|"
                        r"ajouter (?:mon|le|un) cv|importer (?:mon|le|un) cv|upload (?:my |your )?(?:cv|r[ée]sum[ée]))\s*$", re.I)
_CV_NEXT = re.compile(r"^\s*(?:continuer|suivant|next|continue|[ée]tape suivante|passer [àa] l.[ée]tape suivante|"
                      r"next step)\s*[→›»>]?\s*$", re.I)
_SENDS_FINAL = re.compile(r"postul|envoyer|submit|soumettre|apply|candidature|transmettre|bewerb", re.I)


def _cv_step(scans, job):
    """The application's first step asks only the CV (Talentsoft: 'Enregistrer mon CV' with 'Ajouter' then 'Continuer'):
    once the CV is attached, its upload button once, then its next-step button (twice at most), so the website reads the CV
    and shows the rest of the application. Never on a page that asks the user's details, never 'Postuler' / 'Envoyer'.
    -> (frame, button, what) or None."""
    if not job.get("_cv_done") or (job.get("dry_run") and not job.get("dry_cv")):
        return None
    if any(field_kind(f) in ("first_name", "last_name", "full_name", "email", "phone") for _, sc in scans for f in sc["fields"]
           if f["type"] != "password"):  # (a job search's 'Localisation' in the header is no detail of the user's)
        return None
    for fr, sc in scans:
        btns = [b for b in sc["buttons"] if not b.get("nav") and b["tag"] != "a" and not _SENDS_FINAL.search(b["text"])]
        up = None if job.get("_cv_uploaded") else next((b for b in btns if _CV_UPLOAD.match(b["text"])), None)
        if up:
            return fr, up, "upload"
        nx = next((b for b in btns if _CV_NEXT.match(b["text"])), None)
        if nx and job.get("_cv_next", 0) < 2:
            return fr, nx, "next"
    return None


def _files_given(job) -> dict:
    """The page asks only files, and the app gave them (the CV, the letter): the user checks and submits."""
    got = ["cv"] + (["letter"] if job.get("_letter_done") else [])
    return {"state": "filled", "filled": got, "message": "Your CV" + (" and your cover letter are" if "letter" in got else
                                                                         " is") + " attached: check the form and submit it."}


def _form_submit(scan, uploads) -> dict | None:
    """An account form's own submit button whatever it says (SAP SuccessFactors: 'Postuler' on the page that makes the
    account and the candidate's profile): the one submit button of the form holding the password fields, never one of a
    form with a file field (an application being sent)."""
    subs = [b for b in scan["buttons"] if b.get("submits") and not b.get("formFile") and b.get("formFields", 0) >= 3
            and not _SIGNIN_BTN.match(b["text"]) and not re.search(r"annuler|cancel|retour|back", b["text"], re.I)
            and not _SENDS.search(b["text"])]  # never a button that sends an application, whatever the page
    return subs[0] if len(subs) == 1 and not uploads else None


def _drive(page, job, note, accounts_path, max_steps):
    seen, memories = {}, {}
    job["_route"], job["_learn"] = [], {}
    job.setdefault("_start", page.url.split("#")[0])  # the offer: where a sign-in that leads elsewhere comes back to
    asked = job.get("_asked") or ""
    if asked and not job.get("_back") and site_of(asked) == site_of(page.url) and _HOME_PATH.match(urlparse(page.url).path) \
            and not _HOME_PATH.match(urlparse(asked).path):
        # the offer's address now leads to the website's home page (Talentsoft, 26 Nov 2026: a closed offer redirects
        # there): nothing to apply to - said, never a sign-in on the home page
        return page, {"state": "gone", "message": "This offer's address now leads to the website's home page: the offer "
                      "is closed or filled."}
    tried = job.setdefault("_tried", {})  # per page address: the 'apply' buttons already pressed there
    answered, waited, steps = set(), {}, 0

    def learning(key):  # what this visit learns on the website of the page shown now
        return job["_learn"].setdefault(site_of(page.url), {}).setdefault(key, {})

    def clicked(step, b):  # this website's button for this step, remembered for the next visits
        d = learning("buttons")
        if step == "apply":
            d["apply"] = d.get("apply", []) + ([b["text"]] if b["text"] not in d.get("apply", []) else [])
        else:
            d[step] = b["text"]

    def refused(fr, sc, pg, said=()):  # the website refuses the app's password: its 'forgotten password' once, or said
        if job.pop("_creating_try", False):  # the sign-in tried for an account never made by the app: none, so make it
            job["_signed"] = False
            note("no account there with this password: making it")
            return pg, None
        held = account(site, job.get("email", ""), path=accounts_path) or {}
        set_account(site, accounts_path, state="wrong_password")
        job["_signed"] = False  # not signed in: never 'back to the offer' as if it were
        if "user" in (held.get("password_from") or ""):
            # a password the user gave (an account made by hand, 26 Nov 2026: Amundi): never a reset asked behind their
            # back, said
            return pg, {"state": "wrong_password", "errors": list(said), "message": "The website refuses the password you "
                        "gave for this account. Check it on the website (or use its 'forgotten password'), then type the "
                        "right one in the box below."}
        lost = None if job.get("_lost_asked") or job.get("dry_run") else \
            pick_button(sc["buttons"], _LOST_LINK, prefer_submit=False)
        if lost:  # a link by email then sets the app's password
            job["_lost_asked"] = job["_resetting"] = True
            note("the website refuses the password: opening its 'forgotten password'")
            clicked("lost_password", lost)
            return _click(fr, lost, pg), None
        return pg, {"state": "wrong_password", "errors": list(said), "message": "The website refuses the password the "
                    "app holds for it (it may have made its own and emailed it). Type the password from its email "
                    "in the box below, or use its 'Mot de passe perdu' and set the one shown in Settings."}

    while steps < max_steps:
        url = page.url.split("#")[0]
        site = account_site(page.url)  # the website of the page shown now (its accounts, what was learned there)
        if site_of(page.url) not in memories:
            memories[site_of(page.url)] = claude_forms.learned(site_of(page.url))
        memory = memories[site_of(page.url)]
        if url not in answered:
            answered.add(url)
            if refuse_cookies(page):
                note("cookie banner: optional cookies refused")
        scans = _still_scan(page)
        frame, scan = _main(scans)
        captcha = any(sc["captcha"] for _, sc in scans) or any(_CHECK_FRAME.search(f.url or "") and _shown(f)
                                                               for f in page.frames) or \
            any(_TEXT_CAPTCHA.search(_text(f)) for _, sc in scans for f in sc["fields"])  # SFR: 'recopier le texte ci-dessus'
        lost_form = None
        if job.get("_resetting") and not job.get("dry_run"):  # the 'forgotten password' form opened after a refused sign-in
            for fr, sc in sorted(scans, key=lambda x: not _LOST_LINK.search(f"{x[1]['title']} {x[1].get('heading', '')} "
                                                                             f"{x[1].get('body', '')[:500]}")):
                send = pick_button(sc["buttons"], _LOST_SEND)
                ids = [f for f in sc["fields"] if not f["value"] and f["type"] not in ("password", "checkbox", "radio", "file")
                       and (field_kind(f) == "email" or _USERNAME.search(_text(f)))]
                if send and ids:
                    lost_form = fr, send, ids
                    break
        if lost_form:
            fr, send, ids = lost_form
            job["_resetting"] = False
            acct = account(site, job.get("email", ""), path=accounts_path) or {}
            for f in ids:
                try:
                    _el(fr, f).fill(acct.get("email") or job.get("email", ""), timeout=3000)
                except Exception:
                    pass
            note("asking the website for a new password (its 'forgotten password' form, your account email)")
            clicked("lost_password", send)
            page = _click(fr, send, page)
            set_account(site, accounts_path, state="waiting_link")
            return page, {"state": "needs_link", "message": "The website refused the password the app holds for it, so "
                          "the app asked it for a new one: it emails you a link. Paste that link in 'Link from the "
                          "email' (the app opens it and sets the password kept in Settings), then 'Continue'."}
        if job.get("allow_terms") and not job.get("dry_run") and url not in job.setdefault("_terms_ok", []) \
                and (job.get("_created") or page_kind(scan) == "other"):
            # the website's terms to accept: after the account form (SNCF: 'J'accepte' under its CGU, in a frame), or a
            # privacy statement before it (3DS, Taleo: 'I Accept' / 'I Decline'); once a page, the user allowed it
            ok = next(((fr, x) for fr, sc in scans for x in sc["buttons"] if _TERMS_OK.search(x["text"])
                       and _TERMS_SHOWN.search(f"{sc['title']} {sc.get('heading', '')} {sc.get('body', '')[:2000]}")), None)
            if ok:
                job["_terms_ok"].append(url)
                note("the website's terms accepted (you allowed it for your accounts)")
                clicked("terms_ok", ok[1])
                page = _click(ok[0], ok[1], page)
                continue
        if job.get("_created") and not job.get("_exists_seen") and _EXISTS.search(
                " ".join(f"{sc['title']} {sc.get('heading', '')} {sc.get('body', '')[:2000]}" for _, sc in scans)
                + " " + " ".join(page_errors(page))):
            # the website knows this email already (an account made before, by the user or another visit): never a second
            # account - its sign-in with the app's password, its 'forgotten password' if refused
            job["_exists_seen"], job["_created"] = True, False
            set_account(site, accounts_path, state="exists")
            note("the website says an account exists for this email: signing in instead")
            go = next((x for _, sc in scans for x in sc["buttons"] if _SIGNIN_BTN.search(x["text"]) or
                       re.search(r"(?:se connecter|connectez.vous|sign in|log in|j.ai d[ée]j[àa] un compte|already have an "
                                 r"account)", x["text"], re.I)), None)
            if go:
                fr_go = next(fr for fr, sc in scans if go in sc["buttons"])
                page = _click(fr_go, go, page)
                continue
        if job.pop("_signing", False):
            hit = next(((fr, sc) for fr, sc in scans if any(f["type"] == "password" for f in sc["fields"])
                        and _REFUSED.search(sc.get("body", "")[:4000])), None)
            if hit:
                page, st = refused(hit[0], hit[1], page, page_errors(page))
                if st:
                    return page, st
                continue
        uploads = any(sc.get("uploads") for _, sc in scans)
        # signed in, the application opened in a frame over the offer (SNCF: a pop-up 'Vous candidatez à l'offre
        # suivante'): that frame is the page now, the offer's 'Postuler' behind it is never pressed again
        app_open = next(((fr, sc) for fr, sc in scans if job.get("_signed") and fr is not page.main_frame and _APP_OPEN.search(
            f"{sc['title']} {sc.get('heading', '')} {sc.get('body', '')[:1500]}")), None)
        if app_open:
            frame, scan = app_open
        here = tried.setdefault(url, set())
        if not app_open and not any(f["type"] != "hidden" for _, sc in scans for f in sc["fields"]) and \
                len(scan["buttons"]) <= 15 and (_GONE.search(f"{scan['title']} {scan.get('heading', '')}") or
                                                 _GONE_BODY.search(scan.get("body", ""))):
            return page, {"state": "gone", "message": "This offer's page no longer exists on the website: the offer is "
                          "probably filled or closed."}
        leave = None if app_open else _leave_step(scans)
        if leave and _button_id(leave[1]) in here:
            # pressed, and still here (stage.fr to HelloWork, 18 Dec 2026: its server answered the same page): the user's
            return page, {"state": "needs_user", "filled": [], "message": "This page sends the application on to the "
                          f"recruiter's website but did not open it for the app: press '{leave[1]['text'][:30]}' in the "
                          "window, then click 'Continue'."}
        if leave:
            here.add(_button_id(leave[1]))
            note(f"on to the recruiter's website: '{leave[1]['text'][:30]}'")
            page = _click(leave[0], leave[1], page)
            steps += 1
            continue
        kind = page_kind(scan)
        cands = [] if app_open else apply_candidates(scans, here)
        saved_apply = _saved_button(scan, memory, "apply", here)
        if kind == "other" and (cands or saved_apply):
            kind = "offer_page"  # its 'apply' button is in a frame (iCIMS), or is this website's own, learned before
        if kind == "sign_in" and cands and steps == 0:
            # an offer page with a sign-in form in its header (Talentsoft): the offer's own 'Postuler' first, the website
            # then asks to sign in inside the application and keeps the offer (signed in from the header, it shows 'Mon espace')
            kind = "offer_page"
        pressed_all = kind == "offer_page" and not cands and not (saved_apply and _button_id(saved_apply) not in here)
        way = pick_button([b for b in scan["buttons"] if _button_id(b) not in here], _EMAIL_WAY) \
            if kind == "other" or pressed_all else None  # (an offer's own 'Apply' first)
        nxt = email_first(scan, f"{page.url} {getattr(frame, 'url', '')}") if kind == "other" else None  # iCIMS: a frame
        if nxt and not way and not job.get("dry_run") and own_account_site(page.url) is False:
            have = account(site, job.get("email", ""), path=accounts_path)
            join = pick_button(scan["buttons"], _SIGNUP_TXT, prefer_submit=False) or \
                next((x for x in scan["buttons"] if x["tag"] == "a" and _SIGNUP_HREF.search(x.get("href") or "")), None)
            if join and (not have or have.get("state") == "creating"):
                # no account of the app's on this website, which offers to make one (IBM: 'Créer un IBMid'): its sign-up,
                # never its sign-in with an email it does not know (it would only ask a password or a code for nothing)
                note("no account on this website yet: opening 'create an account'")
                clicked("go_to_sign_up", join)
                job["_to_signup"] = True
                page = _click(frame, join, page)
                steps += 1
                continue
        if way or nxt:
            if job.get("dry_run") and nxt:
                return page, {"state": "dry_run", "wall": "sign_in", "message": "dry run: a sign-in page asking the email "
                              "first (no account used)"}
            if way:  # 'Sign in with email' (never with Google, Apple or LinkedIn)
                here.add(_button_id(way))
                note(f"'{way['text'][:40]}'")
                clicked("sign_in_way", way)
                page = _click(frame, way, page)
                steps += 1
                continue
            for f in scan["fields"]:
                if f["type"] not in ("checkbox", "radio") and f["tag"] != "select" and not (f["value"] or "").strip():
                    try:
                        _type(_el(frame, f), job.get("email", ""), f["tag"])
                    except Exception:
                        pass
            if fill_account(frame, {"fields": [f for f in scan["fields"] if f["type"] == "checkbox"]}, {"email": "", "password": ""},
                            job.get("allow_terms", False), roles=None)["terms_left"]:
                return page, {"state": "needs_user", "message": "Your account email is filled. Tick the website's terms box "
                              "in the window - you did not allow the app to accept terms for you - then click 'Continue'."}
            if captcha:
                return page, {"state": "needs_user", "message": "Your account email is filled. Solve the captcha in the "
                              "window (the app never does), then click 'Continue'."}
            note("account email given (this website asks it first)")
            clicked("email_first", nxt)
            page = _click(frame, nxt, page)
            steps += 1
            continue
        if kind == "other" and job.get("_signed") and not job.get("_back") and url != job["_start"] \
                and not job.get("_applied"):  # (CNRS: the page its 'Postuler' opened once signed in is the application)
            job["_back"] = True  # signed in, and the website showed its own page ('Mon espace'): back to the offer, once
            note("signed in: back to the offer")
            try:
                page.goto(job["_start"], wait_until="domcontentloaded", timeout=45000)
                settle(page)
            except Exception:
                pass
            continue
        if kind == "other" and (app_open or job.get("_applied")) and not job.get("dry_run"):
            # an application in sections to open one by one (SNCF: 'Vos informations d'identité INCOMPLET'): its identity
            # section first, filled like any form; the others are the user's (education, CV)
            sec = next((x for x in scan["buttons"] if _SECTION.search(x["text"]) and _button_id(x) not in here), None)
            if sec:
                here.add(_button_id(sec))
                note(f"opening the application's section '{sec['text'][:40]}'")
                clicked("section", sec)
                page = _click(frame, sec, page)
                steps += 1
                continue
        loading = not scan["fields"] and re.search(r"\b(?:loading|chargement)\s*(?:\.\.\.|…)|please wait|veuillez patienter",
                                                   (scan.get("heading", "") + " " + scan.get("body", ""))[:400], re.I)
        if (kind == "other" or pressed_all) and waited.get(url, 0) < (8 if loading else 3):
            # a page its scripts are still building (Workday, Ashby), or a form opening after 'Apply' (Teamtailor): a moment
            waited[url] = waited.get(url, 0) + 1
            page.wait_for_timeout(1200)
            continue
        resetting = _RESET_PAGE.search(f"{page.url} {scan['title']} {scan.get('heading', '')} {scan.get('body', '')[:300]}")
        if kind == "sign_up" and pick_button(scan["buttons"], _SIGNIN_BTN) and not resetting:
            known = account(site, job.get("email", ""), path=accounts_path)
            if known and (known.get("state") != "creating" or not (job.get("_creating_tried") or job.get("dry_run"))):
                kind = "sign_in"  # a page with both blocks (Talentsoft): the account exists (or may: made by hand), its sign-in
        if kind == "sign_up" and (uploads or any(field_kind(f) == "cover_letter" for f in scan["fields"])):
            kind = "application_form"  # an application form that also makes the account: filled, never sent
        if kind == "other" and _ACCOUNT_OK.search(f"{scan['title']} {scan.get('heading', '')} {scan.get('body', '')[:400]}"):
            if account(site, job.get("email", ""), path=accounts_path):
                set_account(site, accounts_path, state="created")
            return page, {"state": "account_ready", "message": f"Your account on {site_of(page.url)} is active. Open the "
                          "offer again ('Open and fill the application'): the app signs in with it."}
        if (job.get("_created") or job.get("_signed")) and kind not in ("email_code", "application_form") \
                and _CHECK_MAIL.search(f"{scan['title']} {scan.get('heading', '')} {scan.get('body', '')}"):
            set_account(site, accounts_path, state="waiting_link")  # 'an email has been sent', 'not activated yet'
            again = pick_button(scan["buttons"], _RESEND) if job.get("_signed") and not job.get("_resent") else None
            if again and not job.get("dry_run"):  # signed in, its email never came (Amundi): sent again, once
                job["_resent"] = True
                note("the website's confirmation email asked again")
                clicked("resend", again)
                page = _click(frame, again, page)
            return page, {"state": "needs_link", "message": "Your account is made: the website sent an email to confirm "
                          "it. Click the link in that email, then 'Continue' here."}
        roles, plan = dict(memory.get("fields") or {}), None  # the details Claude named on this website before
        if kind == "other" and len(scan["fields"]) <= 1 and len(scan["buttons"]) <= 15 and _CHECKING.search(
                f"{scan['title']} {scan.get('heading', '')} {scan.get('body', '')} {' '.join(b['text'] for b in scan['buttons'])}"):
            # a robot check (ARCEP, 26 Nov 2026: 'What code is in the image?', its one field read by a free model as an
            # application form, then 'no empty field the app knows'): said before any reading, never passed by the app
            return page, {"state": "needs_user", "message": "The website checks that a person is there (a robot check, a "
                          "code in an image): pass it in the window (the app never does), then click 'Continue'."}
        if kind == "other" and scan["fields"] + scan["buttons"]:
            plan, how = claude_forms.plan_page(job.get("ai_key", ""), site_of(page.url), page.url, scan["title"], scan["fields"],
                                               scan["buttons"], note, free=job.get("ai_free"))
            if plan:  # (kept to forget it if this visit leads nowhere)
                job.setdefault("_readings", []).append((site_of(page.url), claude_forms.signature(scan["fields"], scan["buttons"])))
                kind = plan.page_kind if plan.page_kind in ("application_form", "sign_in", "sign_up", "email_code",
                                                            "offer_page") else "other"
                if kind == "email_code" and not [f for f in scan["fields"] if f["type"] not in ("checkbox", "radio")]:
                    kind = "other"  # a reading that sees a code to type on a page without any field: not believed
                said = f"{scan['title']} {scan.get('heading', '')} {scan.get('body', '')[:1500]} " + \
                    " ".join(_text(f) for f in scan["fields"])
                if kind == "email_code" and not re.search(r"\bcode\b|v[ée]rif|\botp\b|one.time|passcode|pin\b", said, re.I):
                    kind = "other"  # (Roche: an application page read as 'type the emailed code', no code said anywhere)
                named = {x.key: x.role for x in plan.fields if x.role != "other"}
                roles.update(named)
                learning("fields").update({k: v for k, v in named.items() if v in _MEMORABLE})
                note(f"page read by {how}: {kind}")
        if kind == "sign_up" and job.get("_signed") and not resetting and page_kind(scan) != "sign_up" \
                and (account(site, job.get("email", ""), path=accounts_path) or {}).get("state") == "created":
            # signed in with the user's account, an AI reading sees an account form where the rules see none (IBM, 26 Nov
            # 2026: the page after 'Apply now', signed in): never an account made, nor filled, over the user's own
            what = re.sub(r"\s+", " ", scan.get("heading") or scan["title"] or "").strip()[:80]
            if _MFA_SETUP.search(f"{scan['title']} {scan.get('heading', '')} {scan.get('body', '')[:600]}"):
                return page, {"state": "needs_user", "message": _MFA_MSG}  # (IBM: 'Inscription à l'authentification multifacteur')
            return page, {"state": "needs_user", "message": f"Signed in with your account, {site_of(page.url)} shows a page "
                          f"the app does not know{f' ({what!r})' if what else ''}: finish it in the window (often a check "
                          "of your identity or your profile), then click 'Continue'."}
        if kind == "application_form" and plan and job.get("_next_steps") and page_kind(scan) == "other" and not uploads:
            # inside the application's own question steps, a question asked as a field read by an AI as an application
            # form (Parrot, 26 Nov 2026: 'Q 2/4 : Quelles sont vos prétentions salariales ?', its field 'Rédigez votre
            # réponse...'): the steps' own handling reads the question above the field and answers it
            kind = "other"
        job["_route"].append(kind)
        key = (page.url, claude_forms.signature(scan["fields"], scan["buttons"]))
        seen[key] = seen.get(key, 0) + 1
        if seen[key] > 2:  # the same page again and again: an action that does not go through
            said = page_errors(page)
            if kind == "sign_in" and job.get("_signed") and _REFUSED.search(" ".join(said) + " " + scan.get("body", "")[:600]):
                page, st = refused(frame, scan, page, said)
                if st:
                    return page, st
                continue
            return page, {"state": "needs_user", "message": "This page does not move on by itself (a refused sign-in, a "
                          "field the website requires): finish it in the window, then click 'Continue'."
                          + (f" The website says: {' | '.join(said)}" if said else ""), "errors": said}
        steps += 1
        planned = None
        if plan and plan.button:
            planned = next((b for b in scan["buttons"] if claude_forms.button_key(b) == plan.button), None)

        if kind == "application_form" and job.get("_to_signup") and not job.get("dry_run"):
            made = account(site, job.get("email", ""), path=accounts_path)
            if not made or made.get("state") == "creating":
                # opened from 'create an account' on a website where the app has none yet (SFR, IBM): the account form, its
                # details asked first, never an application
                kind = "sign_up"
        if kind == "application_form":
            pw = [f for f in scan["fields"] if f["type"] == "password"]
            acct = account(site, job.get("email", ""), path=accounts_path)
            if job.get("accounts_only"):  # making the accounts once: signed in, nothing filled on an offer not chosen
                if acct:
                    if acct.get("state") != "created":
                        set_account(site, accounts_path, state="created")
                    return page, {"state": "account_ready", "message": "Signed in: this website's application form opens "
                                  "with the account."}
                if pw:
                    return page, {"state": "account_at_first_application", "message": "This website makes the account "
                                  "with the first application sent (its form holds the password fields)."}
                return page, {"state": "no_account_needed", "message": "This website needs no account: its application "
                              "form opens directly."}
            values, extra = dict(job["values"]), ""
            if pw and not job.get("dry_run") and job.get("email"):
                acct = acct or account(site, job["email"], create=True, path=accounts_path)
                values["email"] = acct["email"]  # the account this form makes (or signs in with) is the app's
            filled = []
            if job.get("cv_path") and (not job.get("dry_run") or job.get("dry_cv")) and not job.get("_cv_done"):
                sent = _Sent(page)  # what the page requests once the CV is attached: a website reading it sends it to be read
                try:
                    was = _form_state(scans)
                    if attach_cv(scans, job["cv_path"], note, cv_filename(job["values"])):
                        job["_cv_done"] = True
                        filled.append("cv")
                        page.wait_for_timeout(800)
                        if sent.urls or _form_state(scans) != was or not FAST_CV:
                            # a website reading the CV (it sent it, or it locked / changed its form: BPCE, Thales) fills
                            # some fields itself: 2.5 s in all, as always. Nothing asked, nothing changed: 1.7 s saved.
                            page.wait_for_timeout(1700)
                            sent.wait()  # still reading it: its answer awaited
                        for _ in range(3):  # (ST: its own privacy terms, then Eightfold's agreement once the CV is read)
                            if not (job.get("allow_terms") and _agree_privacy_window(page, note)):
                                break
                            _after_window(page)
                        scans = _still_scan(page)
                        frame, scan = _main(scans)
                finally:
                    sent.close()
            if job.get("letter_path") and (not job.get("dry_run") or job.get("dry_cv")) and not job.get("_letter_done") \
                    and attach_letter(scans, job["letter_path"], note, cv_filename(job["values"]).replace("CV", "Lettre", 1)):
                job["_letter_done"] = True
                filled.append("letter")
            for fr, sc in scans:
                filled += fill_frame(fr, values, job.get("letter", ""), sc, roles)
            if "cv" in filled:
                filled += _refill(page, values, job.get("letter", ""), roles)
                if job.get("allow_terms") and _agree_privacy_window(page, note):  # asked late, over the form just filled:
                    _after_window(page)  # what its window kept from being filled, now (never a field already filled)
                    for fr, sc in _still_scan(page):
                        filled += fill_frame(fr, values, job.get("letter", ""), sc, roles)
            # a question drawn late; and its readings marked the fields anew: the steps below act on the page as it is now,
            # never on the marks of the reading before (Datadog, 27 Nov 2026: the consent lists then missed)
            late, scans = _late(page, values, job.get("letter", ""), roles)
            filled += late
            frame, scan = _main(scans)
            if job.get("allow_terms"):  # its required consent box (data processing, privacy policy): the user allowed it
                for fr, sc in scans:
                    radios = [f for f in sc["fields"] if f["type"] == "radio" and _AGREE.match(f.get("label") or "")
                              and _CONSENT.search(f.get("group") or "") and not _MARKETING.search(f.get("group") or "")
                              and not _NEVER_AGREE.search(f.get("group") or "")]
                    for f in radios:  # a consent asked as 'Oui, je consens' / 'Non' (STMicroelectronics)
                        if not any(g["checked"] for g in sc["fields"] if g["type"] == "radio" and g["name"] == f["name"]):
                            try:
                                _tick(_el(fr, f))
                                filled.append("consent")
                            except Exception:
                                pass
                    for f in sc["fields"]:
                        if f.get("role") == "combobox" and not (f["value"] or "").strip() and \
                                _COMBO_CONSENT.search(f"{f.get('label') or ''} {f.get('aria') or ''}") and \
                                not _MARKETING.search(f"{f.get('label') or ''} {f.get('aria') or ''}") and \
                                not _NEVER_AGREE.search(f"{f.get('label') or ''} {f.get('aria') or ''}") and \
                                _combo(fr, _el(fr, f), _consent_choice):
                            filled.append("consent")
                    for f in sc["fields"]:  # a consent asked as a plain list ('AI Policy for Application': Yes / No)
                        said = f"{f.get('label') or ''} {f.get('aria') or ''}"
                        if f["tag"] == "select" and f.get("required") and len(f.get("options") or []) > 1 and \
                                (f["chosenIndex"] <= 0 or _PLACEHOLDER.search(_fold(f["chosen"]))) and \
                                _COMBO_CONSENT.search(said) and not _MARKETING.search(said) and not _NEVER_AGREE.search(said):
                            i = _consent_choice(f["options"][1:])
                            if i:
                                try:
                                    _el(fr, f).select_option(index=i, timeout=3000)
                                    filled.append("consent")
                                except Exception:
                                    pass
                    boxes = {"fields": [f for f in sc["fields"] if f["type"] == "checkbox"]}
                    if boxes["fields"] and "terms" in fill_account(fr, boxes, {"email": "", "password": ""}, True, roles)["done"]:
                        filled.append("consent")
            drafted = _draft_open_questions(page, scans, job, note) if job.get("ai_draft") else []
            if drafted:
                filled.append("ai_draft")
                extra += (f" {len(drafted)} open question(s) got an AI draft from your CV - read and correct them before "
                          "sending: " + " | ".join(q[:60] for q in drafted) + ".")
            if pw and not job.get("dry_run") and acct:
                if "password" in fill_account(frame, scan, acct, False, roles)["done"]:  # its terms box: the user's
                    extra = (" The form also makes your account on this website: the password made for it is filled in "
                             "(kept in Settings).")
            elif acct and acct.get("state") != "created":
                set_account(site, accounts_path, state="created")
            # (and its 'Continuer' once 'Ajouter' was pressed: Dassault Aviation, Mitsubishi Electric, Lynred, 18 Dec 2026,
            # the page after 'Ajouter' holding a degree list was taken for the application and the app stopped there)
            step = _cv_step(scans, job) if "cv" in filled or (job.get("_cv_uploaded") and not job.get("_cv_next")) else None
            if step:
                # the CV given at a CV step read as the application by a free model (Dassault Aviation on Talentsoft, 18 Dec
                # 2026, signed in: its 'Ajouter' never pressed, the rest of the application never shown): its own steps
                fr, b, what = step
                if what == "upload":
                    job["_cv_uploaded"] = True
                else:
                    job["_cv_next"] = job.get("_cv_next", 0) + 1
                note(f"CV step: '{b['text'][:30]}'")
                seen.clear()
                page = _click(fr, b, page)
                continue
            if filled:
                todo = ("your CV and cover letter are attached: check them and submit" if "letter" in filled else
                        "your CV is attached: check them, add your letter if the form takes one, and submit") if "cv" in filled \
                    else ("your CV was given at the website's CV step: check them, add your letter if the form takes one, "
                          "and submit") if job.get("_cv_uploaded") or job.get("_cv_next") or job.get("_cv_first") \
                    else "check them, attach your CV and letter, and submit"
                return page, {"state": "filled", "filled": sorted(set(filled)), "message": f"{len(set(filled))} kind(s) of "
                              f"field filled: {todo}." + extra}
            if uploads and _cv_first(page, scans, job, note):
                continue
            if uploads:
                step = _cv_step(scans, job)
                if step:  # the CV step's own buttons: the website reads the CV, then shows the application
                    fr, b, what = step
                    if what == "upload":
                        job["_cv_uploaded"] = True
                    else:
                        job["_cv_next"] = job.get("_cv_next", 0) + 1
                    note(f"CV step: '{b['text'][:30]}'")
                    seen.clear()  # its own steps: the same page, moving on
                    page = _click(fr, b, page)
                    continue
                return page, _files_asked(scans, job, note)
            return page, {"state": "nothing", "filled": [], "message": "The application form is open; it had no empty field "
                          "the app knows. Fill it in the window." + extra}

        if kind == "offer_page" and plan and page_kind(scan) == "other" and not cands and not uploads \
                and not (saved_apply and _button_id(saved_apply) not in here) \
                and not (planned and _button_id(planned) not in here and not _sends_form(planned)
                         and not _NOT_APPLY.search(planned.get("text") or "") and not _other_offer(planned)):
            # an AI reading says 'offer page' where nothing opens an application: the page's own steps instead (Parrot, 26 Nov
            # 2026, signed in: 'Q 1/3 : A partir de quand êtes vous disponible ?' read as an offer page by a free model; the
            # app stopped at 'the application did not open' where, without the reading, it answers and goes on)
            kind = "other"
        if kind == "offer_page" and sum(1 for _, sc in scans for f in sc["fields"] if field_kind(f) in _IDENTITY
                                        and f["type"] not in ("checkbox", "radio") and (f["value"] or "").strip()) >= 2:
            # the user's details already in this page's fields: an application form, whatever a reading said; its
            # 'Postuler' would send it - never pressed
            return page, {"state": "filled", "filled": [], "message": "The application form is open and filled: check it, "
                          "attach what is missing, and submit."}
        if kind == "offer_page":
            # an AI's or a remembered choice passes the same rules as the app's own: never a button that sends a form
            # nor one the rules know never opens an application (Coexya, 26 Nov 2026: the CV read, its form not shown yet,
            # an AI reading chose 'Créer une alerte'; a job alert, a share, a sign-in with LinkedIn, a spontaneous application)
            pick = next(((frame, b) for b in (saved_apply, planned) if b and _button_id(b) not in here
                         and not _sends_form(b) and not _NOT_APPLY.search(b.get("text") or "") and not _other_offer(b)),
                        None) or \
                (cands[0] if cands else None)
            if pick is None:
                if uploads and _cv_first(page, scans, job, note):
                    continue
                if uploads:
                    step = _cv_step(scans, job)
                    if step:  # the CV step's own buttons: the website reads the CV, then shows the application
                        fr, b, what = step
                        if what == "upload":
                            job["_cv_uploaded"] = True
                        else:
                            job["_cv_next"] = job.get("_cv_next", 0) + 1
                        note(f"CV step: '{b['text'][:30]}'")
                        seen.clear()  # its own steps: the same page, moving on
                        page = _click(fr, b, page)
                        continue
                    return page, _files_asked(scans, job, note)
                if cv_refused(page):
                    return page, _cv_refused_state(page)
                mail = by_email(scans, (job.get("email", ""), job["values"].get("email", "")))
                if mail:
                    return page, {"state": "by_email", "mail": mail, "message": f"This offer is applied to by email: write to "
                                  f"{mail} with your CV and cover letter."}
                try:  # its 'Postuler' showed where to apply: a job board where the user has their own account
                    board = apply_elsewhere(page)
                except Exception:
                    board = None
                if board:
                    return page, {"state": "no_form", "filled": [], "message": _elsewhere_msg(board)}
                return page, {"state": "needs_user", "message": "The app pressed this page's 'Postuler / Apply' and the "
                              "application did not open: open it in the window, then click 'Continue'."}
            fr, b = pick
            here.add(_button_id(b))
            note(f"'{b['text'][:40]}'")
            clicked("apply", b)
            job["_applied"] = bool(job.get("_signed"))  # pressed once signed in: what opens is the application
            page = _click(fr, b, page)
            continue

        if kind in ("sign_in", "sign_up") and own_account_site(page.url):
            return page, {"state": "needs_user", "message": f"{site_of(page.url)} asks you to sign in: use your own account "
                          "there in the window (the app never makes one, nor signs in, on a job board or a social "
                          "network), then click 'Continue'."}

        if kind == "sign_in":
            acct = account(site, job.get("email", ""), path=accounts_path)
            if job.get("dry_run"):  # a test on a real website: never signs in, never creates an account
                return page, {"state": "dry_run", "wall": "sign_in", "message": "dry run: a sign-in page (no account used)"}
            if acct and acct.get("state") == "creating":
                if job.get("_creating_tried") or job.get("dry_run"):
                    acct = None  # its form was never sent by the app, and its sign-in was refused: no account yet
                else:
                    # its form was never sent by the app, but the user may have made the account by hand with this
                    # password (Workday): a sign-in first, the account form only if it is refused
                    job["_creating_tried"] = job["_creating_try"] = True
            if acct:
                fill_account(frame, scan, acct, job.get("allow_terms", False), roles)
                b = _sign_in_button(scan, memory, planned, plan)
                nxt_step = None if b or not job.get("_created") or job.get("_acct_steps", 0) >= 3 else \
                    pick_button([x for x in scan["buttons"] if x["tag"] != "a"], _CV_NEXT)
                if nxt_step:  # an account made in steps (IBM: 'Définir le mot de passe' 2/3): its next step, never a sign-in
                    job["_acct_steps"] = job.get("_acct_steps", 0) + 1
                    note(f"account form, next step: '{nxt_step['text'][:30]}'")
                    clicked("account_next", nxt_step)
                    page = _click(frame, nxt_step, page)
                    continue
                if not b:
                    return page, {"state": "needs_user", "message": "Your sign-in details are filled: click the website's "
                                  "sign-in button in the window, then 'Continue'."}
                note("signing in with the account created on this website")
                clicked("sign_in", b)
                job["_signed"] = job["_signing"] = True
                tried.clear()  # signed in, the offer's 'Postuler' leads further now (CNRS): it may be pressed again
                page = _click(frame, b, page)
                continue
            b = _saved_button(scan, memory, "go_to_sign_up") or \
                (planned if plan and plan.button_role == "go_to_sign_up" else None) or \
                pick_button(scan["buttons"], _SIGNUP_TXT, prefer_submit=False) or \
                next((x for x in scan["buttons"] if x["tag"] == "a" and _SIGNUP_HREF.search(x.get("href") or "")), None) or \
                (pick_button(scan["buttons"], _SELF_FILL, prefer_submit=False)
                 if _SIGNUP_TXT.search(f"{scan.get('heading', '')} {scan.get('body', '')}") else None)
            asks_email = any(not (f["value"] or "").strip() and f["type"] not in ("password", "checkbox", "radio", "file")
                             and (field_kind(f) == "email" or _USERNAME.search(_text(f))) for f in scan["fields"])
            lost = None if b or asks_email or job.get("_lost_asked") or job.get("dry_run") else \
                pick_button(scan["buttons"], _LOST_LINK, prefer_submit=False)
            if lost:  # (only when the email is already given: the page asks its password, not who is signing in)
                # the website knows the email already (iCIMS: 'Saisissez votre mot de passe' for it, no 'create' link) and
                # the app holds no password there: its reset sets the app's password through the emailed link
                account(site, job.get("email", ""), create=True, path=accounts_path)
                job["_lost_asked"] = job["_resetting"] = True
                note("the website knows this email but the app has no password there: asking it for a new one")
                clicked("lost_password", lost)
                page = _click(frame, lost, page)
                continue
            if not b:
                return page, {"state": "needs_user", "message": "This website asks you to sign in and the app found no "
                              "'create an account' link: create it in the window, then click 'Continue'."}
            note("no account on this website yet: opening 'create an account'")
            clicked("go_to_sign_up", b)
            job["_to_signup"] = True
            page = _click(frame, b, page)
            continue

        if kind == "sign_up":
            if job.get("dry_run"):
                return page, {"state": "dry_run", "wall": "sign_up", "message": "dry run: an account form (not created)"}
            if job.get("_created"):  # pressed once already: a second press makes the website refuse ('création bloquée')
                set_account(site, accounts_path, state="waiting_link")
                return page, {"state": "needs_link", "message": "Your account form is sent (once). The website emails you "
                              "a link, a code or your login: use it (a code or a password goes in the box here), then "
                              "click 'Continue'."}
            acct = account(site, job.get("email", ""), create=True, path=accounts_path)
            for fr, sc in ([] if resetting else scans):  # a new-password page takes the password only
                fill_frame(fr, {**job["values"], "email": acct["email"]}, "", sc, roles)
            r = fill_account(frame, scan, acct, job.get("allow_terms", False), roles, reset=bool(resetting))
            if r["security"]:
                set_account(site, accounts_path, **r["security"])  # kept with the password: needed if the website asks
            if r["terms_left"]:
                return page, {"state": "needs_user", "message": "The account form is filled (password made for this "
                              "website, kept in Settings). Tick the website's terms box in the window - you did not allow "
                              "the app to accept terms for you - then click 'Continue'."}
            if captcha:
                return page, {"state": "needs_user", "message": "The account form is filled. Solve the captcha in the "
                              "window (the app never does), then click 'Continue'."}
            tl = pick_button(scan["buttons"], _TERMS_LINK, prefer_submit=False) if job.get("allow_terms") else None
            if tl and not job.get("_terms_read"):  # read and accepted once, as the user allowed for their accounts
                job["_terms_read"] = True
                note("the website's privacy statement opened and accepted (you allowed terms)")
                page = _click(frame, tl, page)
                for fr2, sc2 in _still_scan(page):
                    ok = pick_button(sc2["buttons"], _TERMS_OK)
                    if ok:
                        page = _click(fr2, ok, page)
                        break
                continue
            b = (pick_button(scan["buttons"], _RESET_BTN) if resetting else None) or \
                _saved_button(scan, memory, "create_account") or \
                (planned if plan and plan.button_role in ("create_account", "continue") else None) or \
                pick_button(scan["buttons"], _CREATE_BTN) or \
                pick_button([x for x in scan["buttons"] if x["tag"] != "a"], _SIGNUP_TXT) or _form_submit(scan, uploads)
            if not b and any(x.get("submits") and _SENDS.search(x["text"]) for x in scan["buttons"]):
                # its only button sends an application (SAP SuccessFactors): the account comes with the first application
                if job.get("accounts_only"):
                    return page, {"state": "account_at_first_application", "message": "This website makes the account "
                                  "with the first application sent (its form asks the CV): filled, never sent."}
                cv = bool(job.get("cv_path") and not job.get("dry_run") and attach_cv(scans, job["cv_path"], note,
                                                                                    cv_filename(job["values"])))
                return page, {"state": "filled", "filled": ["cv"] if cv else [], "message": "The application form is filled, "
                              "with the account part (password made for this website, kept in Settings). "
                              + ("Your CV is attached: check, " if cv else "Attach your CV, ") + "add your letter if you wish "
                              "and send it: the website makes your account then."}
            if not b:
                return page, {"state": "needs_user", "message": "The account form is filled: click the website's button "
                              "that creates the account, then 'Continue'."}
            if _BY_HAND.search(site_of(page.url)):
                # 19 Nov 2026: Workday takes no 'Create Account' from a window a program drives (nothing is sent, even with
                # a real mouse click): its robot check, never got around. The user makes it, with this password.
                return page, {"state": "needs_user", "message": "The account form is filled (the password made for this "
                              "website is in Settings). Press its 'Create Account' yourself. If nothing happens, this website "
                              "takes accounts only from your own browser: create it there with the same email and password, "
                              "then 'Continue' here (the app signs in)."}
            if job.get("never_create"):  # a check on real websites: never an account made, only said
                return page, {"state": "would_create", "message": f"would create an account here ('{b['text'][:40]}')"}
            note(f"creating the account (password made for this website alone): '{b['text'][:40]}'")
            clicked("create_account", b)
            job["_created"] = True
            set_account(site, accounts_path, state="sent")  # its form is sent: from now on the website knows it
            page = _click(frame, b, page)
            continue

        if kind == "email_code":
            set_account(site, accounts_path, state="waiting_code")
            code = (job.get("code") or "").strip()
            if not code:
                return page, {"state": "needs_code", "message": "The website sent a code to your email: type it below "
                              "(or in the window), then send it."}
            job["code"] = ""  # used once
            fs = [f for f in scan["fields"] if roles.get(claude_forms.field_key(f)) == "email_code"] or code_fields(scan["fields"])
            try:
                _el(frame, fs[0]).fill(code, timeout=3000)
            except Exception:
                return page, {"state": "needs_code", "message": "The code field could not be filled: type the code in the "
                              "window, then click 'Continue'."}
            b = _saved_button(scan, memory, "submit_code") or \
                (planned if plan and plan.button_role in ("submit_code", "continue") else None) or \
                pick_button(scan["buttons"], _VERIFY_BTN)
            if b:
                clicked("submit_code", b)
                page = _click(frame, b, page)
            set_account(site, accounts_path, state="created")
            continue

        said = f"{scan['title']} {scan.get('heading', '')}"
        if _GONE.search(said) or (len(scan["fields"]) <= 6 and len(scan["buttons"]) <= 15 and _GONE_BODY.search(scan.get("body", ""))):
            return page, {"state": "gone", "message": "This offer's page no longer exists on the website: the offer is "
                          "probably filled or closed."}
        if _MFA_SETUP.search(said):
            return page, {"state": "needs_user", "message": _MFA_MSG}
        small = len(scan["fields"]) <= 1 and len(scan["buttons"]) <= 15  # a check or a block page holds little
        if captcha:
            return page, {"state": "needs_user", "message": "Solve the captcha in the window (the app never does), then "
                          "click 'Continue'."}
        if _CHECKING.search(said) or (small and _CHECKING.search(f"{scan.get('body', '')} {' '.join(b['text'] for b in scan['buttons'])}")):
            return page, {"state": "needs_user", "message": "The website checks that a person is there (a robot check, a "
                          "code in an image): pass it in the window (the app never does), then click 'Continue'."}
        if job.get("_created") and _CHECK_MAIL.search(f"{said} {scan.get('body', '')}"):
            set_account(site, accounts_path, state="waiting_link")
            return page, {"state": "needs_link", "message": "Your account is made: the website sent an email to confirm it. "
                          "Click the link in that email, then 'Continue' here."}
        if re.search(r"[?&](?:returnurl|redirect(?:url|_uri)?|next)=", page.url, re.I) and not job.get("_to_sign_in"):
            go = pick_button(scan["buttons"], _SIGNIN_BTN, prefer_submit=False)
            if go:  # CNRS: 'Candidater' unsigned gives its own 403 page with a return address: it means 'sign in first'
                job["_to_sign_in"] = True
                note("this website asks to sign in first")
                page = _click(frame, go, page)
                continue
        if _BLOCKED.search(said) or (small and _BLOCKED.search(scan.get("body", ""))):
            return page, {"state": "blocked", "message": "This website turned the app's window away (it takes it for a robot); "
                          "the app never gets around that. Open the offer in your own browser ('Open the offer')."}
        if uploads and _cv_first(page, scans, job, note):
            continue
        if uploads:
            step = _cv_step(scans, job)
            if step:  # the CV step's own buttons: the website reads the CV, then shows the application
                fr, b, what = step
                if what == "upload":
                    job["_cv_uploaded"] = True
                else:
                    job["_cv_next"] = job.get("_cv_next", 0) + 1
                note(f"CV step: '{b['text'][:30]}'")
                seen.clear()  # its own steps: the same page, moving on
                page = _click(fr, b, page)
                continue
            return page, _files_asked(scans, job, note)
        mail = by_email(scans, (job.get("email", ""), job["values"].get("email", "")))
        if mail:
            return page, {"state": "by_email", "mail": mail, "message": f"This offer is applied to by email: write to {mail} "
                          "with your CV and cover letter."}
        if job.get("_created"):  # the account form was just sent and this page says nothing known: the email decides
            return page, {"state": "needs_link", "message": "Your account form is sent. If the website emails you a link or "
                          "a code, use it (a code goes in the box here), then click 'Continue'."}
        if job.get("_next_steps") and job.get("_next_steps", 0) < 8 and \
                any(f["type"] not in ("hidden", "checkbox", "radio", "file") for _, sc in scans for f in sc["fields"]):
            # inside the application's own steps (the app pressed their 'Suivant'): a question asked as a field (Parrot
            # Q 2/3 'Quelles sont vos prétentions salariales ?'): filled with the user's answer, the next step only when
            # nothing required is left empty; otherwise the question is shown to the user
            kinds = []
            for fr, sc in scans:
                blank = [f for f in sc["fields"] if f["type"] not in ("hidden", "checkbox", "radio", "file")
                         and not (f["value"] or "").strip() and field_kind(f) is None]
                try:  # a question written above its field ('Rédigez votre réponse...' says nothing): read as its label
                    asked = fr.evaluate(_QUESTION_ABOVE, [f["id"] for f in blank]) if blank else []
                except Exception:
                    asked = []
                for f, q in zip(blank, asked):
                    if q:
                        f["label"] = f"{f.get('label') or ''} {q}".strip()
                kinds += fill_frame(fr, job["values"], job.get("letter", ""), sc, roles)
            page.wait_for_timeout(400)
            after = _still_scan(page)
            left = [f for _, sc in after for f in sc["fields"] if f["type"] not in ("hidden", "checkbox", "radio", "file")
                    and not (f["value"] or "").strip() and (f.get("required") or re.search(r"\*", _text(f)))]
            nxt = _intro_step([(fr, {**sc, "fields": []}) for fr, sc in after]) if kinds and not left else None
            if nxt:
                job["_next_steps"] += 1
                note(f"step answered ({', '.join(sorted(set(kinds)))}): '{nxt[1]['text'][:30]}'")
                seen.clear()
                page = _click(nxt[0], nxt[1], page)
                continue
            ask = re.sub(r"\s+", " ", _text(left[0]) if left else (scan.get("heading") or scan["title"]))
            return page, {"state": "filled" if kinds else "needs_user", "filled": sorted(set(kinds)),
                          "message": ("Filled what the app knows on this step" if kinds else "This step asks a question the app "
                                      "has no answer for") + f" ({ask[:120]}): answer the rest in the window, then click "
                          "'Continue'."}
        got, unknown = answer_choices(page, job["values"], note) if job.get("_next_steps", 0) < 8 else (0, [])
        if unknown:  # a question the app has no answer for: the user's
            return page, {"state": "needs_user", "filled": ["questions"] if got else [], "message": "This step asks: "
                          + " | ".join(unknown[:3]) + ". Answer it in the window, then click 'Continue'."}
        nxt = _intro_step(scans) if job.get("_next_steps", 0) < 8 and (got or _no_control(page)) else None
        if nxt:  # Parrot (26 Nov 2026), signed in: 1 'Découvrez l'entreprise' (a video), 2 one question a screen, 'Suivant'
            job["_next_steps"] = job.get("_next_steps", 0) + 1
            fr, b = nxt
            note(f"next step: '{b['text'][:30]}'" if got else f"a step without any field: '{b['text'][:30]}'")
            seen.clear()  # the same address, the next step
            page.wait_for_timeout(500)
            page = _click(fr, b, page)
            continue
        break
    if cv_refused(page):
        return page, _cv_refused_state(page)
    for site_sig in job.get("_readings") or []:  # the AI readings of this visit led nowhere: read again next time
        try:
            claude_forms.forget_plan(*site_sig)
        except OSError:
            pass
    try:
        board = apply_elsewhere(page)
    except Exception:
        board = None
    if board:
        return page, {"state": "no_form", "filled": [], "message": _elsewhere_msg(board)}
    return page, {"state": "no_form", "filled": [], "message": "No application form found on this page: open it in the window "
                  "(sign in, click 'Postuler / Apply'), then click 'Continue'."}


# --------------------------------------------------------------------------- the window
_HIDDEN = os.environ.get("JOBFINDER_APPLY_HIDDEN") == "1"  # tests of the whole app only: the window is not shown


def can_open_window() -> tuple[bool, str]:
    """A visible window needs a screen: not on a server or in Docker."""
    if _HIDDEN:
        return True, ""
    if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False, ("No screen here: the application window opens only when the app runs on your own computer "
                       "(not on a server or in Docker). Use 'Open the offer' instead.")
    return True, ""


def _open_failed(err: str) -> str:
    """Why an offer's page could not be opened, in the user's words."""
    if "Download is starting" in err:
        return ("This offer is a document (a PDF), not a web page: there is no form to fill. Read it ('Open the offer') "
                "and apply as it says (often by email).")
    if "ERR_INTERNET_DISCONNECTED" in err or "ERR_NETWORK_CHANGED" in err or "ERR_NETWORK_IO_SUSPENDED" in err:
        # the computer's own connection (27 Nov 2026: the mobile hotspot dropped for a while), never the website's fault
        return "Your computer is not connected to the internet (or its connection just changed): check it, then try again."
    if "ERR_NAME_NOT_RESOLVED" in err or "ERR_CONNECTION" in err or "ERR_ADDRESS" in err:
        return "This offer's website cannot be reached (it may be gone, or offline for a while)."
    if "ERR_CERT" in err or "SSL" in err:
        return ("This website's security certificate is invalid or expired, so the window does not open it (your details "
                "are never typed into a website that cannot prove who it is).")
    if "Timeout" in err:
        return "This offer's page did not load in time: try again in a moment."
    return f"This offer's page could not be opened: {err.splitlines()[0][:160]}"


# The app's browser (the user's request, 26 Nov 2026: 'the auto-filling in the same browser as the app'): ONE Chromium with
# the app's profile, its control port open on this computer only; the app's own pages are its first tab, every 'fill' a tab
# beside it. Started by 'python -m jobfinder.launch', or by the first 'fill'.
CDP_PORT = int(os.environ.get("JOBFINDER_BROWSER_PORT", "9333"))
APP_URL = os.environ.get("JOBFINDER_APP_URL", "http://localhost:8501")


def _cdp_up(port=None) -> bool:
    import urllib.request
    port = port or CDP_PORT
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1.5) as r:
            return r.status == 200
    except Exception:
        return False


def start_app_browser(executable: str, url: str = "", profile_dir=PROFILE_DIR, port=None, extra_args=()) -> bool:
    """The app's browser started (its window shows `url`: the app), unless it runs already. -> True once it answers.
    extra_args: tests ('--headless=new')."""
    port = port or CDP_PORT
    if _cdp_up(port):
        return True
    import subprocess
    Path(profile_dir).mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen([executable, f"--user-data-dir={profile_dir}", f"--remote-debugging-port={port}",
                      "--remote-debugging-address=127.0.0.1", "--no-first-run", "--no-default-browser-check",
                      "--start-maximized",
                      # an application filled in a tab the user left (the app's tab, the offer before it) keeps its
                      # timers and its speed: the flags Playwright gives its own browsers
                      "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
                      "--disable-backgrounding-occluded-windows", *extra_args] + ([url] if url else []),
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:  # the app's stop closes it (stop_app_browser)
        (Path(profile_dir) / APP_BROWSER_PID).write_text(f"{proc.pid} {port}")
    except OSError:
        pass
    for _ in range(60):
        if _cdp_up(port):
            return True
        time.sleep(0.25)
    return False


APP_BROWSER_PID = "jobfinder-app-browser.pid"  # in its profile folder: its process id and control port


def stop_app_browser(profile_dir=PROFILE_DIR, grace: float = 5.0) -> bool:
    """The app's browser closed with the app (the user's request, 26 Dec 2026: the app stopped, every process stops): the
    one start_app_browser started, found by its process id and checked by its command line (a process id taken since by
    another program is never touched), asked to close (SIGTERM: no 'restore pages' next time), killed after 'grace'
    seconds. Linux only (/proc). -> True when it was running."""
    import signal
    f = Path(profile_dir) / APP_BROWSER_PID
    try:
        pid, port = (int(x) for x in f.read_text().split()[:2])
    except (OSError, ValueError):
        return False
    f.unlink(missing_ok=True)

    def running():
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
            return stat[stat.rindex(")") + 2] != "Z"
        except (OSError, ValueError, IndexError):
            return False
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace")
    except OSError:
        return False
    if f"--remote-debugging-port={port}" not in cmdline or f"--user-data-dir={profile_dir}" not in cmdline \
            or not running():
        return False
    try:
        os.killpg(pid, signal.SIGTERM)  # its own session (start_new_session): the browser and its helpers
    except OSError:
        return False
    end = time.time() + grace
    while time.time() < end and running():
        time.sleep(0.1)
    if running():
        try:
            os.killpg(pid, signal.SIGKILL)
        except OSError:
            pass
    return True


MIN_FREE_MB = int(os.environ.get("JOBFINDER_MIN_FREE_MB", "500"))  # below it, the next offer waits for memory
BUSY_STATES = ("queued", "opening", "working")  # an offer waiting in the queue or being filled


def free_memory_mb():
    """The memory this computer can still give, in MB (MemAvailable), None where it is unknown (not Linux)."""
    try:
        with open("/proc/meminfo", encoding="ascii") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


class ApplyWindow:
    """One browser window for applications, owned by one worker thread. status[uid]: what happened to each offer, in the
    order the offers were asked. Shown (not in tests): the app's own browser, shared with the app's pages
    (start_app_browser), each offer in a window of its own, opened behind the user's (_own_window).

    A queue (the user's request, 28 Nov 2026: ask the next offer while the first one fills, to go quickly): 'Open and
    fill' returns at once; the offers are filled one after the other in the order asked; each one's short message is
    written by the AI in the background (`prepare`) while the offers before it fill; the user's own actions (Continue, a
    code, a link) go before the offers still waiting; a new offer waits while the computer is short of memory (every
    offer keeps its window open for the user to check and submit)."""

    def __init__(self, profile_dir=PROFILE_DIR, headless=False, accounts_path=None):  # headless, accounts_path: tests
        self.profile_dir, self.headless, self.status = str(profile_dir), headless, {}
        self.accounts_path, self.browser, self.browser_args = accounts_path, None, ()  # browser_args: tests
        self.lock, self.thread, self.pages = threading.Lock(), None, {}
        self.todo, self.wake = deque(), threading.Condition()  # what the worker has still to do, in order
        self.current, self.done, self.short_of_memory, self._anyway, self._prep = None, [], None, False, None

    def _set(self, uid, **kw):
        with self.lock:
            self.status[uid] = {**self.status.get(uid, {}), **kw}

    def listing(self) -> list:
        """[(uid, its status)], in the order the offers were asked: the app's list of the applications."""
        with self.lock:
            return [(u, dict(x)) for u, x in self.status.items()]

    def waiting(self, uid) -> bool:
        """The offer waits in the queue or is being filled now."""
        with self.wake:
            return self.current == uid or any(it[0] == "open" and it[1] == uid for it in self.todo)

    def open(self, uid, url, job: dict, prepare=None) -> bool:
        """The offer opened in a new tab and filled, after the offers asked before it. prepare: () -> what the job still
        needs ({'letter', 'letter_note'}: its short message, written by the AI), started now in the background.
        -> False when the offer already waits in the queue or is being filled (nothing more is done)."""
        with self.wake:
            if self.waiting(uid):
                return False
            fut = self._prepare(prepare)
            with self.lock:  # asked again: a fresh status at the end of the list (its message kept until rewritten)
                keep = {k: v for k, v in self.status.pop(uid, {}).items() if k in ("letter", "letter_note")}
                self.status[uid] = {**keep, "state": "queued", "message": "In the queue…", "filled": []}
            self.todo.append(("open", uid, url, job, fut))
            self._number()
            self.wake.notify_all()
        self._start()
        return True

    def open_link(self, uid, link: str, job: dict):
        """A link from the website's email (activate the account, set its password), pasted by the user: opened in the
        offer's tab, where the app goes on (a password page gets the password made for the website)."""
        self._set(uid, state="working", message="Opening the link from the email in the window" + self._after())
        self._put(("link", uid, link, job, None))

    def resume(self, uid, job: dict):
        """'Continue' after the user acted in the window (signed in, solved a captcha, ticked a box, next step)."""
        with self.wake:
            if any(it[0] == "open" and it[1] == uid for it in self.todo):
                return  # not opened yet: nothing to go on from
        self._set(uid, state="working", message="Going on from the page shown in the window" + self._after())
        self._put(("resume", uid, None, job, None))

    def cancel(self, uid) -> bool:
        """An offer still waiting taken out of the queue (its message, when written, is kept for the next time)."""
        with self.wake:
            it = next((it for it in self.todo if it[0] == "open" and it[1] == uid), None)
            if it is None:
                return False
            self.todo.remove(it)
            with self.lock:
                self.status.pop(uid, None)
            self._number()
            return True

    def forget(self, uid) -> bool:
        """A finished offer taken off the list; its window stays open. Never one waiting or being filled."""
        with self.wake:
            if self.current == uid or any(it[1] == uid for it in self.todo):
                return False
            with self.lock:
                return self.status.pop(uid, None) is not None

    def open_anyway(self):
        """The user's choice: the next offer opens although the computer is short of memory."""
        with self.wake:
            self._anyway = True
            self.wake.notify_all()

    def close(self, wait=10.0):
        """The window's own browser closed and its worker ended (tests: each test's window used to stay open until the
        end of the run, about 1 GB for 25 tests). The app's shared browser is only disconnected, never closed."""
        if self.thread is not None and self.thread.is_alive():
            with self.wake:
                self.todo.appendleft(("close", None, None, None, None))
                self.wake.notify_all()
            self.thread.join(wait)
        if self._prep is not None:
            self._prep.shutdown(wait=False, cancel_futures=True)
            self._prep = None

    def _after(self) -> str:
        return "…" if self.current is None else " (right after the offer being filled now)…"

    def _prepare(self, prepare):
        """prepare() started in the background (2 at a time): the messages of the offers asked are written while the
        offers before them fill."""
        if prepare is None:
            return None
        if self._prep is None:
            from concurrent.futures import ThreadPoolExecutor
            self._prep = ThreadPoolExecutor(max_workers=2, thread_name_prefix="apply-prepare")
        fut = self._prep.submit(prepare)
        fut.add_done_callback(lambda _f: self._renumber())
        return fut

    def _renumber(self):
        with self.wake:
            self._number()
            self.wake.notify_all()

    def _put(self, item):
        """A user's action: before the offers still waiting, after the user's actions asked before it."""
        with self.wake:
            i = next((k for k, it in enumerate(self.todo) if it[0] == "open"), len(self.todo))
            self.todo.insert(i, item)
            self._number()
            self.wake.notify_all()
        self._start()

    def _number(self):
        """Each waiting offer's message: how many applications are before it, its message being written or ready, the
        memory it waits for. Called with self.wake held."""
        ahead = 1 if self.current is not None and self.current in self.status else 0
        for it in self.todo:
            if it[0] != "open":
                continue
            writing = it[4] is not None and not it[4].done()
            if ahead:
                msg = (f"In the queue: {ahead} application{'s' if ahead > 1 else ''} before it, filled one after the other"
                       + ("; its message is being written meanwhile." if writing else
                          "; its message is ready." if it[4] is not None else "."))
            elif self.short_of_memory is not None:
                msg = (f"Next, waiting for memory: the computer has {self.short_of_memory} MB free. Submit or close the "
                       "windows of the applications you finished; it opens by itself then (or 'Open it anyway').")
            else:
                msg = "Next: opening the offer in the application window…"
            with self.lock:
                if self.status.get(it[1], {}).get("state") == "queued":
                    self.status[it[1]]["message"] = msg
            ahead += 1

    def _tabs_open(self) -> int:
        """The applications' tabs still open (the worker's thread only: the pages belong to it)."""
        n = 0
        for p in list(self.pages.values()):
            try:
                n += not p.is_closed()
            except Exception:
                pass
        return n

    def _next(self):
        """The next thing to do (the worker's thread): the user's actions first, then the first offer waiting; a new
        offer waits while the computer is short of memory and other applications' tabs are open (each takes 100-400 MB:
        the user's 7.5 GB computer crashed once with several browsers)."""
        with self.wake:
            while True:
                act = next((it for it in self.todo if it[0] != "open"), None)
                if act is not None:
                    self.todo.remove(act)
                    self.current = act[1]
                    self._number()
                    return act
                if self.todo:
                    free = free_memory_mb()
                    if free is not None and free < MIN_FREE_MB and not self._anyway and self._tabs_open():
                        if self.short_of_memory is None:
                            LOG.info("application window: %s MB free, the next offer waits", free)
                        self.short_of_memory = free
                        self._number()
                        self.wake.wait(3)
                        continue
                    self.short_of_memory, self._anyway = None, False
                    it = self.todo.popleft()
                    self.current = it[1]
                    self._number()
                    return it
                self.current = None
                self.wake.wait()

    def _letter(self, uid, job, fut):
        """What was prepared in the background since the offer was asked (its short message; the CV made for it and its
        cover letter PDF when the app makes them): waited for here, its page already open, and kept with the offer's
        status (the app shows it, a resume uses it). A CV or letter prepared replaces the job's."""
        if fut is None:
            return job
        if not fut.done():
            self._set(uid, state="working", message="The offer is open; writing its short message and making its CV…")
        try:
            extra = fut.result(timeout=240) or {}
        except Exception as e:
            extra = {"letter": "", "letter_note": f"no message written: {str(e)[:150] or type(e).__name__}"}
        self._set(uid, letter=extra.get("letter", ""), letter_note=extra.get("letter_note", ""))
        ready = {k: extra[k] for k in ("cv_path", "letter_path") if extra.get(k) and Path(extra[k]).exists()}
        return {**job, "letter": extra.get("letter", ""), **ready}

    def _start(self):
        if self.thread is None or not self.thread.is_alive():
            self.thread = threading.Thread(target=self._run, daemon=True, name="apply-window")
            self.thread.start()

    def _page(self, pw, ctx):
        """-> (context, a tab for a new offer). The user may have closed the window: it is opened again."""
        for _ in range(2):
            try:
                if ctx is None:
                    Path(self.profile_dir).mkdir(parents=True, exist_ok=True)
                    self.pages = {}
                    if self.headless:  # tests: a hidden window of its own
                        ctx = pw.chromium.launch_persistent_context(self.profile_dir, headless=True, viewport=None)
                        return ctx, (ctx.pages[0] if ctx.pages else ctx.new_page())  # its first, blank tab
                    # the app's browser: the one the app itself is shown in, started now (with the app) when it is not
                    self._disconnect()
                    if not start_app_browser(pw.chromium.executable_path, APP_URL, self.profile_dir, extra_args=self.browser_args):
                        raise RuntimeError("the app's browser did not start")
                    self.browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{CDP_PORT}")
                    ctx = self.browser.contexts[0] if self.browser.contexts else self.browser.new_context()
                return ctx, (self._own_window(ctx) if self.browser is not None else ctx.new_page())
            except Exception:
                try:
                    if self.headless:
                        ctx.close()
                except Exception:
                    pass
                self._disconnect()  # the app's browser: only the connection, never its window (the app's tab is there)
                ctx = None
        raise RuntimeError("the application window could not be opened")

    def _own_window(self, ctx):
        """A new offer's page in a browser window of its own, opened behind the user's (the user's request, 28 Nov 2026:
        quick whatever the user looks at). Measured that day on the user's computer (GNOME, Wayland): a window behind the
        app's, or minimized, fills at full speed, with or without the speed flags; a tab opened in the background is never
        drawn and its clicks wait forever (without the flags), and a tab opened in front takes the app's place in its
        window. -> the page; a tab, as before, when the browser refuses."""
        try:
            cdp = self.browser.new_browser_cdp_session()
            try:
                with ctx.expect_page(lambda p: p.url in ("", "about:blank"), timeout=15000) as info:
                    cdp.send("Target.createTarget", {"url": "about:blank", "newWindow": True, "background": True})
                return info.value
            finally:
                cdp.detach()
        except Exception as e:
            LOG.info("application window: no window of its own (%s), a tab instead", str(e)[:120])
            return ctx.new_page()

    def _disconnect(self):
        b, self.browser = getattr(self, "browser", None), None
        try:
            if b is not None:
                b.close()  # a browser connected to (CDP): disconnects; the browser and its tabs stay open
        except Exception:
            pass

    def _run(self):
        from playwright.sync_api import sync_playwright
        with sync_playwright() as pw:
            ctx = None
            while True:
                kind, uid, url, job, fut = self._next()
                if kind == "close":
                    try:
                        if self.headless and ctx is not None:
                            ctx.close()
                    except Exception:
                        pass
                    self._disconnect()
                    self.pages = {}
                    return
                try:
                    http = None
                    if kind == "open":
                        self._set(uid, state="opening", message="Opening the offer in the application window…")
                        ctx, page = self._page(pw, ctx)
                        try:
                            resp = page.goto(url, wait_until="domcontentloaded", timeout=45000)
                            http = resp.status if resp else None
                        except Exception as e:
                            mail = document_contact(url) if "Download is starting" in str(e) else ""
                            if mail:  # a document asking to apply by email: the email made ready, like an offer's page
                                self._set(uid, state="by_email", mail=mail, filled=[], site=site_of(url), message=(
                                    f"This offer is a document (a PDF) asking to apply by email: write to {mail} (read in "
                                    "the document) with your CV and cover letter."))
                                continue
                            self._set(uid, state="no_form", filled=[], message=_open_failed(str(e)), site=site_of(url))
                            continue
                        settle(page, idle=10000)
                        job = self._letter(uid, job, fut)  # written meanwhile: the page loaded while the AI wrote it
                    elif kind == "link":
                        page = self.pages.get(uid)
                        if page is None or page.is_closed():
                            ctx, page = self._page(pw, ctx)
                        try:
                            page.goto(url, wait_until="domcontentloaded", timeout=45000)
                        except Exception as e:
                            self._set(uid, state="error", message=_open_failed(str(e)))
                            continue
                        settle(page, idle=8000)
                        job = {**job, "_back": True}  # signed in afterwards: never sent back to the link (used once)
                    else:
                        page = self.pages.get(uid)
                        if page is None or page.is_closed():
                            self._set(uid, state="error", message="The application window was closed: click 'Open and fill' again.")
                            continue
                    notes = []
                    if kind == "resume" and job.get("remember", True):
                        # 'Continue': the user answered on this page; the questions no rule knows keep their answers
                        try:
                            kept = remember_answers(page, site_of(page.url))
                            if kept:
                                notes.append(f"{kept} answer(s) of yours remembered for the next websites")
                        except Exception:
                            pass
                    if kind == "open":
                        job = {**job, "_asked": url}  # the offer's own address (a closed one redirects to the home page)
                    page, status = drive(page, job, notes.append, self.accounts_path)
                    if status.get("state") in ("filled", "nothing"):
                        try:  # the required questions still empty: named, so the user sees what is left to do
                            left = still_to_answer(page)
                        except Exception:
                            left = []
                        if left:
                            status = {**status, "left": left, "message": status.get("message", "") + f" Still to answer "
                                      f"({len(left)}): " + " | ".join(left[:6]) + (" …" if len(left) > 6 else "") + "."}
                    if http in (404, 410) and status.get("state") in ("no_form", "needs_user") and not status.get("filled"):
                        # the offer's page answered 'not found' and nothing opened (Eleven Labs on Welcome Kit, 27 Nov 2026:
                        # the page still drawn, with its 'POSTULER' doing nothing): the offer is closed
                        status = {"state": "gone", "message": f"This offer's page answers 'not found' (HTTP {http}): the "
                                  "offer is probably filled or closed."}
                    elif (http or 0) >= 500 and status.get("state") == "no_form" and not status.get("filled"):
                        # the website itself failing (Positive Thinking's iCIMS, 18 Dec 2026: '504 Gateway Timeout' on every
                        # page), never 'no form found'; a robot check (Cloudflare answers 503 too) stays 'needs you'
                        status = {"state": "no_form", "message": f"The website is not working right now (HTTP {http}, an "
                                  "error on its side): try this offer again later."}
                    self.pages[uid] = page
                    if kind != "open" or not any(it[0] == "open" for it in list(self.todo)):
                        page.bring_to_front()  # not when the next offer opens now: its own tab comes to the front
                    self._set(uid, **{"filled": [], **status, "steps": notes[-8:]})
                except Exception as e:
                    ctx = None if "closed" in str(e).lower() or "target" in str(e).lower() else ctx
                    self._set(uid, state="error", message=f"The window could not do it: {str(e)[:160]}")
                finally:
                    with self.wake:
                        self.current = None
                        self.done = (self.done + [(kind, uid)])[-50:]
                        self._number()


WINDOW = ApplyWindow(headless=_HIDDEN)


# --------------------------------------------------------------------------- the form's cover-letter box
MAX_LINES, LINE_CHARS = 5, 220  # the form's cover-letter box: 5 lines at most (the user's rule), each a readable line


def message_path(uid: str):
    """Where the short message written for an offer is kept (written once, reused at every 'Open and fill')."""
    return DATA_DIR / "letters" / f"{re.sub(r'[^A-Za-z0-9_-]', '_', uid)}_form.txt"


def _one_line(text: str, limit=LINE_CHARS) -> str:
    """One sentence on one line, cut at a word (with '…') when the AI wrote a longer one."""
    t = re.sub(r"\s+", " ", text or "").strip()
    return t if len(t) <= limit else t[:limit - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def form_message(applicant: dict, lines: list[str]) -> str:
    """The text pasted into an application form's cover-letter box: the greeting, at most 3 sentences, the signature with
    the name; never more than MAX_LINES lines, whatever the AI returned."""
    name = applicant.get("name") or " ".join(x for x in (applicant.get("first_name"), applicant.get("last_name")) if x)
    body = [_one_line(x) for x in lines if (x or "").strip()][:MAX_LINES - 2]
    from .cvlib import offer_language
    if body and offer_language("", " ".join(body)) == "EN":  # written in English (an English offer, the English CV)
        return "\n".join(["Dear Hiring Manager,", *body, f"Kind regards, {name}".strip().rstrip(",")])
    return "\n".join(["Madame, Monsieur,", *body, f"Cordialement, {name}".strip().rstrip(",")])


def clamp_lines(text: str, n=MAX_LINES) -> str:
    """Any text, kept to its first n non-empty lines (each cut to a readable length)."""
    return "\n".join([_one_line(x) for x in (text or "").splitlines() if x.strip()][:n])
