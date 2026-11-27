"""Job Radar - daily job collector for Raja's search (runs in GitHub Actions, no laptop needed).

What it does (all free, no Claude usage):
  1. Searches the Bundesagentur fuer Arbeit job board API (bundesAPI/jobsuche-api, v6) and Indeed
     (via python-jobspy) for the target keywords, last WINDOW_DAYS days, Germany only.
  2. Drops what Raja never wants: senior/lead roles, Werkstudent/Praktikum/Ausbildung, finance/
     controlling, sales, developers/technicians, staffing agencies that hide the employer, Austria.
  3. Fetches the full job description (free) and flags blockers in code: German C1+/native,
     5+ years, people leadership.
  4. Ranks with a cheap keyword score against his profile and writes the best candidates to
     out/latest.json (+ a dated copy). The Daily Job Digest (Claude) only scores this short list.
  5. Watch-list: every company in watchlist.txt is checked for ANY new relevant posting (Network
     Radar idea: companies where he knows someone).

Usage:  python collect.py [--days 5] [--max 40] [--no-indeed] [--offline FIXTURE_DIR]
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import re
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
STATE = HERE / "state" / "seen.json"
WATCHLIST = HERE / "watchlist.txt"

WINDOW_DAYS = 5
MAX_CANDIDATES = 50
DESC_CHARS = 4500          # description budget per candidate after smart trimming (requirements are always kept)
BA_MAX_PAGES = 3           # page 2-3 are fetched only when a keyword has more than 100 hits
# health thresholds: below these the run is marked unhealthy (see out/health.json)
MIN_BA_ROWS = 800
MIN_INDEED_ROWS = 40
MIN_CANDIDATES = 15

BA_BASE = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service"
BA_SEARCH = ["pc/v6/jobs", "pc/v4/app/jobs", "pc/v4/jobs"]
BA_DETAILS = ["pc/v4/jobdetails", "pc/v6/jobdetails", "pc/v3/jobdetails"]
HEADERS = {"X-API-Key": "jobboerse-jobsuche", "User-Agent": "Mozilla/5.0 (JobRadar; personal job search)"}

BA_KEYWORDS = [
    # process management / BPM
    "Business Process Analyst", "Process Analyst", "Prozessanalyst", "Prozessmanager", "Process Manager",
    "Projekt- und Prozessmanager", "Referent Prozessmanagement", "Geschäftsprozessmanagement",
    "Prozessberater", "Business Process Consultant", "Process Owner", "Organisation und Prozesse",
    "Operational Excellence", "Process Excellence", "Lean Management",
    # BPM / mining tools from the profile
    "Process Mining", "Celonis", "Signavio", "BPMN",
    # business analysis / requirements
    "Business Analyst", "Junior Business Analyst", "IT Business Analyst", "Anforderungsmanagement",
    "Requirements Engineer",
    # ERP (Dynamics NAV / Business Central background)
    "ERP Berater", "Inhouse Consultant ERP", "ERP Key User", "Business Central", "Microsoft Dynamics",
    # automation / AI / digitalisation
    "Prozessautomatisierung", "Prozessdigitalisierung", "Digitalisierungsmanager", "Power Automate",
    "Copilot", "KI Prozesse", "Digital Transformation",
    # entry routes: graduate / trainee programmes and junior analyst roles
    "Junior Consultant Prozess", "Junior Consultant Digitalisierung", "Junior Consultant",
    "Trainee Prozessmanagement", "Trainee Digitalisierung", "IT Trainee", "Trainee IT", "Traineeprogramm",
    "Graduate Program", "Graduate Programme", "Graduate Trainee", "Management Trainee", "Einstiegsprogramm",
    "Junior Analyst", "Junior Process Analyst", "Junior Data Analyst", "Junior Operations Analyst",
    "Junior IT Analyst", "Junior Projektmanager Digitalisierung", "Berufseinsteiger Business Analyst",
]
INDEED_KEYWORDS = ["Business Process Analyst", "Prozessmanager", "Junior Business Analyst", "IT Business Analyst",
                   "Process Mining", "Signavio", "ERP Inhouse Consultant", "Prozessautomatisierung",
                   "Power Automate", "Prozessberater", "Graduate Program", "IT Trainee", "Junior Analyst"]

# ---------------------------------------------------------------- filters
TITLE_DROP = re.compile(
    r"\b(senior|sr\.|lead|head of|principal|director|direktor|leiter|leitung|teamlead|vice president|vp)\b"
    r"|werkstudent|working student|praktik|\bintern\b|internship|ausbildung|azubi|duales?\s*\w*stud|dual student"
    r"|steuerfach|\bsoc analyst|security analyst|cyber ?security|penetration|ic design|halbleiter"
    r"|abschlussarbeit|masterarbeit|bachelorarbeit|initiativbewerbung|minijob|aushilfe"
    r"|fachinformatiker|controller|controlling|accountant|buchhalt|bilanz|steuerberat|tax\b|wirtschaftsprüf"
    r"|\bsales\b|vertrieb|account manager|key account|außendienst|kundenberater"
    r"|entwickler|developer|software engineer|data engineer|devops|programmier"
    r"|elektroniker|mechatroniker|monteur|techniker|konstrukteur|schweißer|fahrer|lager|pflege|arzt|erzieher"
    r"|kreditanaly|credit analy|financial analy|finanzanaly|risk analy|investment|portfolio|treasury|wertpapier"
    r"|scientist|professor|lehrer|promotion|doktorand|phd|rechtsanwalt|anwält|jurist|(?<!wirtschafts)ingenieur"
    r"|manufacturing engineer|ohne berufserfahrung durchstarten|umschulung|weiterbildung zum",
    re.I)
AGENCY = re.compile(
    r"randstad|ferchau|brunel|dekra arbeit|orizon|herrmann|job meets life|hays|amadeus fire|tempton|adecco"
    r"|manpower|trenkwalder|next level experts|matching engineering|gulp|robert half|michael page|persona service"
    r"|piening|arwa|trialon|allbecon|expertplace|experis|akkodis|jobmade|actief|personaldienst|zeitarbeit"
    r"|personalvermittlung|personal und s|hcm advice|specific-group|it-talents|sthree|computer futures|progressive"
    r"|personalservice|personal service|arbeitnehmerüberlassung|hr-management|personalberatung|staffing|recruiting"
    r"|itera campus|interstaff|armon\b|jobs? ?gmbh"
    r"|talentpartner|talent partner|personalmanagement|power people|hyrup|expertum|ekkiden|westhouse|solcom"
    r"|etengo|questax|wematch|jobleads|top itservices|bindan|i\.k\. hofmann|dis ag|kelly services|avantgarde experts"
    r"|personalpartner|people consult|headhunt|executive search|vermittlung|constaff|\byer\b|gi group|tempus|aristo|dis ag",
    re.I)
# core process/BA/ERP titles get the full title bonus; broader matches (AI, data, trainee ...) a smaller one
CORE_TITLE = re.compile(
    r"prozess|process|bpm|business analy|business-analy|signavio|celonis|process mining|\berp\b|business central"
    r"|dynamics|operational excellence|inhouse consult|junior consult|organisation|anforderung|requirements"
    r"|key.?user|power automate|power platform|copilot|automatisierung|automation|graduate program|management trainee"
    r"|(\bit\b|digital|prozess|process|consult|inhouse|system)[\w\s&/-]{0,25}trainee"
    r"|trainee[\w\s&/-]{0,30}(\bit\b|digital|prozess|process|consult|inhouse|system|organisation|transformation)", re.I)
# titles that keep slipping through the broad keywords but do not fit his profile
OFF_TITLE = re.compile(
    r"engineer|\barchitekt(?:in|:in|\*in)?\b|azure|databricks|\baws\b|snowflake|cloud|devops|admin|netzwerk|network"
    r"|\bbau\w*(?:projekt|leit|ing)|\bbauprojekt|immobilie|real estate|facility|medizin|klinik|\blabor|chemie|produktionsplan|einkäufer|buyer"
    r"|marketing|social media|hr business partner|recruiter|personalreferent|payroll|\blohn|\bsteuer(?!ung)|audit|revision"
    r"|abap|\bbasis\b|sap (?:fi|co|sd|mm|pp|ewm|hcm|qm|pm|tm)\b|s/4hana (?:fi|co|sd|mm)", re.I)
# domains named in his honesty guardrails (no experience): kept, but ranked lower and labelled
DOMAIN_GAP = re.compile(
    r"\bbank|sparkasse|volksbank|finanz informatik|versicher|insurance|krankenkasse|\bbkk\b|\baok\b|kredit|credit"
    r"|zahlungsverkehr|meldewesen|einlagen|passivgeschäft|firmenkunden|provinzial|\br\+v\b|huk-coburg|allianz|\baxa\b"
    r"|debeka|signal iduna|\bergo\b|pharma|apotheke|einzelhandel|retail|filial", re.I)
TARGET_TITLE = re.compile(
    r"prozess|process|bpm|business analy|business-analy|signavio|celonis|mining|erp|business central|dynamics"
    r"|operational excellence|opex|lean|digitali|automati|\bki\b|\bai\b|inhouse consult|junior consult"
    r"|trainee|organisation|requirements|anforderung|transformation|systemprozess|process owner|key.?user"
    r"|power automate|power platform|copilot|low.?code|operations analyst|business operations"
    r"|graduate|einstiegsprogramm|traineeprogramm|junior[\w\s/&()-]{0,25}analy|data analy|it analy|management trainee",
    re.I)
PROFILE_TERMS = {
    "BPMN": r"bpmn", "Signavio": r"signavio", "Celonis": r"celonis", "Process Mining": r"process mining|prozess-?mining",
    "Prozessmanagement": r"prozessmanagement|process management|geschäftsprozess", "Prozessoptimierung":
    r"prozessoptimierung|process improvement|process excellence|operational excellence|lean",
    "Prozessmodellierung": r"prozessmodell|process model|process mapping|ist-prozess|soll-prozess|as-is|to-be",
    "ERP": r"\berp\b", "SAP": r"\bsap\b", "Business Central/NAV": r"business central|navision|dynamics",
    "SQL": r"\bsql\b", "Python": r"python", "Excel": r"excel", "KI/AI": r"\bki\b|\bai\b|künstliche intelligenz|genai|llm|copilot",
    "Automatisierung": r"automatisier|automation|rpa|power automate", "Workshops": r"workshop",
    "Stakeholder": r"stakeholder|fachbereich", "Anforderungsanalyse": r"anforderung|requirements",
    "Schulung/Training": r"schulung|training|key.?user", "Digitalisierung": r"digitalisierung|digital transformation",
}
JUNIOR = re.compile(r"junior|trainee|berufseinsteiger|berufseinstieg|direkteinstieg|absolvent|graduate|einstiegsprogramm"
                    r"|erste berufserfahrung|erste praktische erfahrung|first (professional|work) experience|young professional"
                    r"|entry.level|0\s*[-–]\s*2 jahre|1\s*[-–]\s*2 jahre|bis zu 2 jahre|career starter", re.I)
# German level asked in the JD. c1 = verhandlungssicher / C1-C2 / native; very_good = sehr gut / fließend / fluent
GERMAN_C1_RX = re.compile(
    r"verhandlungssicher\w*[^.\n]{0,40}deutsch|deutsch\w*[^.\n]{0,40}verhandlungssicher|muttersprach|native german"
    r"|german[^.\n]{0,30}\b(c1|c2|native|mother tongue|business fluent)\b|business.fluent german"
    r"|deutsch\w*[^.\n]{0,40}\b(c1|c2)\b|\b(c1|c2)[^.\n]{0,25}deutsch|deutsch als muttersprache"
    r"|exzellente deutsch|perfekte deutsch|deutsch auf muttersprachl", re.I)
GERMAN_VERY_GOOD_RX = re.compile(
    r"(sehr gut|ausgezeichnet|hervorragend|exzellent|stilsicher|fließend)\w*[^.\n]{0,40}deutsch"
    r"|deutsch\w*[^.\n]{0,40}(sehr gut|fließend|stilsicher)|fluent (in )?german|german[^.\n]{0,25}fluent"
    r"|fluency in german|excellent (command of )?german|very good german|strong german", re.I)
GERMAN_GOOD_RX = re.compile(r"gute deutsch|deutsch\w*[^.\n]{0,30}\bb[12]\b|good (command of )?german|german[^.\n]{0,20}\bb[12]\b", re.I)
ENGLISH_OK = re.compile(r"english (is|as) (our|the) (working|company|corporate|main) language|working language[^.]{0,20}english"
                        r"|arbeitssprache[^.]{0,20}englisch|unternehmenssprache[^.]{0,20}englisch|no german (required|needed)"
                        r"|german (is |would be )?(a plus|nice to have|an advantage|beneficial)|deutsch(kenntnisse)? (sind |ist )?(von vorteil|wünschenswert|ein plus)", re.I)
NUMBER_WORDS = {"ein": 1, "eine": 1, "einem": 1, "einer": 1, "zwei": 2, "drei": 3, "vier": 4, "fünf": 5, "sechs": 6,
                "sieben": 7, "acht": 8, "neun": 9, "zehn": 10, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
                "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
# "3 Jahre Berufserfahrung", "2-3 years of experience", "mindestens drei Jahre ... Erfahrung" (needs an experience word
# nearby, so "seit 50 Jahren am Markt" does not count)
YEARS = re.compile(r"\b(\d{1,2}|" + "|".join(NUMBER_WORDS) + r")\s*(?:[-–]\s*\d{1,2}\s*)?\+?\s*(?:jahre|jahren|years?)\b"
                   r"(?=[^.\n]{0,60}(erfahrung|experience|praxis|tätigkeit|berufs|in der|im bereich|in a|in an|as a))", re.I)
MULTI_YEAR = re.compile(r"mehrjährig\w*\s+(berufs|praxis|projekt|fach)?erfahrung|mehrjährig\w*[^.\n]{0,30}erfahrung"
                        r"|several years|multiple years|mehrere jahre[^.\n]{0,30}erfahrung", re.I)
LONG_YEAR = re.compile(r"langjährig\w*[^.\n]{0,30}erfahrung|extensive experience|many years|umfangreiche berufserfahrung", re.I)
LEADERSHIP = re.compile(r"personalverantwortung|disziplinarisch\w*[^.\n]{0,20}führung|führungserfahrung|führungsverantwortung"
                        r"|teamleitung|teamleiter|team lead|people management|personnel responsibility|managing a team"
                        r"|lead(ing)? a team of|führung (eines|von|des) (teams|mitarbeit)|leitung (eines|des) teams", re.I)
SECTION_REQ = re.compile(r"ihr profil|dein profil|ihre qualifikation|deine qualifikation|anforderung|voraussetzung"
                         r"|das bringst du mit|das bringen sie mit|was (du|sie) mitbring|was wir erwarten|wen wir suchen|profil"
                         r"|your profile|requirements|qualifications|what you bring|who you are|what we expect|what you need"
                         r"|skills|kenntnisse und fähigkeiten|must.have", re.I)
SECTION_TASK = re.compile(r"aufgaben|tätigkeit|das erwartet|was (dich|sie) erwartet|deine rolle|ihre rolle|your role"
                          r"|responsibilit|what you will do|what you.ll do|your tasks|the job|die stelle|position", re.I)
SECTION_DROP = re.compile(r"wir bieten|was wir bieten|unser angebot|benefits|what we offer|deine vorteile|ihre vorteile"
                          r"|das bieten wir|warum wir|why us|perks|über uns|das unternehmen|about us|wer wir sind|standort"
                          r"|unternehmensprofil|diversity|chancengleich", re.I)
SECTION_CONTACT = re.compile(r"kontakt|ansprechpartner|bewerbung|how to apply|contact|interesse geweckt", re.I)
NRW = re.compile(r"aachen|köln|cologne|düsseldorf|bonn|essen|dortmund|bochum|duisburg|münster|wuppertal"
                 r"|mönchengladbach|neuss|krefeld|bielefeld|paderborn|leverkusen|gelsenkirchen|siegen|mülheim"
                 r"|oberhausen|hagen|hamm|herne|solingen|remscheid|ratingen|meerbusch|hilden|langenfeld|iserlohn"
                 r"|lüdenscheid|gütersloh|minden|herford|lübbecke|nordrhein|north rhine", re.I)


def norm(s: str) -> str:
    s = (s or "").lower()
    s = re.sub(r"\((?:[mwdfx]\s*[/|,]?\s*)+\)|\(all genders?\)|\(gn\)|\*in\b|:in\b", " ", s)
    s = re.sub(r"\b(gmbh|ag|se|kg|kgaa|co|mbh|e\.v\.|group|holding|deutschland|germany|international)\b", " ", s)
    s = re.sub(r"[^a-z0-9äöüß]+", " ", s)
    return " ".join(s.split())


def key_of(company: str, title: str) -> str:
    return norm(company)[:30] + "|" + norm(title)[:50]


# ---------------------------------------------------------------- HTTP
class Http:
    """Thin wrapper so tests can replay fixtures instead of calling the internet."""
    def __init__(self, offline: Path | None = None):
        self.offline = offline
        if not offline:
            import requests
            self.s = requests.Session()
            self.s.headers.update(HEADERS)

    def get_json(self, url: str, params: dict | None = None):
        if self.offline:
            name = "ba_details.json" if "jobdetails" in url else "ba_search.json"
            p = self.offline / name
            if not p.exists():
                raise RuntimeError(f"offline fixture missing: {name}")
            return json.loads(p.read_text(encoding="utf-8"))
        for attempt in range(3):
            r = self.s.get(url, params=params, timeout=30)
            if r.status_code in (429, 502, 503):
                time.sleep(3 * (attempt + 1))
                continue
            r.raise_for_status()
            return r.json()
        r.raise_for_status()


# ---------------------------------------------------------------- Bundesagentur
def ba_search(http: Http, path_box: dict, was: str = "", arbeitgeber: str = "", days: int = WINDOW_DAYS,
              size: int = 100) -> tuple[int, list[dict]]:
    params = {"angebotsart": 1, "veroeffentlichtseit": days, "size": size, "page": 1}
    if was:
        params["was"] = was
    if arbeitgeber:
        params["arbeitgeber"] = arbeitgeber
    last = None
    for path in ([path_box["p"]] if path_box.get("p") else BA_SEARCH):
        try:
            d = http.get_json(f"{BA_BASE}/{path}", params)
        except Exception as e:          # try the next API version
            last = e
            continue
        path_box["p"] = path
        total = int(d.get("maxErgebnisse") or 0)
        items = _ba_items(d)
        page = 1
        # more than one page of hits: fetch up to BA_MAX_PAGES so fresh postings are not cut off
        while total > len(items) and len(items) >= size * page and page < BA_MAX_PAGES and not path_box.get("offline"):
            page += 1
            try:
                more = _ba_items(http.get_json(f"{BA_BASE}/{path}", {**params, "page": page}))
            except Exception:
                break
            if not more:
                break
            items += more
        return total, [ba_row(j) for j in items]
    raise RuntimeError(f"Bundesagentur API not reachable: {last}")


def _ba_items(d: dict) -> list[dict]:
    return list(d.get("ergebnisliste") or d.get("stellenangebote") or next(
        (v for v in d.values() if isinstance(v, list) and v and isinstance(v[0], dict)), []))


def ba_row(j: dict) -> dict:
    ref = j.get("referenznummer") or j.get("refnr") or ""
    locs = j.get("stellenlokationen") or []
    adr = (locs[0].get("adresse") if locs and isinstance(locs[0], dict) else None) or j.get("arbeitsort") or {}
    vz = j.get("veroeffentlichungszeitraum")
    return {
        "source": "arbeitsagentur", "refnr": ref,
        "title": j.get("stellenangebotsTitel") or j.get("titel") or j.get("beruf", ""),
        "company": j.get("firma") or j.get("arbeitgeber", ""),
        "location": adr.get("ort", ""), "country": (adr.get("land") or "DEUTSCHLAND").upper(),
        "posted": ((vz.get("von") if isinstance(vz, dict) else "") or j.get("aktuelleVeroeffentlichungsdatum") or "")[:10],
        "first_posted": (j.get("datumErsteVeroeffentlichung") or "")[:10],
        "homeoffice": bool(j.get("homeofficemoeglich")), "contract": j.get("vertragsdauer", ""),
        "fulltime": j.get("arbeitszeitVollzeit", True),
        "url": f"https://www.arbeitsagentur.de/jobsuche/jobdetail/{ref}",
        "apply_url": j.get("externeUrl", ""), "description": "",
    }


def ba_description(http: Http, refnr: str) -> tuple[str, str]:
    enc = base64.b64encode(refnr.encode()).decode()
    for path in BA_DETAILS:
        try:
            d = http.get_json(f"{BA_BASE}/{path}/{enc}")
        except Exception:
            continue
        txt = (d.get("stellenangebotsBeschreibung") or d.get("stellenbeschreibung")
               or d.get("stellenangebotsbeschreibung") or "")
        if not txt:   # fall back to the longest text field
            txt = max((v for v in d.values() if isinstance(v, str)), key=len, default="")
        ext = d.get("externeUrl") or d.get("allianzpartnerUrl") or ""
        if txt:
            return re.sub(r"\s+\n", "\n", txt).strip(), ext
    return "", ""


# ---------------------------------------------------------------- Indeed (JobSpy)
def indeed_search(term: str, days: int, per: int = 30) -> list[dict]:
    from jobspy import scrape_jobs
    df = scrape_jobs(site_name=["indeed"], search_term=term, location="Germany", results_wanted=per,
                     hours_old=days * 24, country_indeed="Germany", verbose=0)
    rows = []
    for _, j in df.iterrows():
        desc = j.get("description")
        rows.append({
            "source": "indeed", "refnr": str(j.get("id") or ""), "title": str(j.get("title") or ""),
            "company": str(j.get("company") or ""), "location": str(j.get("location") or ""), "country": "DEUTSCHLAND",
            "posted": str(j.get("date_posted") or "")[:10], "first_posted": "", "homeoffice": bool(j.get("is_remote")),
            "contract": "", "fulltime": True, "url": str(j.get("job_url") or ""),
            "apply_url": str(j.get("job_url_direct") or "") if str(j.get("job_url_direct") or "") != "nan" else "",
            "description": desc if isinstance(desc, str) else "",
        })
    return rows


# ---------------------------------------------------------------- description trimming
HEADING = re.compile(r"^\s*(?:#{1,4}\s*|\*\*|__)?([^\n]{2,70}?)(?:\*\*|__)?\s*:?\s*$")


def _is_heading(line: str, nxt: str) -> bool:
    t = line.strip()
    if not t or len(t) > 70 or t.startswith(("*", "-", "•", "·")) and not t.startswith("**"):
        return False
    if t.startswith(("#", "**", "__")) or t.endswith(":"):
        return True
    if len(t) <= 60 and not t.endswith((".", ",", ";")) and (
            SECTION_REQ.search(t) or SECTION_TASK.search(t) or SECTION_DROP.search(t) or SECTION_CONTACT.search(t)):
        return True                                            # plain-text heading such as "Ihre Aufgaben"
    return bool(re.match(r"^[-=]{3,}\s*$", nxt or ""))          # setext underline


def _kind(heading: str) -> str:
    h = heading.lower()
    if SECTION_DROP.search(h):
        return "drop"
    if SECTION_REQ.search(h):
        return "req"
    if SECTION_TASK.search(h):
        return "task"
    if SECTION_CONTACT.search(h):
        return "contact"
    return "other"


def split_sections(text: str) -> list[tuple[str, str]]:
    lines = text.splitlines()
    out, kind, buf = [], "intro", []
    i = 0
    while i < len(lines):
        ln = lines[i]
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if re.match(r"^[-=]{3,}\s*$", ln.strip()):
            i += 1
            continue
        if _is_heading(ln, nxt):
            if buf:
                out.append((kind, "\n".join(buf).strip()))
            kind, buf = _kind(ln), [ln.strip()]
        else:
            buf.append(ln)
        i += 1
    if buf:
        out.append((kind, "\n".join(buf).strip()))
    return [(k, t) for k, t in out if t]


def trim_description(text: str, limit: int = DESC_CHARS) -> tuple[str, bool]:
    """Shorten a JD without losing what scoring needs. Returns (text, requirements_found).
    Requirements are kept in full first, then tasks, then intro/other, then a short contact block;
    benefits / company blurb / location boilerplate are dropped."""
    text = re.sub(r"\n{3,}", "\n\n", (text or "").strip())
    secs = split_sections(text)
    has_req = any(k == "req" for k, _ in secs)
    if len(text) <= limit:
        if not has_req:
            has_req = bool(SECTION_REQ.search(text))
        return text, has_req
    if not has_req:
        # no usable headings: keep the start and the window around the first requirement cue
        m = SECTION_REQ.search(text, 400) or re.search(r"(erfahrung|kenntnisse|experience|degree|studium)", text[400:], re.I)
        if m:
            pos = m.start() if m.re is SECTION_REQ else m.start() + 400
            head = text[: min(pos, limit // 3)]
            tail = text[max(pos - 100, len(head)): max(pos - 100, len(head)) + limit - len(head) - 10]
            return (head + "\n[…]\n" + tail).strip(), bool(m.re is SECTION_REQ)
        return text[:limit], False
    budget = {"req": limit, "task": 1800, "intro": 700, "other": 700, "contact": 300, "drop": 0}
    keep_parts: dict[int, str] = {}
    used = 0
    for kind in ("req", "task", "intro", "other", "contact"):
        for idx, (k, t) in enumerate(secs):
            if k != kind:
                continue
            room = min(budget[kind], limit - used)
            if room <= 80:
                break
            part = t if len(t) <= room else t[:room].rsplit("\n", 1)[0] + " […]"
            keep_parts[idx] = part
            used += len(part) + 2
            if kind != "req":
                budget[kind] -= len(part)
    body = "\n\n".join(keep_parts[i] for i in sorted(keep_parts))
    return body, True


# ---------------------------------------------------------------- scoring
def years_required(desc: str) -> int | None:
    vals = []
    for m in YEARS.finditer(desc):
        tok = m.group(1).lower()
        n = int(tok) if tok.isdigit() else NUMBER_WORDS.get(tok)
        if n and 1 <= n <= 15:
            vals.append(n)
    if LONG_YEAR.search(desc):
        vals.append(5)
    if MULTI_YEAR.search(desc):
        vals.append(3)
    return max(vals) if vals else None


def german_level(desc: str) -> str | None:
    if GERMAN_C1_RX.search(desc):
        return "c1"
    if GERMAN_VERY_GOOD_RX.search(desc):
        return "very_good"
    if GERMAN_GOOD_RX.search(desc):
        return "good"
    return None


def analyse(row: dict) -> dict:
    desc = row["description"]
    text = f"{row['title']}\n{desc}"
    hits = [k for k, rx in PROFILE_TERMS.items() if re.search(rx, text, re.I)]
    english_ok = bool(ENGLISH_OK.search(desc))
    glevel = german_level(desc)
    years_req = years_required(desc)
    domain = DOMAIN_GAP.search(f"{row['title']} {row.get('company', '')}")
    flags = {
        "german_c1": glevel == "c1" and not english_ok,
        "german_level": glevel,
        "english_ok": english_ok,
        "years_required": years_req,
        "leadership": bool(LEADERSHIP.search(desc)),
        "junior": bool(JUNIOR.search(text)),
        "nrw": bool(NRW.search(row["location"])),
        "off_profile_title": bool(OFF_TITLE.search(row["title"])),
        "domain_gap": domain.group(0) if domain else None,
    }
    score = 0
    if CORE_TITLE.search(row["title"]):
        score += 45
    elif TARGET_TITLE.search(row["title"]):
        score += 20
    score += min(len(hits), 10) * 4
    score += 15 if flags["junior"] else 0
    score += 5 if flags["nrw"] else 0
    score += 8 if english_ok else 0
    if not english_ok:
        score -= {"c1": 30, "very_good": 8}.get(glevel or "", 0)
    score -= 25 if flags["leadership"] else 0
    score -= 30 if flags["off_profile_title"] else 0
    score -= 15 if domain else 0
    if years_req:
        score -= 30 if years_req >= 5 else (10 if years_req >= 3 else 0)
    if not desc:
        score -= 10
    return {**row, "matched_keywords": hits, "flags": flags, "radar_score": score}


def keep(row: dict, cutoff: str) -> tuple[bool, str]:
    if row.get("country", "DEUTSCHLAND") not in ("DEUTSCHLAND", "DE", "GERMANY"):
        return False, "outside Germany"
    if row["posted"] and row["posted"] < cutoff:
        return False, "older than window"
    if TITLE_DROP.search(row["title"]):
        return False, "title filter"
    if AGENCY.search(row["company"]):
        return False, "staffing agency"
    if row.get("fulltime") is False:
        return False, "part-time only"
    return True, ""


# ---------------------------------------------------------------- watch-list
def load_watchlist() -> list[tuple[str, str]]:
    """Lines: 'Display name' or 'Display name | text the job board uses in the company name'."""
    out = []
    if WATCHLIST.exists():
        for line in WATCHLIST.read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            name, _, match = (p.strip() for p in line.partition("|"))
            out.append((name, match))
    return out


def watch_company(http: Http, box: dict, name: str, match: str, days: int) -> list[dict]:
    """Employer search: the API's 'arbeitgeber' filter first (works with the name as the job board
    spells it), then a free-text search; keep only postings whose company really matches."""
    needle = norm(match or name)
    if not needle:
        return []
    total, rows = ba_search(http, box, arbeitgeber=match or name, days=days)
    if not total and not box.get("offline"):
        total, rows = ba_search(http, box, was=match or name, days=days)
    return [r for r in rows if needle in norm(r["company"])]


# ---------------------------------------------------------------- main
def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=WINDOW_DAYS)
    ap.add_argument("--max", type=int, default=MAX_CANDIDATES)
    ap.add_argument("--no-indeed", action="store_true")
    ap.add_argument("--offline", type=Path, help="replay fixtures (tests)")
    ap.add_argument("--today", help="YYYY-MM-DD (tests)")
    a = ap.parse_args(argv)

    today = dt.date.fromisoformat(a.today) if a.today else dt.date.today()
    cutoff = (today - dt.timedelta(days=a.days - 1)).isoformat()
    http = Http(a.offline)
    box: dict = {"offline": bool(a.offline)}
    stats = {"arbeitsagentur": {"searches": 0, "rows": 0, "errors": [], "hits_per_keyword": {}, "capped": []},
             "indeed": {"searches": 0, "rows": 0, "errors": []}}
    dropped: dict[str, int] = {}
    pool: dict[str, dict] = {}

    def add(rows, src):
        for r in rows:
            ok, why = keep(r, cutoff)
            if not ok:
                dropped[why] = dropped.get(why, 0) + 1
                continue
            k = key_of(r["company"], r["title"])
            if k in pool:
                pool[k].setdefault("also_on", [])
                if src not in pool[k]["also_on"] and src != pool[k]["source"]:
                    pool[k]["also_on"].append(src)
                if not pool[k]["description"] and r["description"]:
                    pool[k]["description"] = r["description"]
                continue
            pool[k] = r

    # 1. Bundesagentur
    for kw in BA_KEYWORDS:
        try:
            total, rows = ba_search(http, box, was=kw, days=a.days)
            stats["arbeitsagentur"]["searches"] += 1
            stats["arbeitsagentur"]["rows"] += len(rows)
            stats["arbeitsagentur"]["hits_per_keyword"][kw] = total
            if total > len(rows):
                stats["arbeitsagentur"]["capped"].append(f"{kw}: {len(rows)} of {total}")
            add(rows, "arbeitsagentur")
        except Exception as e:
            stats["arbeitsagentur"]["errors"].append(f"{kw}: {str(e)[:160]}")
            if "not reachable" in str(e):
                break
        if a.offline:
            break           # one fixture is enough in tests
        time.sleep(0.4)

    # 2. Indeed
    if not a.no_indeed and not a.offline:
        for kw in INDEED_KEYWORDS:
            try:
                rows = indeed_search(kw, a.days)
                stats["indeed"]["searches"] += 1
                stats["indeed"]["rows"] += len(rows)
                add(rows, "indeed")
            except Exception as e:
                stats["indeed"]["errors"].append(f"{kw}: {str(e)[:160]}")
            time.sleep(2)

    # 3. cheap pre-rank on title before spending description calls
    prelim = sorted(pool.values(), key=lambda r: (bool(TARGET_TITLE.search(r["title"])), r["posted"]), reverse=True)
    for r in prelim:
        if r["source"] == "arbeitsagentur" and not r["description"] and TARGET_TITLE.search(r["title"]):
            r["description"], ext = ba_description(http, r["refnr"])
            if ext and not r["apply_url"]:
                r["apply_url"] = ext
            if not a.offline:
                time.sleep(0.3)

    # 4. score, seen-state, output
    seen = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    scored = [analyse(r) for r in pool.values() if TARGET_TITLE.search(r["title"]) or r["description"]]
    scored = [r for r in scored if r["radar_score"] >= 20]
    scored.sort(key=lambda r: r["radar_score"], reverse=True)
    best = scored[: a.max]
    for r in best:
        k = key_of(r["company"], r["title"])
        r["first_seen"] = seen.get(k, today.isoformat())
        r["new_today"] = r["first_seen"] == today.isoformat()
        seen.setdefault(k, today.isoformat())
        r["description_chars_full"] = len(r["description"])
        r["description"], r["requirements_found"] = trim_description(r["description"])
        r.pop("country", None)

    # 5. watch-list (any relevant posting at a company where Raja knows someone)
    watch = []
    for name, match in load_watchlist():
        try:
            for r in watch_company(http, box, name, match, 14):
                ok, _ = keep(r, (today - dt.timedelta(days=13)).isoformat())
                if ok and TARGET_TITLE.search(r["title"]):
                    watch.append({"watch_company": name, "title": r["title"], "company": r["company"],
                                  "location": r["location"], "posted": r["posted"], "url": r["url"]})
        except Exception as e:
            stats["arbeitsagentur"]["errors"].append(f"watch {name}: {str(e)[:120]}")
        if a.offline:
            break

    # drop seen-state older than 30 days
    old = (today - dt.timedelta(days=30)).isoformat()
    seen = {k: v for k, v in seen.items() if v >= old}

    health = health_check(stats, best, a.no_indeed or bool(a.offline))
    result = {
        "generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "health": health,
        "date": today.isoformat(), "window_days": a.days, "posted_since": cutoff,
        "stats": stats, "dropped": dropped, "pool_after_filters": len(pool), "scored": len(scored),
        "candidates": best, "watchlist_hits": watch,
        "note": "Pre-filtered and ranked in code. radar_score is a cheap keyword score, NOT the final fit score. "
                "flags are regex hints - verify against the description.",
    }
    OUT.mkdir(exist_ok=True)
    txt = json.dumps(result, ensure_ascii=False, indent=1)
    (OUT / "latest.json").write_text(txt, encoding="utf-8")
    (OUT / "health.json").write_text(json.dumps({"date": today.isoformat(), "generated": result["generated"],
                                                  # what started this run: schedule / push / workflow_dispatch / local
                                                  "trigger": os.environ.get("GITHUB_EVENT_NAME", "local"),
                                                  "cron": os.environ.get("RADAR_CRON", ""),
                                                  **health, "stats": {k: {kk: vv for kk, vv in v.items()
                                                  if kk != "hits_per_keyword"} for k, v in stats.items()},
                                                  "candidates": len(best), "new_today": sum(1 for r in best if r["new_today"])},
                                                 ensure_ascii=False, indent=1), encoding="utf-8")
    (OUT / f"candidates_{today.isoformat()}.json").write_text(txt, encoding="utf-8")
    for f in OUT.glob("candidates_*.json"):            # keep two weeks
        if f.stem.split("_")[-1] < (today - dt.timedelta(days=14)).isoformat():
            f.unlink()
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(seen, ensure_ascii=False, indent=0, sort_keys=True), encoding="utf-8")

    new = sum(1 for r in best if r["new_today"])
    print(f"Job Radar {today}: BA rows {stats['arbeitsagentur']['rows']}, Indeed rows {stats['indeed']['rows']}, "
          f"after filters {len(pool)}, scored {len(scored)}, written {len(best)} ({new} new), watch hits {len(watch)}")
    print("dropped:", dropped)
    for s, v in stats.items():
        for e in v["errors"][:5]:
            print(f"  {s} error: {e}")
    print("health:", health["status"], "|", "; ".join(health["problems"]) or "all checks passed")
    # fail the workflow (GitHub then e-mails Raja) when the feed is unusable; results are still saved
    if not a.offline and health["status"] == "broken":
        return 2
    return 0


def health_check(stats: dict, best: list[dict], indeed_skipped: bool) -> dict:
    """ok = all good; degraded = usable but something needs a look; broken = the feed is not usable."""
    problems, broken = [], False
    ba, ind = stats["arbeitsagentur"], stats["indeed"]
    if ba["rows"] == 0:
        problems.append("Bundesagentur returned 0 rows (API down or changed)")
        broken = True
    elif ba["rows"] < MIN_BA_ROWS:
        problems.append(f"Bundesagentur returned only {ba['rows']} rows (normal: ~3,400)")
    if ba["errors"]:
        problems.append(f"Bundesagentur: {len(ba['errors'])} failed searches")
    if not indeed_skipped:
        if ind["rows"] == 0:
            problems.append("Indeed (JobSpy) returned 0 rows - library may be blocked or outdated")
        elif ind["rows"] < MIN_INDEED_ROWS:
            problems.append(f"Indeed returned only {ind['rows']} rows (normal: ~180)")
    if len(best) < MIN_CANDIDATES:
        problems.append(f"only {len(best)} candidates after filters (normal: 50)")
        broken = broken or len(best) == 0
    if best:
        no_desc = sum(1 for r in best if not r["description"])
        no_req = sum(1 for r in best if r["description"] and not r.get("requirements_found"))
        if no_desc > len(best) * 0.2:
            problems.append(f"{no_desc} candidates without description (detail API problem?)")
        if no_req > len(best) * 0.4:
            problems.append(f"{no_req} candidates where no requirements section was found")
    status = "broken" if broken else ("degraded" if problems else "ok")
    return {"status": status, "problems": problems}


if __name__ == "__main__":
    sys.exit(main())
