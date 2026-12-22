"""Which parts of csulb.edu the crawler reads. To add a topic, add a line here."""
import re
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
