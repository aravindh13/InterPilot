"""G1: a phone number, email or address inside the user's texts never reaches an AI or a mail."""

import json

import pytest

from outreach import personal, pitches, resume, scout, write
from outreach.strategy import allowed_profile, parse_strategy
from outreach.tests import test_settings
from outreach.tests.test_settings import THREE, refused
from outreach.tests.test_strategy import PROFILE, field, strategy

web = test_settings.web          # the fixture

SECRETS = ["+91 98765 43210", "98765-43210", "9876543210", "(044) 2345 67890", "+65 9123 4567",
           "Phone: 2345 6789", "asha@example.com", "asha (at) gmail (dot) com",
           "asha at gmail dot com", "https://wa.me/919876543210",
           "14 Elm Grove", "No. 4, Gandhi Nagar", "Flat 4B, Rose Villa", "Chennai - 600042"]


@pytest.mark.parametrize("secret", SECRETS)
def test_nothing_private_is_left_in_what_an_ai_gets(secret):
    text = f"Reads number plates. {secret}. Runs on a small computer."
    p = {"skills": ["OpenCV", f"CAD {secret}"], "target_roles": [f"intern {secret}"],
         "education": {"degree": f"BE {secret}", "status": "third year"},
         "projects": [{"name": "Plate Reader", "details": text, "result": f"works. {secret}"}],
         "experience": [{"company": "VELQO", "role": "Founder", "facts": [text]}],
         "awards": [{"name": "Prize", "place": secret}]}
    for out in (allowed_profile(p), resume.ai_profile(p)):
        blob = json.dumps(out, ensure_ascii=False)
        assert secret not in blob and personal.found(blob) is None, blob
        assert out["projects"][0]["details"].startswith("Reads number plates")
        assert "Runs on a small computer." in out["projects"][0]["details"]


def test_the_strategy_text_and_the_samples_are_cleaned_too(tmp_path):
    s = parse_strategy(strategy(field(strong_match="makes agents. Call 98765 43210")), PROFILE)
    assert "98765" not in str(scout.build_side(PROFILE, s))
    (tmp_path / "private" / "samples").mkdir(parents=True)
    (tmp_path / "private" / "samples" / "1.txt").write_text(
        "Hi Ravi,\n\nI make chairs.\n\nAsha\n+91 98765 43210\na@b.in", encoding="utf-8")
    assert write.load_samples(tmp_path) == ["Hi Ravi,\n\nI make chairs.\n\nAsha"]


@pytest.mark.parametrize("text", [
    "Built from 2022 - 2023 (2024) for 3 shops.", "Read 250000 rows on 2024-01-15 2024.",
    "Won 2nd Place. Score 0.9123456789.", "Synced 500 files to Google Drive.",
    "Address the noise problem in 4 steps.", "Looks at 3 cameras at once. Dot plots.",
    "https://www.figma.com/file/12345678901234", "Uses ASP.NET, 4K video, 50k rows."])
def test_normal_text_is_not_touched(text):
    assert personal.strip(text) == text


@pytest.mark.parametrize("secret", ["98765 43210", "asha at gmail dot com", "Flat 4B, Rose Villa"])
def test_a_pitch_or_about_me_with_it_is_refused(secret):
    ap = {"projects": [{"name": "Agent Planner", "status": "finished",
                        "details": f"An AI planner {secret}"}]}
    item = pitches.work_items(ap)["agent planner"]
    text = f"I built Agent Planner, an AI planner. {secret}."
    assert "only the signature" in pitches.pitch_problem("Agent Planner", text, item, ap)
    p = pitches.Pitches(pitches={}, about_me=f"I want a paid internship. {secret}.",
                        questions=[f"Could we talk, {secret}?"])
    assert sum("only the signature" in x for x in pitches.fixed_problems(p, ap)) == 2


def test_settings_refuses_it_and_says_where(web):
    before = web.files()
    r = web.post("/settings/item/projects", base=web.base(*THREE), item="Agent Planner",
                 name="Agent Planner", details="Plans steps. Call me on 98765 43210")
    refused(web, before, r, "details has a phone number")
