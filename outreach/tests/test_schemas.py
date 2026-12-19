import pytest
from pydantic import ValidationError

from outreach.schemas import (CheckerOutput, Fact, ScoutOutput, Sentence, WriterOutput,
                              fact_is_real, final_result)

GOOD_SCOUT = {
    "id": 1, "what_they_do": "AI agents for clinics", "field_fit": 3, "match": 2,
    "match_reason": "builds agents", "unsure": False,
}

PAGE = [Sentence(text="Acme builds voice agents that book clinic appointments in Tamil.",
                 url="https://acme.ai/about")]


def test_good_scout_output_accepted():
    assert ScoutOutput(**GOOD_SCOUT).field_fit == 3


@pytest.mark.parametrize("change", [{"field_fit": 5}, {"field_fit": -1}, {"match": -1},
                                    {"match": 3}])
def test_wrong_scores_rejected(change):
    with pytest.raises(ValidationError):
        ScoutOutput(**{**GOOD_SCOUT, **change})


def test_best_field_optional():
    assert ScoutOutput(**GOOD_SCOUT).best_field is None
    assert ScoutOutput(**GOOD_SCOUT, best_field="ai_agents").best_field == "ai_agents"


def test_writer_output_is_only_the_company_part():
    ok = dict(subject="Paid intern", opener="Your site says x.",
              hard_part_options=["Sounds hard.", "Must be tricky.", "I imagine it is slow."],
              note_line="They build x.", fact_used="fact_1")
    assert WriterOutput(**ok).fact_used == "fact_1"
    for n in (0, 2, 4):   # exactly 3 options
        with pytest.raises(ValidationError):
            WriterOutput(**{**ok, "hard_part_options": ["Sounds hard."] * n})
    for extra in ({"cv_version": "ai_agents"}, {"body": "free text"}, {"claims": []}):
        with pytest.raises(ValidationError):
            WriterOutput(**ok, **extra)
    with pytest.raises(ValidationError):
        WriterOutput(**{**ok, "fact_used": "fact_4"})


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


MARK = {"score": 2, "reason": None}
SCORES = {"specific": MARK, "subject": MARK, "hard_part": MARK, "natural_english": MARK}


def parts(opener="supported"):
    return [{"part": p, "status": opener if p == "opener" else "supported",
             "proof": None, "reason": "wrong" if opener != "supported" and p == "opener"
             else None} for p in ("subject", "opener", "hard_part", "note_line")]


def checker(result="pass", opener="supported"):
    return CheckerOutput.model_validate({"id": 1, "result": result, "scores": SCORES,
                                         "parts": parts(opener)})


def test_checker_pass_with_unsupported_part_is_not_pass():
    out = checker("pass", opener="not_supported")
    assert final_result(out, tries=0) == "fix"
    assert final_result(out, tries=1) == "hold"


def test_checker_clean_pass_and_hold():
    assert final_result(checker(), tries=0) == "pass"
    assert final_result(checker("hold"), tries=0) == "hold"


def test_checker_scores_need_a_number_from_0_to_2():
    bad = {**SCORES, "hard_part": {"score": 3, "reason": None}}
    with pytest.raises(ValidationError):
        CheckerOutput.model_validate({"id": 1, "result": "pass", "scores": bad,
                                      "parts": parts()})
