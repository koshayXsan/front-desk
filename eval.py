"""Score the bot on eval_set.csv.

python eval.py                     dev questions (use these while changing things)
python eval.py --split test        held-out questions (only for final numbers)
python eval.py --retrieval-only    check search alone, no answers
python eval.py --bot new           score the FastAPI/Postgres version in server/
"""
import argparse
import csv
import time
from collections import defaultdict

from grading import grade, unsupported_numbers


class OldBot:
    def __init__(self):
        import rag
        rag.DEBUG = False
        self.rag, self.name = rag, rag.MODEL
        self.col = rag.build_index(rag.load_docs())

    def search(self, question):
        hits = self.rag.search(self.col, question)
        return [(text, meta["source"]) for text, meta, dist in hits if dist < self.rag.MAX_DIST]

    def answer(self, question):
        return self.rag.answer(self.col, question)[0]


class NewBot:
    def __init__(self):
        from server import chat, config, db, llm
        from server.search import search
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
        return [(h["text"], h["source"]) for h in self._retry(self._search, self.conn, question)]

    def answer(self, question):
        return self._retry(self.chat.ask, self.conn, question).text


def load_cases(split, path="eval_set.csv"):
    with open(path, newline="", encoding="utf-8") as f:
        cases = list(csv.DictReader(f))
    return [c for c in cases if split in ("all", c["split"])]


def pct(n, total):
    return f"{n}/{total} ({n / total:.0%})" if total else "n/a"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--split", choices=["dev", "test", "all"], default="dev")
    parser.add_argument("--bot", choices=["old", "new"], default="old")
    parser.add_argument("--retrieval-only", action="store_true")
    parser.add_argument("--save", help="write every answer to this CSV")
    args = parser.parse_args()

    bot = NewBot() if args.bot == "new" else OldBot()
    cases = load_cases(args.split)
    by_type = defaultdict(list)
    found, unsupported, rows = [], 0, []
    start = time.time()

    for case in cases:
        kept = bot.search(case["question"])

        retrieved = ""
        if case["source"]:
            retrieved = any(src in case["source"].split("|") for _, src in kept)
            found.append(retrieved)
            if not retrieved:
                print(f"SEARCH MISS  {case['id']}  {case['question']}")
        if args.retrieval_only:
            continue

        text = bot.answer(case["question"])
        ok, reason = grade(case, text)
        by_type[case["type"]].append(ok)
        context = "\n".join(t for t, _ in kept) + f"\n562-985-5471\n{case['question']}"
        extra = unsupported_numbers(text, context)
        unsupported += bool(extra)

        print(f"{'PASS' if ok else 'FAIL'}  {case['id']}  {case['question']}")
        if not ok:
            print(f"      {reason}\n      got: {text[:200]}")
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
