import json
from pathlib import Path

import pytest

import collect as C

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture()
def sandbox(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "OUT", tmp_path / "out")
    monkeypatch.setattr(C, "STATE", tmp_path / "state" / "seen.json")
    monkeypatch.setattr(C, "WATCHLIST", tmp_path / "watchlist.txt")
    return tmp_path


def run(sandbox, today="2026-11-14"):
    assert C.main(["--offline", str(FIX), "--today", today, "--no-indeed"]) == 0
    return json.loads((sandbox / "out" / "latest.json").read_text(encoding="utf-8"))


def test_offline_run_writes_ranked_candidates(sandbox):
    r = run(sandbox)
    assert r["candidates"], r
    c = r["candidates"][0]
    for k in ("title", "company", "url", "description", "radar_score", "flags", "matched_keywords", "new_today"):
        assert k in c
    assert all(x["posted"] >= r["posted_since"] for x in r["candidates"])
    assert "Signavio" in c["matched_keywords"] and c["flags"]["junior"]
    assert c["apply_url"] == "https://example.org/apply/123"
    assert r["candidates"] == sorted(r["candidates"], key=lambda x: x["radar_score"], reverse=True)


def test_second_run_marks_candidates_as_not_new(sandbox):
    first = run(sandbox, "2026-11-14")
    assert all(c["new_today"] for c in first["candidates"])
    second = run(sandbox, "2026-11-15")
    seen_before = {(c["company"], c["title"]) for c in first["candidates"]}
    for c in second["candidates"]:
        if (c["company"], c["title"]) in seen_before:
            assert c["new_today"] is False and c["first_seen"] == "2026-11-14"


@pytest.mark.parametrize("title,company,country,ok", [
    ("Senior Business Analyst (m/w/d)", "ACME GmbH", "DEUTSCHLAND", False),
    ("Werkstudent Prozessmanagement", "ACME GmbH", "DEUTSCHLAND", False),
    ("Prozessmanager (m/w/d)", "Randstad Professional", "DEUTSCHLAND", False),
    ("ERP-Berater/in", "voestalpine", "ÖSTERREICH", False),
    ("Business Controlling Professional", "Siemens", "DEUTSCHLAND", False),
    ("Junior Business Process Analyst (m/w/d)", "Rheinmetall AG", "DEUTSCHLAND", True),
    ("Prozessmanager (m/w/d)", "ROSSMANN", "DEUTSCHLAND", True),
    ("Spezialist Labordigitalisierung", "Franz & Wach Personalservice GmbH", "DEUTSCHLAND", False),
    ("SAP Inhouse Consultant (m/w/d)", "ARMON Arbeitnehmerüberlassung GmbH", "DEUTSCHLAND", False),
    ("MEMS-Prozessingenieur Si-Epitaxie", "Robert Bosch GmbH", "DEUTSCHLAND", False),
    ("Rechtsanwalt Corporate / Global Transformation", "Ernst & Young Law GmbH", "DEUTSCHLAND", False),
    ("Ohne Berufserfahrung durchstarten: Werde zum Digital Transformation Manager", "Itera Campus", "DEUTSCHLAND", False),
    ("Global Process Owner (w/m/d)", "Bechtle AG", "DEUTSCHLAND", True),
    ("Graduate Program IT & Digital (m/w/d)", "Henkel AG", "DEUTSCHLAND", True),
    ("Trainee IT (m/w/d)", "Rossmann", "DEUTSCHLAND", True),
    ("(Junior) Kreditanalyst (m/w/d)", "Sparkasse", "DEUTSCHLAND", False),
    ("Financial Analyst (m/f/d)", "ACME", "DEUTSCHLAND", False),
])
def test_filters(title, company, country, ok):
    row = {"title": title, "company": company, "country": country, "posted": "2026-11-14", "fulltime": True}
    assert C.keep(row, "2026-11-10")[0] is ok


def test_blocker_flags():
    base = {"title": "Business Analyst", "location": "Köln", "description": ""}
    r = C.analyse({**base, "description": "Verhandlungssichere Deutschkenntnisse und mindestens 5 Jahre Erfahrung, Personalverantwortung für 6 Mitarbeitende."})
    assert r["flags"]["german_c1"] and r["flags"]["years_required"] == 5 and r["flags"]["leadership"]
    good = C.analyse({**base, "description": "Junior role, BPMN, Signavio, SQL. English is our working language."})
    assert good["radar_score"] > r["radar_score"] and good["flags"]["english_ok"] and good["flags"]["nrw"]


def test_duplicate_titles_merge():
    assert C.key_of("Rheinmetall AG", "Business Process Analyst (m/w/d)") == C.key_of("Rheinmetall", "Business Process Analyst (w/m/d)")


def test_watchlist_parsing(sandbox):
    (sandbox / "watchlist.txt").write_text("# comment\nTK Elevator | TK Elevator GmbH\nBechtle\n", encoding="utf-8")
    assert C.load_watchlist() == [("TK Elevator", "TK Elevator GmbH"), ("Bechtle", "")]


def test_watchlist_hits_only_matching_company(sandbox):
    (sandbox / "watchlist.txt").write_text("Rheinmetall | Rheinmetall AG\n", encoding="utf-8")
    r = run(sandbox)
    assert r["watchlist_hits"] and all("Rheinmetall" in h["company"] for h in r["watchlist_hits"])


def test_entry_routes_are_target_titles():
    for t in ["Graduate Program IT & Digital", "IT Trainee (m/w/d)", "Junior Process Analyst (m/w/d)",
              "Junior Data Analyst", "Management Trainee", "Einstiegsprogramm Digital"]:
        assert C.TARGET_TITLE.search(t), t


# ---------------------------------------------------------------- 27.11.2026 quality fixes
JD = """Über uns
Wir sind ein Familienunternehmen mit 120 Jahren Tradition. """ + "Lorem ipsum dolor. " * 120 + """
Ihre Aufgaben
* BPMN-Modellierung von Ist- und Soll-Prozessen
* Workshops mit Fachbereichen
Ihr Profil
* Mindestens drei Jahre Berufserfahrung im Prozessmanagement
* Sehr gute Deutsch- und Englischkenntnisse
Wir bieten
""" + "Obstkorb und Jobrad. " * 150 + """
Kontakt
Frau Muster, jobs@example.org"""


def test_trim_keeps_requirements_and_drops_benefits():
    text, req = C.trim_description(JD, limit=1500)
    assert req and "Mindestens drei Jahre" in text and "Sehr gute Deutsch" in text and "BPMN" in text
    assert "Obstkorb" not in text and len(text) <= 1600


def test_trim_without_headings_still_reaches_requirements():
    jd = "Intro. " * 400 + "Ihr Profil: abgeschlossenes Studium, SQL, verhandlungssichere Deutschkenntnisse." + " Benefits." * 50
    text, _ = C.trim_description(jd, limit=1500)
    assert "verhandlungssichere" in text


@pytest.mark.parametrize("desc,level", [
    ("Verhandlungssichere Deutschkenntnisse in Wort und Schrift", "c1"),
    ("Deutsch auf C1-Niveau", "c1"),
    ("Sehr gute Deutsch- und Englischkenntnisse", "very_good"),
    ("You speak fluent German and English", "very_good"),
    ("Gute Deutschkenntnisse (B2)", "good"),
    ("SQL und Python", None),
])
def test_german_level(desc, level):
    assert C.german_level(desc) == level


@pytest.mark.parametrize("desc,years", [
    ("Mindestens drei Jahre Berufserfahrung im Prozessmanagement", 3),
    ("2-3 years of experience in business analysis", 2),
    ("Mehrjährige Berufserfahrung im IT-Umfeld", 3),
    ("Langjährige Erfahrung in der Prozessberatung", 5),
    ("Seit 50 Jahren am Markt. Aufstieg in den nächsten Jahren möglich.", None),
    ("Erste Berufserfahrung wünschenswert", None),
])
def test_years_required(desc, years):
    assert C.years_required(desc) == years


def test_off_profile_and_domain_rank_lower():
    base = {"location": "Köln", "company": "ACME GmbH", "description": "BPMN, Prozessmanagement, SQL, Workshops."}
    good = C.analyse({**base, "title": "Junior Business Process Analyst"})
    bank = C.analyse({**base, "title": "Business Analyst Kreditprozesse", "company": "Sparkasse KölnBonn"})
    off = C.analyse({**base, "title": "Data Analytics Engineer Azure"})
    assert good["radar_score"] > bank["radar_score"] > off["radar_score"]
    assert bank["flags"]["domain_gap"] and off["flags"]["off_profile_title"]


@pytest.mark.parametrize("title,company", [
    ("SAP Inhouse Consultant (m/w/d)", "IP Talentpartner"),
    ("Data & Process Optimization Specialist", "ISG Personalmanagement GmbH"),
    ("Process Manager (m/w/d)", "Ekkiden"),
    ("(Junior) SOC Analyst (m/w/d)", "Stadtwerke"),
    ("Duales Masterstudium Wirtschaftsinformatik", "Siemens Healthineers"),
    ("Steuerfachangestellter (m/w/d) KI", "Kanzlei Meier"),
])
def test_new_drops(title, company):
    row = {"title": title, "company": company, "country": "DEUTSCHLAND", "posted": "2026-11-14", "fulltime": True}
    assert C.keep(row, "2026-11-10")[0] is False


def test_generic_trainee_is_not_core_but_it_trainee_is():
    assert not C.CORE_TITLE.search("Buying & Merchandising Trainee")
    assert C.CORE_TITLE.search("Trainee IT (m/w/d)") and C.CORE_TITLE.search("Graduate Program Digital")


def test_health_flags_broken_and_degraded():
    stats = {"arbeitsagentur": {"rows": 0, "errors": []}, "indeed": {"rows": 150, "errors": []}}
    assert C.health_check(stats, [], False)["status"] == "broken"
    stats["arbeitsagentur"]["rows"] = 3400
    stats["indeed"]["rows"] = 0
    best = [{"description": "x", "requirements_found": True}] * 30
    h = C.health_check(stats, best, False)
    assert h["status"] == "degraded" and any("Indeed" in p for p in h["problems"])
    stats["indeed"]["rows"] = 180
    assert C.health_check(stats, best, False)["status"] == "ok"


def test_offline_run_writes_health_file(sandbox):
    run(sandbox)
    h = json.loads((sandbox / "out" / "health.json").read_text(encoding="utf-8"))
    assert h["status"] in ("ok", "degraded", "broken") and "problems" in h
