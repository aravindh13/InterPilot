"""strategy.yaml: fields must stand on the profile, and safety rules stay in code."""

import copy

import pytest
import yaml

from outreach.strategy import (StrategyError, allowed_profile, keywords, load_strategy,
                               parse_strategy, valid_field)

PROFILE = {
    "name": "Test",
    "code_only": {"email": "me@example.com", "phone": "0000000000"},
    "skills": ["Python", "AI Agents", "OpenCV"],
    "experience": [{"company": "EQOVE", "role": "Founder"}],
    "projects": [
        {"name": "Agent Planner", "details": "Built an AI planner.",
         "target_not_achieved": "targeting 60% less time"},
        {"name": "Plate Reader", "details": "Reads number plates from camera video."},
        {"name": "Empty Project", "details": "TODO"},
    ],
}


def field(fid="ai_agents", skills=("AI Agents",), projects=("Agent Planner",), **kw) -> dict:
    f = {
        "id": fid, "name": fid.replace("_", " "),
        "company_types": ["startups"], "search_words": ["AI startup"],
        "website_keywords": ["llm", "ai agents"], "strong_match": "builds agents",
        "contact_roles": ["founder"], "best_projects": [projects[0]] if projects else [],
        "supported_by": {"skills": list(skills), "projects": list(projects)},
        "mail_angle": "I built an AI planner.", "demo_offer": "a 15-minute call",
        "resume_link": "TODO",
    }
    f.update(kw)
    return f


def strategy(*fields) -> dict:
    return {"version": 1, "fields": list(fields) or [field()]}


def test_valid_strategy_loads(tmp_path):
    p = tmp_path / "strategy.yaml"
    p.write_text(yaml.safe_dump(strategy(field(), field(
        "computer_vision", ("OpenCV",), ("Plate Reader",),
        website_keywords=["computer vision", "camera"]))), encoding="utf-8")
    s = load_strategy(p, PROFILE)
    assert [f.id for f in s.fields] == ["ai_agents", "computer_vision"]
    assert keywords(s) == ["llm", "ai agents", "computer vision", "camera"]


def test_missing_file_stops(tmp_path):
    with pytest.raises(StrategyError, match="missing"):
        load_strategy(tmp_path / "strategy.yaml", PROFILE)


@pytest.mark.parametrize("projects", [("Made Up Project",), ("Empty Project",)])
def test_field_without_real_project_refused(projects):
    with pytest.raises(StrategyError, match="project"):
        parse_strategy(strategy(field(projects=projects)), PROFILE)


def test_field_with_no_project_at_all_refused():
    with pytest.raises(StrategyError):
        parse_strategy(strategy(field(projects=())), PROFILE)


def test_field_with_unknown_skill_refused():
    with pytest.raises(StrategyError, match="skill"):
        parse_strategy(strategy(field(skills=("Rust",))), PROFILE)


def test_field_with_no_skill_refused():
    with pytest.raises(StrategyError):
        parse_strategy(strategy(field(skills=())), PROFILE)


def test_unknown_experience_refused():
    f = field()
    f["supported_by"]["experience"] = ["Google"]
    with pytest.raises(StrategyError, match="experience"):
        parse_strategy(strategy(f), PROFILE)


def test_known_experience_is_extra_support():
    f = field()
    f["supported_by"]["experience"] = ["EQOVE"]
    assert parse_strategy(strategy(f), PROFILE).fields[0].supported_by.experience == ["EQOVE"]


def test_best_project_must_be_a_supporting_project():
    with pytest.raises(StrategyError, match="best_projects"):
        parse_strategy(strategy(field(best_projects=["Plate Reader"])), PROFILE)


def test_resume_link_must_be_https_or_todo():
    with pytest.raises(StrategyError, match="resume_link"):
        parse_strategy(strategy(field(resume_link="http://drive.example/cv")), PROFILE)
    assert parse_strategy(strategy(field(resume_link="https://drive.example/cv")), PROFILE)


def test_daily_limit_refused():
    data = strategy()
    data["daily_limit"] = 50
    with pytest.raises(StrategyError, match="safety rules are set in code only: daily_limit"):
        parse_strategy(data, PROFILE)


def test_turning_off_approval_refused():
    with pytest.raises(StrategyError, match="approval"):
        parse_strategy(strategy(field(approval=False)), PROFILE)


@pytest.mark.parametrize("key", ["sending_hours", "pause", "do_not_contact", "mode"])
def test_other_safety_keys_refused(key):
    data = strategy()
    data["fields"][0][key] = "anything"
    with pytest.raises(StrategyError, match="safety rules"):
        parse_strategy(data, PROFILE)


def test_unknown_key_refused():
    with pytest.raises(StrategyError, match="Extra inputs"):
        parse_strategy(strategy(field(send_now=True)), PROFILE)


@pytest.mark.parametrize("n", [0, 5])
def test_one_to_four_fields(n):
    data = {"version": 1, "fields": [field(f"f{i}") for i in range(n)]}
    with pytest.raises(StrategyError):
        parse_strategy(data, PROFILE)


def test_duplicate_ids_refused():
    with pytest.raises(StrategyError, match="same id"):
        parse_strategy(strategy(field(), field()), PROFILE)


def test_allowed_profile_hides_code_only_and_targets():
    before = copy.deepcopy(PROFILE)
    seen = allowed_profile(PROFILE)
    text = yaml.safe_dump(seen)
    assert "code_only" not in text and "target_not_achieved" not in text
    assert "me@example.com" not in text and "60%" not in text
    assert seen["projects"][0]["details"] == "Built an AI planner."
    assert PROFILE == before  # the original is not changed


def test_valid_field():
    s = parse_strategy(strategy(), PROFILE)
    assert valid_field("ai_agents", s)
    assert not valid_field("full_stack", s)
    assert not valid_field(None, s)


def test_four_fields_allowed():
    data = {"version": 1, "fields": [field(f"f{i}") for i in range(4)]}
    assert len(parse_strategy(data, PROFILE).fields) == 4


def test_experience_can_be_best_project():
    f = field(best_projects=["EQOVE", "Agent Planner"])
    f["supported_by"]["experience"] = ["EQOVE"]
    assert parse_strategy(strategy(f), PROFILE).fields[0].best_projects[0] == "EQOVE"


def test_experience_alone_is_not_support():
    f = field(projects=(), best_projects=["EQOVE"])
    f["supported_by"]["experience"] = ["EQOVE"]
    with pytest.raises(StrategyError):
        parse_strategy(strategy(f), PROFILE)


def test_allowed_profile_is_an_allow_list():
    profile = {
        **PROFILE,
        "location": "Tamil Nadu", "github": "https://github.com/x", "do_not_contact": ["EQOVE"],
        "new_field_added_later": "secret plan",
        "education": {"degree": "B.Tech", "college": "Some College", "cgpa": 8.88,
                      "status": "3rd year"},
        "experience": [{"company": "EQOVE", "role": "Founder", "status": "not live",
                        "salary": "private"}],
        "target_roles": ["AI Intern", "TODO"],
        "projects": [{"name": "P", "details": "Built P.", "result": "TODO",
                      "target_not_achieved": "targeting 50%", "budget": "x"}],
    }
    seen = allowed_profile(profile)
    text = yaml.safe_dump(seen)
    for banned in ("me@example.com", "0000000000", "Tamil Nadu", "github", "secret plan",
                   "Some College", "8.88", "private", "targeting", "TODO", "budget",
                   "do_not_contact", "Test"):
        assert banned not in text, banned
    assert seen["education"] == {"degree": "B.Tech", "status": "3rd year"}
    assert seen["experience"][0]["status"] == "not live"
    assert seen["projects"] == [{"name": "P", "details": "Built P."}]
    assert seen["target_roles"] == ["AI Intern"]


def test_profile_version_follows_profile_and_strategy():
    from outreach.strategy import profile_version
    s = parse_strategy(strategy(), PROFILE)
    v1 = profile_version(PROFILE, s)
    assert v1 == profile_version(copy.deepcopy(PROFILE), s)
    changed = copy.deepcopy(PROFILE)
    changed["skills"].append("Go")
    assert profile_version(changed, s) != v1
    changed_private = copy.deepcopy(PROFILE)
    changed_private["code_only"]["phone"] = "1111111111"
    assert profile_version(changed_private, s) == v1  # private fields never matter
