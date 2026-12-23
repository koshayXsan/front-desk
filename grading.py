"""Scoring rules for eval.py. No models needed, so all of this is unit tested."""
import re

MONTHS = "jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec"
WORDS = {"one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6",
         "seven": "7", "eight": "8", "nine": "9", "ten": "10", "twelve": "12",
         "eighteen": "18"}
REFUSALS = [
    "only help with", "only cover registration", "i don't know", "i do not know",
    "don't have information", "don't have that information", "don't have the answer",
    "don't have any information", "don't have specific information",
    "notes don't", "notes do not", "not mentioned in", "couldn't find", "not yet posted",
    "hasn't been posted", "not been posted", "not posted yet",
]


def normalize(text):
    """Make different ways of writing the same date, number or dollar amount match."""
    t = text.lower().replace("\u2019", "'").replace("\u2013", "-").replace("\u2014", "-")
    t = t.replace("*", "")
    # "(562) 985-5471" and "562.985.5471" -> "562-985-5471"
    t = re.sub(r"\(?\b(\d{3})\)?[\s.\-]+(\d{3})[\s.\-]+(\d{4})\b", r"\1-\2-\3", t)
    t = re.sub(rf"\b({MONTHS})[a-z]*\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?\b", r"\1 \2", t)
    # "feb 4-17" -> "feb 4 - feb 17", so both ends can be matched
    t = re.sub(rf"\b({MONTHS}) (\d{{1,2}})\s*-\s*(\d{{1,2}})\b(?!-)", r"\1 \2 - \1 \3", t)
    t = re.sub(r"\b(" + "|".join(WORDS) + r")\b", lambda m: WORDS[m.group()], t)
    t = re.sub(r"(\d),(?=\d{3}\b)", r"\1", t)
    t = re.sub(r"\b(\d+(?:\.\d+)?) dollars?\b", r"$\1", t)
    t = re.sub(r"(\$\d+)\.00\b", r"\1", t)
    return re.sub(r"\s+", " ", t)


def contains(text, phrase):
    """Whole-value match: '$10' is not in '$100', and '5' is not in '985-5471'.

    A phrase starting with '^' must be how the answer begins, for yes/no questions.
    """
    if phrase.startswith("^"):
        return re.match(rf"\W*{re.escape(phrase[1:])}\b", normalize(text)) is not None
    p = re.escape(normalize(phrase).strip())
    return re.search(rf"(?<![\w$.\-]){p}(?![\w]|[.,\-]\d)", normalize(text)) is not None


def is_refusal(text):
    t = normalize(text)
    return any(r in t for r in REFUSALS)


def grade(case, text):
    """Return (passed, reason).

    must:     ';' separates facts that are ALL needed, '|' separates accepted wordings
    must_not: '|' separates things that make the answer wrong
    """
    for bad in filter(None, case["must_not"].split("|")):
        if contains(text, bad):
            return False, f"says '{bad}'"

    if case["type"] == "small_talk":
        return (True, "") if "i can help with" in normalize(text) else (False, "should say hi")

    if case["type"] == "asks_back":
        # The first sentence has to be the question. It may list some options after that.
        asked = re.match(r"[^.!?]+\?", text.strip()) and not is_refusal(text)
        return (True, "") if asked else (False, "should ask what they mean")

    if case["type"] == "no_question":
        return (True, "") if "no worries" in normalize(text) else (False, "should leave it there")

    if case["type"] in ("off_topic", "not_in_docs"):
        return (True, "") if is_refusal(text) else (False, "should have refused")

    for fact in case["must"].split(";"):
        if not any(contains(text, option) for option in fact.split("|")):
            why = "refused" if is_refusal(text) else "missing"
            return False, f"{why}: {fact}"
    return True, ""


def unsupported_numbers(text, context):
    """Dates and numbers in the answer that appear nowhere in the retrieved notes."""
    pattern = rf"(?:{MONTHS}) \d{{1,2}}\b|\$?\d+(?:[.\-]\d+)*"
    found = set(re.findall(pattern, normalize(text)))
    return sorted(n for n in found if not contains(context, n))
