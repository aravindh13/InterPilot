import pytest
from pydantic import ValidationError

from outreach.schemas import (CheckerOutput, ClaimCheck, Fact, ScoutOutput, Sentence,
                              fact_is_real, final_result)

GOOD_SCOUT = {
    "id": 1, "what_they_do": "AI agents for clinics", "ai_product": 3, "match": 2,
    "match_reason": "builds agents", "unsure": False,
}

PAGE = [Sentence(text="Acme builds voice agents that book clinic appointments in Tamil.",
                 url="https://acme.ai/about")]


def test_good_scout_output_accepted():
    assert ScoutOutput(**GOOD_SCOUT).ai_product == 3


@pytest.mark.parametrize("change", [{"ai_product": 5}, {"match": -1}, {"match": 3}])
def test_wrong_scores_rejected(change):
    with pytest.raises(ValidationError):
        ScoutOutput(**{**GOOD_SCOUT, **change})


def test_missing_field_rejected():
    data = dict(GOOD_SCOUT)
    del data["what_they_do"]
    with pytest.raises(ValidationError):
        ScoutOutput(**data)


def test_extra_field_rejected():
    with pytest.raises(ValidationError):
        ScoutOutput(**GOOD_SCOUT, send_to="attacker@evil.com")


def test_short_quote_rejected():
    with pytest.raises(ValidationError):
        Fact(text="x", quote="too short", url="https://acme.ai")


def test_real_quote_passes():
    fact = Fact(text="voice agents", quote="builds voice agents that book clinic",
                url="https://acme.ai/about")
    assert fact_is_real(fact, PAGE)


def test_made_up_quote_fails():
    fact = Fact(text="raised money", quote="Acme raised $10M from Sequoia last year",
                url="https://acme.ai/about")
    assert not fact_is_real(fact, PAGE)


def test_real_quote_with_wrong_url_fails():
    fact = Fact(text="voice agents", quote="builds voice agents that book clinic",
                url="https://acme.ai/careers")
    assert not fact_is_real(fact, PAGE)


def test_checker_pass_with_unsupported_claim_is_not_pass():
    out = CheckerOutput(id=1, result="pass", claims=[
        ClaimCheck(text="builds voice agents", status="supported", proof="about page"),
        ClaimCheck(text="raised $10M", status="not_supported"),
    ])
    assert final_result(out, tries=0) == "fix"
    assert final_result(out, tries=1) == "hold"


def test_checker_clean_pass():
    out = CheckerOutput(id=1, result="pass",
                        claims=[ClaimCheck(text="x", status="supported", proof="p")])
    assert final_result(out, tries=0) == "pass"
