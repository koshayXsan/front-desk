"""Which parts of csulb.edu the crawler reads. To add a topic, add a line here."""
import re
from datetime import date
from typing import NamedTuple


class Section(NamedTuple):
    name: str
    paths: tuple       # start pages; links are only followed underneath these
    max_pages: int = 80


SECTIONS = [
    Section("registration", ("/student-records", "/enrollment-services")),
    Section("financial aid", ("/financial-aid-and-scholarships",)),
    Section("parking", ("/parking-and-transportation-services",), 40),
    Section("housing", ("/student-affairs/student-housing",), 50),
    Section("international", ("/international/current-students",), 40),
    Section("calendar", ("/academic-affairs/academic-affairs-calendar",), 3),
]

# Old news and staff pages. They make search worse and don't help students.
SKIP = re.compile(r"/(article|articles|news|events|node|annual-report)(/|$)"
                  r"|-news(/|$)|faculty-and-staff|meet-the-|conference-services|employment-opportunities")


def skip(path, today=None):
    """True for pages the bot shouldn't read."""
    if SKIP.search(path):
        return True
    # "fall-2019-major-specific-degree-requirements": old years would only confuse the bot
    m = re.search(r"/(?:fall|spring|summer)-(20\d\d)-major", path)
    today = today or date.today()
    school_year = today.year if today.month >= 8 else today.year - 1
    return bool(m) and int(m[1]) < school_year
