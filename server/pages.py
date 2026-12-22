"""Turn a web page into clean text and chunks. No network or database here."""
import re

from bs4 import BeautifulSoup, NavigableString, Tag

CHUNK_SIZE = 800
JUNK = ("script, style, noscript, template, iframe, svg, form, nav, aside, .breadcrumb, "
        ".region-sidebar-first, .region-sidebar-second, .visually-hidden, .sr-only")
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
BLOCKS = HEADINGS | {"p", "div", "section", "article", "main", "ul", "ol", "li", "table", "dl", "dt",
                     "dd", "blockquote", "figure", "figcaption", "header", "footer", "details",
                     "summary", "address", "hr", "pre", "fieldset", "button"}


TERM = re.compile(r"^#+ (spring|summer|fall|winter)( semester| session)? 20\d\d:?$", re.IGNORECASE)
PERSON = re.compile(r"^(- )?[A-Z][\w'-]+ .{0,100}\b[a-z'-]+\.[a-z'-]+@csulb\.edu\)?$", re.IGNORECASE)


def heading_level(line):
    m = re.match(r"(#{1,6}) ", line)
    return len(m[1]) if m else 0


def clean(text):
    return re.sub(r"\s+", " ", text.replace("\u200b", "")).strip()


def table_lines(table):
    """'Term: Spring; Fee: $10' keeps every value next to its column name."""
    rows = []
    for tr in table.find_all("tr"):
        cells = tr.find_all(["th", "td"])
        rows.append((all(c.name == "th" for c in cells), [clean(c.get_text(" ")) for c in cells]))
    rows = [r for r in rows if any(r[1])]
    if not rows:
        return []
    has_header = len(rows) > 1 and (rows[0][0] or table.find("thead") is not None)
    header = rows[0][1] if has_header else []
    lines = []
    for _, cells in rows[1:] if has_header else rows:
        if len(cells) == len(header):
            pairs = [f"{h}: {c}" if h else c for h, c in zip(header, cells, strict=True) if c]
            lines.append("- " + "; ".join(pairs))
        else:
            lines.append("- " + " | ".join(c for c in cells if c))
    return lines


def walk(el, out):
    """Write one line per heading, paragraph, list item or table row."""
    if el.name in HEADINGS:
        if text := clean(el.get_text(" ")):
            out.append("#" * int(el.name[1]) + f" {text}")
        return
    if el.name == "table":
        out.extend(table_lines(el))
        return

    start, inline = len(out), []

    def flush():
        if text := clean("".join(inline)):
            out.append(text)
        inline.clear()

    for child in el.children:
        if isinstance(child, Tag):
            if child.name in BLOCKS or child.find(list(BLOCKS)):
                flush()
                walk(child, out)
            elif child.name == "br":
                inline.append(" ")
            else:
                inline.append(child.get_text())
        elif type(child) is NavigableString:  # skips HTML comments
            inline.append(str(child))
    flush()
    if el.name == "li" and len(out) > start and not out[start].startswith(("- ", "#")):
        out[start] = "- " + out[start]


def page_links(html):
    return [a["href"] for a in BeautifulSoup(html, "html.parser").find_all("a", href=True)]


def page_text(html):
    """Returns (title, text) of the main part of the page."""
    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find("h1")
    title = clean(h1.get_text(" ")) if h1 else ""
    if not title and soup.title:
        title = clean(soup.title.get_text()).split(" | ")[0]

    # Use the main part even if it's nearly empty. Falling back to the whole page then would
    # save the site menu as if it were the answer.
    mains = [m for m in soup.select("main, [role=main], #main-content") if m.get_text(strip=True)]
    main = max(mains, key=lambda m: len(m.get_text()), default=None)
    if main is None:
        main = soup.body or soup
        for el in main.find_all(["header", "footer"], recursive=False):
            el.decompose()
    for el in main.select(JUNK):
        el.decompose()

    # "Email us" is useless without the address behind it
    for a in main.find_all("a", href=re.compile(r"^(mailto|tel):", re.IGNORECASE)):
        target = a["href"].split(":", 1)[1].split("?")[0].strip()
        shown = a.get_text().lower()
        is_email = a["href"].lower().startswith("mailto")
        missing = target.lower() not in shown if is_email else len(re.sub(r"\D", "", shown)) < 7
        if missing:
            a.append(f" ({target})")

    lines = []
    walk(main, lines)
    kept = []
    for line in lines:
        is_title = heading_level(line) and line.lstrip("# ") == title
        if not is_title and not (kept and line == kept[-1]):
            kept.append(line)
    return title, "\n".join(nest_terms(drop_staff(kept)))


def sections_of(lines):
    """Split into [heading, line, line...] groups. The first group may have no heading."""
    groups = [[]]
    for line in lines:
        if heading_level(line):
            groups.append([])
        groups[-1].append(line)
    return groups


def drop_staff(lines):
    """Remove lists of employees: students need office contacts, not every worker's name."""
    out = []
    for group in sections_of(lines):
        head = group[0] if group and heading_level(group[0]) else ""
        body = group[1:] if head else group
        people = [x for x in body if PERSON.match(x)]
        if len(people) >= 3:
            body = [x for x in body if x not in people and not x.startswith("VACANT")]
        # "## Painters" followed by "Pat Lee Painter", "Sam Diaz Painter"
        job = head.rstrip("s").split(" ")[-1]
        if head.endswith("s") and body and all(
                x.startswith("VACANT") or (x.endswith(" " + job) and len(x) < 80) for x in body):
            continue
        if body or not people:
            out += [head, *body] if head else body
    return out


def nest_terms(lines):
    """CSULB often puts "Spring 2027" and the headings under it at the same level. Move those
    headings one level down, so "Undergraduate Fees" is known to be the Spring 2027 one."""
    groups = sections_of(lines)
    # only a bare term heading, with another heading right below it, is a parent
    terms = [i for i, g in enumerate(groups[:-1]) if len(g) == 1 and TERM.match(g[0])]
    seen = set()
    for n, i in enumerate(terms):
        last = i == terms[-1]
        top = heading_level(groups[i][0])
        for g in groups[i + 1: len(groups) if last else terms[n + 1]]:
            # the last term ends at the first heading the earlier terms didn't have
            if last and seen and g[0].lstrip("# ") not in seen:
                break
            seen.add(g[0].lstrip("# "))
            level = heading_level(g[0])
            if level >= top:
                g[0] = "#" * min(level + 1, 6) + " " + g[0].lstrip("# ")
    return [line for g in groups for line in g]


def split_long(line, size):
    """Break a very long paragraph between sentences."""
    parts, cur = [], ""
    for sentence in re.split(r"(?<=[.!?]) (?=[A-Z])", line):
        if cur and len(cur) + len(sentence) > size:
            parts.append(cur)
            cur = ""
        cur = f"{cur} {sentence}".strip()
    return [*parts, cur] if cur else parts


def chunk_page(title, text, size=CHUNK_SIZE):
    """Whole lines, ~size characters. Each chunk starts with the page title and the headings it's
    under, like "Spring 2027 > Undergraduate Fees", so a price never loses its term."""
    chunks, cur = [], []
    path = {}  # heading level -> text

    def flush():
        if cur:
            where = " > ".join(path[level] for level in sorted(path))
            chunks.append("\n".join(filter(None, [title, where, *cur])))
            cur.clear()

    for raw in text.splitlines():
        if level := heading_level(raw):
            flush()
            path = {k: v for k, v in path.items() if k < level}
            path[level] = raw.lstrip("# ")
            continue
        for line in split_long(raw, size) if len(raw) > size else [raw]:
            if cur and sum(len(x) + 1 for x in cur) + len(line) > size:
                flush()
            cur.append(line)
    flush()
    return merge_small(chunks, title, size)


def merge_small(chunks, title, size):
    """Join short neighbours, so a page of tiny sections isn't dozens of tiny chunks."""
    merged = []
    for c in chunks:
        body = c.removeprefix(title + "\n")
        if merged and len(merged[-1]) + len(body) < size // 2:
            merged[-1] += "\n" + body
        else:
            merged.append(c)
    return merged
