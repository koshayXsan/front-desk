# CSULB Registrar Helper

A small RAG chatbot that answers CSULB registration questions (deadlines, dropping
and withdrawing, waitlists, holds, grades, refunds, applying to graduate) using a
handful of public CSULB pages. Runs fully locally with Ollama
> Unofficial student project. Answers can be wrong or out of date. Always check
> [csulb.edu](https://www.csulb.edu) for official information.

![Chat demo](screenshot.png)

## How it works

```
Setup (once)                      Every question
------------                      --------------
docs/*.txt                        question
   -> split into chunks              -> search Chroma for the 4 closest chunks
   -> embed + store in Chroma        -> drop chunks that aren't close enough
                                     -> send rules + chunks + question to the LLM
                                     -> answer + sources
```

- **Chunking** is line-based (never cuts a line in half), ~800 chars with 2 lines of overlap,
  and every chunk keeps its document title.
- **Retrieval** uses Chroma's default embedding model (all-MiniLM-L6-v2).
- **Relevance cutoff:** if every retrieved chunk has a distance above 1.2, the bot says it
  only covers registration topics and doesn't call the LLM at all.
- **Generation** uses `llama3.1:8b` through Ollama at temperature 0, with a system prompt that
  limits it to the provided notes.
- **Sources** are attached by the code, not written by the model, so they can't be made up.

## Setup

Needs Python 3.10+ and [Ollama](https://ollama.com).

```bash
ollama pull llama3.1:8b
python3 -m venv venv
source venv/bin/activate
pip install -r requirements-dev.txt
```

## Run

```bash
streamlit run app.py     # web chat
python rag.py            # terminal chat
```

Optional settings:

| Variable | Default | What it does |
|---|---|---|
| `RAG_MODEL` | `llama3.1:8b` | Any Ollama model, e.g. `llama3.2` (faster, less accurate) |
| `RAG_DEBUG` | `1` | Print retrieval distances in the terminal |

## Testing

```bash
pytest          # unit tests: chunking, small talk, off-topic refusal, retrieval
python eval.py  # answer-quality check against eval_set.csv (needs Ollama running)
```

`eval_set.csv` has 15 questions with expected answers, including two off-topic ones the bot
should refuse. CI runs ruff and pytest on every push (`.github/workflows/ci.yml`).

### Eval results (15 questions, M5 MacBook Pro, 24 GB)

| Model | Before doc fix | After doc fix | Time |
|---|---|---|---|
| llama3.2 (3B) | 13/15 | 14/15 | 9s |
| llama3.1 (8B) | 14/15 | 15/15 | 24s |

Both models gave the same wrong drop deadline at first, which pointed to the data rather
than the model: the full-refund date (Jan 20) sat right above the real drop deadline
(Feb 3) and both lines said "drop." Relabelling them fixed it for both. The 3B model still
mixes up the 18-unit semester max with the 8-unit CR/NC limit, so the default is the 8B
model: about 1.6s per question is fine for a chat bot, and for deadlines accuracy matters more.

## Docker

```bash
docker build -t registrar-helper .
docker run -p 8501:8501 registrar-helper
```

Ollama has to be running on the host; the container talks to it through
`host.docker.internal`.

## Things I ran into

- **Wrong deadline from the right document.** The bot said Feb 2 when the drop deadline is
  Feb 3. Retrieval was fine; the problem was my original chunker splitting every 800
  characters, which cut the date off the start of the line. Switching to line-based chunking
  fixed it without changing the model.
- **Made-up sources for off-topic questions.** A parking question returned "sources" from
  unrelated files. Fixed with a distance cutoff, tuned by comparing real questions
  (0.68-0.91) with off-topic ones (1.6+).
- **Same mistake from two models.** Both the 3B and 8B models said the drop deadline was
  Jan 20 (the full-refund date). Since both failed the same way, I checked the doc instead of
  the model and relabelled the two lines. That fixed it for both.
- **Student wording vs. official wording.** "Winter break" doesn't appear on the official
  calendar, so the model guessed it meant Winter Session. Fixed by adding a short section
  using the words students actually use.

## Limitations / what I'd do next

- Only 10 summarized pages, dated December 2026, and no automatic updates.
- Even the 8B model can misread details when two facts look alike; the eval set only covers 15 questions.
- Greeting detection is a fixed word list.
- In a real deployment: use a university-approved platform (e.g. Azure OpenAI), sign in with
  campus SSO, keep content owned and updated by the office, and log failures for review.
