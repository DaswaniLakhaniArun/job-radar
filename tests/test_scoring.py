from datetime import date
from pathlib import Path

import yaml

from job_radar import report, state
from job_radar.models import Job
from job_radar.scoring import location_weight, _years_required, rank, score_job

RULES = yaml.safe_load(Path(__file__).parents[1].joinpath("config.yaml").read_text())["scoring"]


def job(title, desc="", **kw):
    base = dict(source="linkedin", company="Acme", location="Madrid", url="https://example.com/1")
    base.update(kw)
    return Job(title=title, description=desc, **base)


def test_internship_ranks_as_internship():
    j = score_job(job("DevOps Intern", "AWS, Docker, Kubernetes and Terraform"), RULES)
    assert j.category == "internship"
    assert j.score >= 7
    assert any("terraform" in r for r in j.reasons)


def test_spanish_internship_with_accents():
    j = score_job(job("Prácticas Cloud Engineer"), RULES)
    assert j.category == "internship"


def test_senior_and_fullstack_are_dropped():
    assert score_job(job("Senior DevOps Engineer"), RULES) is None
    assert score_job(job("Full Stack Developer (AWS)"), RULES) is None


def test_sre_is_not_excluded_by_sr():
    j = score_job(job("SRE Junior"), RULES)
    assert j is not None and j.category == "junior"


def test_unrelated_roles_are_dropped():
    assert score_job(job("Marketing Intern"), RULES) is None


def test_experience_and_language_penalties():
    easy = score_job(job("Junior DevOps Engineer", "1 year of experience"), RULES)
    hard = score_job(job("Junior DevOps Engineer", "5+ years of experience, fluent German"), RULES)
    assert hard.score < easy.score
    assert any("German".lower() in r.lower() or "german" in r for r in hard.reasons)


def test_years_parser():
    assert _years_required("3+ years of experience") == 3
    assert _years_required("entre 2-4 anos de experiencia") == 2
    assert _years_required("candidates must be 18 years old") is None


def test_remotive_region_restriction():
    us_only = score_job(job("Junior Cloud Engineer", source="remotive", location="USA Only", is_remote=True), RULES)
    europe = score_job(job("Junior Cloud Engineer", source="remotive", location="Europe", is_remote=True), RULES)
    assert us_only is None  # no right to work there: dropped
    assert europe is not None


def test_missing_skills_are_reported():
    j = score_job(job("DevOps Intern", "We use Helm, ArgoCD and AWS"), RULES)
    assert "helm" in j.missing_skills and "aws" not in j.missing_skills


def test_rank_merges_duplicates_and_keeps_richer_copy():
    a = job("DevOps Intern", "", source="linkedin")
    b = job("DevOps Intern", "Docker and AWS", source="indeed")
    ranked = rank([a, b], RULES, min_score=0)
    assert len(ranked) == 1 and ranked[0].source == "indeed"


def test_report_and_state(tmp_path):
    j = score_job(job("DevOps Intern", "AWS", date_posted=date(2026, 11, 2)), RULES)
    html = report.build_html([j], total_found=10, errors=["indeed: blocked"], today=date(2026, 11, 2))
    assert "DevOps Intern" in html and "Prácticas (1)" in html and "blocked" in html
    p = tmp_path / "seen.json"
    state.save(p, {"sent": {j.key: date.today().isoformat(), "old": "2000-01-01"}})
    loaded = state.load(p)["sent"]
    assert j.key in loaded and "old" not in loaded


def test_state_migrates_first_version(tmp_path):
    p = tmp_path / "seen.json"
    p.write_text('{"abc": "2026-10-29"}')
    assert state.load(p) == {"sent": {"abc": "2026-10-29"}, "board": {}, "last_seen": {}}


def test_location_weights():
    spain = score_job(job("DevOps Intern", "AWS", location="Madrid, Spain"), RULES)
    london = score_job(job("DevOps Intern", "AWS", location="London, United Kingdom"), RULES)
    usa = score_job(job("DevOps Intern", "AWS", location="Austin, United States"), RULES)
    assert spain.score > london.score
    assert usa is None
    assert abs(london.score / spain.score - 0.85) < 0.02  # scores are rounded to one decimal
    assert any("Reino Unido" in r for r in london.reasons)


def test_ai_survives_malformed_json(monkeypatch):
    from job_radar import ai

    class R:
        status_code = 200
        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": '[{"id": "x",\n  , }]'}]}}]}

    monkeypatch.setattr(ai, "_call", lambda *a, **k: R())
    monkeypatch.setattr(ai.time, "sleep", lambda s: None)
    errors = []
    j = job("DevOps Intern")
    ai.enrich([j], {"enabled": True, "models": ["m"]}, "perfil", errors)  # must not raise
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    ai.enrich([j], {"enabled": True, "models": ["m"]}, "perfil", errors)
    assert j.ai in (None, {}, False) or not j.ai


def test_work_mode_remote_hybrid_onsite_order():
    desc = "AWS, Docker and Terraform"
    remote = score_job(job("Junior DevOps Engineer", desc, location="Madrid, Spain", is_remote=True), RULES)
    hybrid = score_job(job("Junior DevOps Engineer (Hybrid)", desc, location="Madrid, Spain"), RULES)
    onsite = score_job(job("Junior DevOps Engineer", desc, location="Madrid, Spain"), RULES)
    assert remote.work_mode == "remote" and hybrid.work_mode == "hybrid" and onsite.work_mode == "onsite"
    assert remote.score > hybrid.score > onsite.score
    assert remote.score - hybrid.score < hybrid.score - onsite.score  # hybrid is much closer to remote


def test_hybrid_cloud_technology_is_not_a_work_mode():
    j = score_job(job("Cloud Engineer Junior", "Experience with hybrid cloud and multi-cloud"), RULES)
    assert j.work_mode == "onsite"


def test_work_mode_from_description_phrases():
    assert score_job(job("Cloud Intern", "This is a hybrid role, 3 days per week in the office"), RULES).work_mode == "hybrid"
    assert score_job(job("Cloud Intern", "Fully remote position"), RULES).work_mode == "remote"
    assert score_job(job("Prácticas Cloud", "Modalidad híbrida en Madrid"), RULES).work_mode == "hybrid"
    assert score_job(job("Prácticas Cloud", "Trabajo en remoto"), RULES).work_mode == "remote"


def test_onsite_offers_are_not_dropped():
    j = score_job(job("Junior DevOps Engineer", "AWS, Docker", location="Barcelona"), RULES)
    assert j is not None and j.score >= 4


def test_years_with_a_specific_technology_blocks_the_offer():
    cases = [
        "Minimum 1 year of experience with AWS",
        "2+ years working with Kubernetes in production",
        "AWS: 1+ years of hands-on experience",
        "Se requiere 1 año de experiencia en AWS",
        "3 years of hands-on experience in DevOps and Terraform",
    ]
    for desc in cases:
        j = score_job(job("Junior DevOps Engineer", desc), RULES)
        assert j.blocked, desc
        assert any("pide años de experiencia en" in r for r in j.reasons)


def test_other_year_mentions_do_not_block():
    cases = [
        "A 1-year contract working with AWS and Docker",
        "Paid internship of 6 months. Learn AWS. Founded 10 years ago.",
        "You must be over 18 years old. We use Terraform.",
        "1 year of experience in a technical role. AWS is a plus.",
    ]
    for desc in cases:
        j = score_job(job("Junior DevOps Engineer", desc), RULES)
        assert not j.blocked, desc


def test_general_years_of_experience_block_the_offer():
    blocked = [
        "Se requieren al menos 2 años de experiencia en sistemas.",
        "Mínimo dos años de experiencia en entornos cloud.",
        "2+ years of experience in DevOps or infrastructure.",
        "Más de 3 años de experiencia demostrable.",
        "Experiencia de 3-4 años en automatización.",
    ]
    for desc in blocked:
        j = score_job(job("Junior DevOps Engineer", desc), RULES)
        assert j.blocked, desc
        assert any("años de experiencia" in r for r in j.reasons)


def test_small_or_optional_experience_does_not_block():
    fine = [
        "Experiencia de 6 meses a 1,5 años en cloud.",
        "0-2 años de experiencia o recién graduado.",
        "Se valorarán 2 años de experiencia previa.",
        "Contrato temporal de 2 años. Prácticas en AWS.",
        "Empresa fundada hace 10 años, con experiencia en Cloud.",
    ]
    for desc in fine:
        j = score_job(job("Junior DevOps Engineer", desc + " " * 250), RULES)
        assert not j.blocked, desc


def test_one_year_of_experience_only_lowers_the_score():
    base = score_job(job("Junior DevOps Engineer", "Learn Docker."), RULES)
    one = score_job(job("Junior DevOps Engineer", "Learn Docker. 1 year of experience in IT."), RULES)
    assert not one.blocked and one.score < base.score


def test_closed_postings_are_recognised():
    from job_radar.enrich import looks_closed
    assert looks_closed("<figcaption>No longer accepting applications</figcaption>")
    assert looks_closed("Esta oferta ya no está disponible")
    assert not looks_closed("Estamos buscando un DevOps junior. Envía tu CV.")


# --- stricter filters: only cloud/DevOps work, at real companies ---

CLOUD_TEXT = "Docker, Terraform, CI/CD and Azure in production, with a mentor and a training plan for the team. " * 3


def test_bare_technology_title_needs_cloud_work_in_the_text():
    assert score_job(job("Azure Administrator"), RULES) is None
    assert score_job(job("Azure Administrator", CLOUD_TEXT), RULES) is not None
    assert score_job(job("Infrastructure Intern", CLOUD_TEXT), RULES) is not None


def test_microsoft_365_identity_and_data_roles_are_dropped():
    assert score_job(job("Ingeniero/a de Plataforma Microsoft 365 & Cloud"), RULES) is None
    assert score_job(job("Técnico de Operaciones IAM en GID Azure / cloud IAM"), RULES) is None
    assert score_job(job("Cloud Data Engineer", CLOUD_TEXT), RULES) is None


def test_recruitment_agencies_are_dropped():
    assert score_job(job("Azure Cloud Engineer", CLOUD_TEXT, company="Jump IT Recruitment Solutions Limited"), RULES) is None
    assert score_job(job("DevOps Engineer", CLOUD_TEXT, company="Talent Partners"), RULES) is None
    assert score_job(job("DevOps Engineer", CLOUD_TEXT, company="Deloitte"), RULES) is not None


def test_presales_work_is_dropped():
    assert score_job(job("Cloud Architecture Intern", "Apoyo en venta técnica y preventa de soluciones cloud"), RULES) is None


def test_calls_for_students_who_have_not_graduated_are_dropped():
    assert score_job(job("DevOps Internship", "Open to students in their penultimate year. " + CLOUD_TEXT), RULES) is None
    assert score_job(job("Cloud Intern", "You will graduate in 2028. " + CLOUD_TEXT), RULES) is None
    assert score_job(job("Graduate Programme 2027 Cloud Engineer", "Graduation years 2025, 2026 or 2027. " + CLOUD_TEXT), RULES) is not None


def test_startups_are_dropped_by_size_or_by_their_own_words():
    assert score_job(job("DevOps Engineer", CLOUD_TEXT, company_size="51 to 200"), RULES) is None
    assert score_job(job("DevOps Engineer", CLOUD_TEXT, company_size="501 to 1,000"), RULES) is not None
    assert score_job(job("DevOps Engineer", CLOUD_TEXT, company_size="10,000+"), RULES) is not None
    assert score_job(job("DevOps Engineer", "We are a Series B startup. " + CLOUD_TEXT), RULES) is None


def test_missing_description_only_costs_points_in_the_second_pass():
    first = score_job(job("DevOps Engineer"), RULES)
    second = score_job(job("DevOps Engineer"), RULES, final=True)
    assert round(first.score - second.score, 1) == 1.0


def test_same_offer_under_two_company_spellings_is_listed_once():
    a = job("Platform Engineer DevSecOps", CLOUD_TEXT, company="UST")
    b = job("Platform Engineer DevSecOps", CLOUD_TEXT, company="UST España & Latam", source="indeed")
    assert len(rank([a, b], RULES, 0)) == 1


# --- places and requirements that fit Arun's case ---

FIT = "Docker, Terraform and AWS in production, with a mentor. " * 4


def test_switzerland_and_dubai_get_a_bonus_when_the_offer_fits():
    spain = score_job(job("DevOps Intern", FIT, location="Madrid, Spain"), RULES)
    swiss = score_job(job("DevOps Intern", FIT, location="Zurich, Switzerland"), RULES)
    dubai = score_job(job("DevOps Intern", FIT, location="Dubai, United Arab Emirates"), RULES)
    assert dubai.score > swiss.score > spain.score
    assert any("Emiratos" in r for r in dubai.reasons)


def test_the_bonus_does_not_apply_when_the_offer_asks_for_more_than_he_has():
    plain = score_job(job("DevOps Intern", FIT, location="Dubai, United Arab Emirates"), RULES)
    arabic = score_job(job("DevOps Intern", FIT + " Fluent Arabic required.", location="Dubai, United Arab Emirates"), RULES)
    certs = score_job(job("DevOps Intern", FIT + " AWS certification is required.", location="Dubai, United Arab Emirates"), RULES)
    assert any("sin bonus" in r for r in arabic.reasons) and any("sin bonus" in r for r in certs.reasons)
    assert not any("sin bonus" in r for r in plain.reasons)


def test_needing_a_work_permit_he_cannot_get_drops_the_offer_outside_the_eu():
    assert score_job(job("DevOps Intern", FIT + " You must have the right to work in the UK.", location="London, United Kingdom"), RULES) is None
    assert score_job(job("DevOps Intern", FIT + " We do not offer visa sponsorship.", location="Zurich, Switzerland"), RULES) is None
    assert score_job(job("DevOps Intern", FIT + " UAE nationals only.", location="Dubai, United Arab Emirates"), RULES) is None
    assert score_job(job("DevOps Intern", FIT + " Active SC clearance needed.", location="London, United Kingdom"), RULES) is None
    # inside Spain or EU remote the same sentence is no problem for a Spanish citizen
    assert score_job(job("DevOps Intern", FIT + " We do not offer visa sponsorship.", location="Madrid, Spain"), RULES) is not None


def test_a_finished_masters_or_phd_drops_the_offer_but_a_wish_does_not():
    assert score_job(job("Cloud Engineer", FIT + " A master's degree is required."), RULES) is None
    assert score_job(job("Cloud Engineer", FIT + " Un máster es imprescindible."), RULES) is None
    assert score_job(job("Cloud Engineer", FIT + " A master's degree is a plus."), RULES) is not None
    assert score_job(job("Cloud Engineer", FIT + " Master's degree preferred."), RULES) is not None


def test_english_above_b2_and_mandatory_certifications_lower_the_score():
    base = score_job(job("Cloud Engineer", FIT), RULES)
    english = score_job(job("Cloud Engineer", FIT + " Native English speaker."), RULES)
    cert = score_job(job("Cloud Engineer", FIT + " AWS certification mandatory."), RULES)
    nice = score_job(job("Cloud Engineer", FIT + " AWS certification nice to have."), RULES)
    assert english.score == round(base.score - 2, 1)
    assert cert.score == round(base.score - 1.5, 1)
    assert nice.score == base.score


def test_ai_blocks_permit_and_degree_requirements_by_region():
    from job_radar import ai
    def run(location, **fields):
        j = job("DevOps Intern", FIT, location=location)
        j = score_job(j, RULES)
        j.ai = fields
        ai.apply_to_score([j], RULES)
        return j
    assert run("London, United Kingdom", exige_permiso_trabajo=True).blocked
    assert not run("Madrid, Spain", exige_permiso_trabajo=True).blocked
    assert run("Madrid, Spain", exige_titulo=True).blocked
    assert not run("Madrid, Spain", exige_certificacion=False, ingles_exigido="B2").blocked
    assert any("inglés" in r for r in run("Madrid, Spain", ingles_exigido="C1").reasons)


def test_japan_bonus_only_without_japanese():
    fits = score_job(job("DevOps Intern", FIT + " No Japanese required.", location="Tokyo, Japan"), RULES)
    needs = score_job(job("DevOps Intern", FIT + " Business level Japanese is required.", location="Tokyo, Japan"), RULES)
    assert any("Japón" in r for r in fits.reasons) and "pide japonés" not in fits.reasons
    assert "pide japonés" in needs.reasons and needs.score < fits.score
    assert location_weight("東京都", RULES["location_weights"])[1] == "Japón"
    assert score_job(job("DevOps Intern", FIT + " Japan residents only.", location="Tokyo, Japan"), RULES) is None
