# Front Desk

[![CI](https://github.com/koshayXsan/front-desk/actions/workflows/ci.yml/badge.svg)](https://github.com/koshayXsan/front-desk/actions/workflows/ci.yml)

**Try it: https://front-desk-umber.vercel.app**

A chatbot that answers CSULB student questions (deadlines, dropping classes, tuition, financial aid,
parking, housing) from about 220 public CSULB pages, and links to the page each answer came from.

> Unofficial student project. Answers can be wrong or out of date. Always check
> [csulb.edu](https://www.csulb.edu) for official information.

## How it works

**When someone asks a question**

```mermaid
flowchart LR
    Q([Question]) --> R["Rewrite follow-ups<br/><i>gemini-3.1-flash-lite</i>"]
    R --> S["Search by words and meaning<br/><i>Postgres + gemini-embedding-2</i>"]
    S --> G["Write the answer<br/><i>gemini-3.1-flash-lite</i>"]
    G --> A([Answer + links])
    G -. busy or stuck .-> B["Backup<br/><i>gemini-3.5-flash-lite</i>"]
    B --> A
    G -- not in the pages --> P[Power Automate] --> T([Teams message])
```

**How the pages and the code stay up to date**

```mermaid
flowchart LR
    C([csulb.edu]) -- every Monday --> K["Crawler<br/><i>GitHub Actions</i>"] --> D[("Postgres<br/><i>Neon</i>")]
    X([Push to GitHub]) --> I["CI: lint + tests<br/><i>GitHub Actions</i>"] --> M[Merge to main] --> V(["Live site<br/><i>Vercel</i>"])
```

1. **Crawler** reads chosen sections of csulb.edu, follows robots.txt (10 seconds between pages) and
   only updates pages that changed.
2. **Follow-ups** like "what about for grad students" are rewritten into a full question first.
3. **Hybrid search** ranks text by keywords (Postgres full-text) and by meaning (embeddings), then
   combines both lists with reciprocal rank fusion.
4. **Gemini** answers from the top results only, and says when the answer isn't there.
5. **Links** come from the database. The model only picks which numbered notes it used, so it can't
   make up a source.

If the free embedding limit runs out, search falls back to keywords, so the bot gets a bit worse
instead of going down. If the main Gemini model is busy, a second one writes the answer.

**Built with:** FastAPI, Postgres + pgvector (Neon), Gemini, Vercel, GitHub Actions, Power Automate

## Admin page and alerts

`/admin` (password protected) shows what people ask, what the bot couldn't answer, what got marked
wrong, and what changed on csulb.edu. When the bot can't answer, or someone clicks "No" under an
answer, a Power Automate flow posts it to Teams.

Student IDs and emails are removed before a question is saved or sent to the model. IP addresses are
never stored.

## Testing

**Unit tests** check the code, with a fake model so they're free and give the same result every time.
GitHub Actions runs them on every push, against a temporary Postgres database. Merging to `main`
deploys to Vercel.

**The eval** checks the answers, with the real model. I run it by hand when I change the search, the
prompts or the model, because it uses up the free daily limit.

`eval_set.csv` has questions with known answers. Some should be refused, and some are real messages
with typos, like "minum reqiremnt for it". 20 questions are held back and not used for tuning.

| Version | Dev questions right | Right page found |
|---|---|---|
| Old: Llama 3.1 8B + Chroma | 37/40 | 31/33 |
| New: Gemini + hybrid search | 40/40 | 33/33 |

Both were run on the same 40 questions and the same 10 hand-made notes. I wrote those questions from
the notes, so they are easier than real ones. Scores on the crawled pages will go here once every
page has its embeddings.

```bash
pytest                                        # unit tests
python eval.py                                # dev questions
python eval.py --split test                   # held-out questions, for final numbers only
python eval.py --ids d41 --repeat 5           # same question 5 times, to catch unreliable answers
```

## Run it

Needs Python 3.12+, a Postgres database with pgvector and a Gemini API key.

```bash
cp .env.example .env                  # then fill it in
pip install -r requirements-dev.txt
python -m server.db                   # create the tables
python -m server.crawl                # read the pages, about 45 minutes
uvicorn server.main:app --reload      # http://localhost:8000
```

To add a topic, add a line to `server/sections.py`.

## Things I ran into

- **My eval was passing wrong answers.** It only checked if the expected text appeared anywhere, so
  "I don't know, call 562-985-5471" passed a question whose answer was 5.
- **Two terms, same headings.** The tuition page lists Spring and Fall 2027 fees under identical
  headings, so the bot could have quoted the wrong year. Each piece of text now keeps its term.
- **"I don't know" when it did know.** A messy follow-up failed. The logs showed that the rewrite and
  the search were both right, and the model was being too careful, so I fixed the prompt.
- **Students and CSULB use different words.** "Masters tuition" fails on keywords alone because the
  page says "Graduate and Post-Baccalaureate".

## Limits

- It only knows the sections it crawls, and can be up to a week behind csulb.edu.
- A wrong answer that nobody marks as wrong isn't caught.
- Free tiers limit it to a few hundred questions a day.

The first version (Streamlit, Chroma, Ollama) is in the Git history, before pull request #3.
