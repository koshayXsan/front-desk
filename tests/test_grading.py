import csv
import os

import pytest

from grading import contains, grade, is_refusal, unsupported_numbers


def case(must="", must_not="", kind="fact"):
    return {"type": kind, "must": must, "must_not": must_not}


def test_refusal_with_phone_number_is_not_a_pass():
    # the old scorer passed this because "5" is inside the phone number
    text = "I don't know. Please call Beach Central at 562-985-5471."
    assert not grade(case("5 units|5-unit"), text)[0]


@pytest.mark.parametrize("text,phrase,expected", [
    ("The fee is $100.", "$10", False),
    ("The fee is $10.", "$10", True),
    ("The fee is $10.00.", "$10", True),
    ("It costs 10 dollars", "$10", True),
    ("up to 18 units", "8", False),
    ("You can waitlist up to five units.", "5 units", True),
    ("Drop by February 3, 2027.", "feb 3", True),
    ("Drop by Feb. 3rd", "feb 3", True),
    ("Drop by February 13", "feb 3", False),
    ("Drop by February 3", "feb 30", False),
    ("Open **February 4-17, 2027**", "feb 17", True),
    ("call 562-985-5471", "5471", False),
])
def test_contains(text, phrase, expected):
    assert contains(text, phrase) is expected


def test_all_facts_are_required():
    c = case("mar 29;apr 4")
    assert grade(c, "March 29 to April 4")[0]
    assert not grade(c, "It starts March 29")[0]


def test_unanswerable_questions_must_be_refused():
    c = case(kind="not_in_docs", must_not="feb 3")
    assert grade(c, "I don't know the Fall 2027 date.")[0]
    assert not grade(c, "The deadline is September 7.")[0]
    assert not grade(c, "I don't know, but it may be February 3.")[0]


def test_curly_apostrophe_refusal():
    assert is_refusal("I don\u2019t know.")


def test_unsupported_numbers():
    notes = "Fee is $10. Drop by February 3, 2027."
    assert unsupported_numbers("Pay $10 by Feb 3", notes) == []
    assert unsupported_numbers("Pay $25 by Feb 9", notes) == ["$25", "feb 9"]


def test_phone_formats_match():
    notes = "Beach Central: 562-985-5471"
    for phone in ["(562) 985-5471", "562 985 5471", "562.985.5471"]:
        assert unsupported_numbers(f"Call {phone}.", notes) == []


def test_eval_set_is_valid():
    with open("eval_set.csv", newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len({r["question"].lower() for r in rows}) == len(rows)
    for r in rows:
        assert r["split"] in ("dev", "test")
        assert r["type"] in ("fact", "off_topic", "not_in_docs", "small_talk", "asks_back",
                             "no_question")
        assert bool(r["must"]) == bool(r["source"]) == (r["type"] == "fact")
        for src in filter(None, r["source"].split("|")):
            assert src.startswith("https://www.csulb.edu/") or os.path.exists(f"docs/{src}")


def test_yes_no_answers_must_start_with_the_right_word():
    c = case("^no|not billed")
    assert grade(c, "No, waitlisted classes are free.")[0]
    assert grade(c, "Waitlisted classes are not billed.")[0]
    assert not grade(c, "Yes, you are billed, no exceptions.")[0]


def test_asking_back_needs_a_question():
    c = case(kind="asks_back")
    assert grade(c, "Do you mean parking or financial aid?")[0]
    assert grade(c, "Which deadline do you mean? I can help with graduation or registration.")[0]
    assert not grade(c, "Fees are due January 13. Do you need anything else?")[0]
    assert not grade(c, "The term error refers to different situations.")[0]
