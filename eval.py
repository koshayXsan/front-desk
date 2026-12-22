"""Score the bot on eval_set.csv.

python eval.py                     dev questions (use these while changing things)
python eval.py --split test        held-out questions (only for final numbers)
python eval.py --retrieval-only    check search alone, no answers
python eval.py --bot new           score the FastAPI/Postgres version in server/
python eval.py --bot new --ids d41,d42 --repeat 5   just these questions, 5 times each
"""
import argparse
import csv
import time
from collections import defaultdict
from pathlib import Path

from grading import contains, grade, unsupported_numbers


class OldBot:
    last = None

    def __init__(self):
        import rag
        rag.DEBUG = False
        self.rag, self.name = rag, rag.MODEL
        self.col = rag.build_index(rag.load_docs())

    def search(self, question):
        hits = self.rag.search(self.col, question)
        return [(text, meta["source"]) for text, meta, dist in hits if dist < self.rag.MAX_DIST]

    def answer(self, question, before=""):
        return self.rag.answer(self.col, question)[0]


class NewBot:
    def __init__(self):
        from server import chat, config, db, llm
        from server.ingest import DOCS, parse
        from server.search import search
        # The quiz names files in docs/. A crawled page with the same link counts as that file.
        self.names = {parse(p.read_text(encoding="utf-8"))[1]: p.name for p in DOCS.glob("*.txt")}
        self.chat, self.llm, self._search = chat, llm, search
        self.conn = db.connect()
        self.conn.autocommit = True
        self.name = f"{config.chat_model()}, {config.SEARCH_MODE} search"

    def _retry(self, func, *args):
        """The free Gemini tier limits requests per minute, so wait and try again."""
        for _ in range(6):
            try:
                return func(*args)
            except self.llm.RateLimited:
                print("      (rate limited, waiting 20s)")
                time.sleep(20)
        return func(*args)

    def search(self, question):
        return [(h["text"], self.names.get(h["url"], h["source"]))
                for h in self._retry(self._search, self.conn, question)]

    def answer(self, question, before=""):
        history = [{"role": "user", "content": before}] if before else []
        self.last = self._retry(self.chat.ask, self.conn, question, history)
        return self.last.text


def load_cases(split, path="eval_set.csv"):
    with open(path, newline="", encoding="utf-8") as f:
        cases = list(csv.DictReader(f))
    return [c for c in cases if split in ("all", c["split"])]


def pct(n, total):
    return f"{n}/{total} ({n / total:.0%})" if total else "n/a"


def explain(case, reply):
    """Was the answer in the text the model was given? Tells a search problem from a model one."""
    given = "\n".join(h["text"] for h in reply.hits)
    print(f"      searched: {reply.query}")
    for fact in filter(None, case["must"].split(";")):
        there = any(contains(given, option) for option in fact.split("|"))
        print(f"      '{fact}' was {'IN' if there else 'NOT in'} the text the model was given")
    folder = Path("crawl_pages")
    folder.mkdir(exist_ok=True)
    (folder / f"fail_{case['id']}.txt").write_text(
        f"asked: {case['question']}\nsearched: {reply.query}\nstatus: {reply.status}\n"
        f"answered: {reply.text}\n\n" + "\n\n".join(
            f"[{i}] {h['source']}\n{h['text']}" for i, h in enumerate(reply.hits, 1)),
        encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=["dev", "test", "all"], default="dev")
    parser.add_argument("--bot", choices=["old", "new"], default="old")
    parser.add_argument("--retrieval-only", action="store_true")
    parser.add_argument("--save", help="write every answer to this CSV")
    parser.add_argument("--repeat", type=int, default=1,
                        help="ask each question this many times, to catch unreliable answers")
    parser.add_argument("--ids", help="only these question ids, like d41,d42")
    args = parser.parse_args()

    bot = NewBot() if args.bot == "new" else OldBot()
    cases = load_cases("all" if args.ids else args.split)
    if args.ids:
        cases = [c for c in cases if c["id"] in args.ids.split(",")]
    cases = [c for c in cases for _ in range(args.repeat)]
    by_type = defaultdict(list)
    found, unsupported, rows = [], 0, []
    start = time.time()

    for case in cases:
        kept = bot.search(case["question"])

        retrieved = ""
        if case["source"] and not case["before"]:  # follow-ups are searched after a rewrite
            retrieved = any(src in case["source"].split("|") for _, src in kept)
            found.append(retrieved)
            if not retrieved:
                print(f"SEARCH MISS  {case['id']}  {case['question']}")
        if args.retrieval_only:
            continue

        text = bot.answer(case["question"], case["before"])
        ok, reason = grade(case, text)
        by_type[case["type"]].append(ok)
        # A follow-up is searched after a rewrite, so check against what the model really read.
        read = [h["text"] for h in bot.last.hits] if bot.last else [t for t, _ in kept]
        context = "\n".join(read) + f"\n562-985-5471\n{case['question']}"
        extra = unsupported_numbers(text, context)
        unsupported += bool(extra)

        print(f"{'PASS' if ok else 'FAIL'}  {case['id']}  {case['question']}")
        if not ok:
            print(f"      {reason}\n      got: {text[:200]}")
            if bot.last:
                explain(case, bot.last)
        if extra:
            print(f"      check these numbers, not in the notes: {', '.join(extra)}")
        rows.append({**case, "answer": text, "passed": ok, "reason": reason,
                     "right_doc_found": retrieved, "unsupported": " ".join(extra)})

    print(f"\n--- {args.split} split, {len(cases)} questions, {time.time() - start:.0f}s ---")
    print(f"right doc found:      {pct(sum(found), len(found))}")
    if args.retrieval_only:
        return

    print(f"model:                {bot.name}")
    for kind, results in sorted(by_type.items()):
        print(f"{kind + ':':<22}{pct(sum(results), len(results))}")
    print(f"overall:              {pct(sum(r['passed'] for r in rows), len(rows))}")
    print(f"unsupported numbers:  {pct(unsupported, len(rows))}  (lower is better)")

    if args.save and rows:
        with open(args.save, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)


if __name__ == "__main__":
    main()
