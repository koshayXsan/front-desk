"""Show recent questions and what the bot did with them.

python -m server.recent          last 10
python -m server.recent 30       last 30
"""
import sys

from server import db


def recent(conn, n=10):
    return conn.execute(
        "SELECT asked_at, question, search_query, status, answer, feedback, latency_ms "
        "FROM questions ORDER BY asked_at DESC LIMIT %s", (n,)).fetchall()


if __name__ == "__main__":
    with db.connect() as conn:
        for r in recent(conn, int(sys.argv[1]) if len(sys.argv) > 1 else 10):
            print(f"{r['asked_at']:%b %d %H:%M}  {r['status']}  {r['latency_ms']}ms"
                  f"{'  marked wrong' if r['feedback'] == -1 else ''}")
            print(f"  asked:    {r['question']}")
            print(f"  searched: {r['search_query']}")
            print(f"  answered: {r['answer'][:300]}\n")
