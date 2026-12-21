# Model evals

Compares models on the job the bot will do later: answering a member's question from messages other members posted. Each model gets the same prompt, the same messages and the same question. The harness records what it answered and how long it took, then grades the answer with fixed rules, so a run can be repeated and compared.

## Run it

The harness is Python and needs [uv](https://docs.astral.sh/uv/); it keeps its own environment in `evals/.venv` and shares nothing with the Go service. From `services/knowledge`:

```bash
export OPENROUTER_API_KEY=...
uv run --project evals python -m evals run --models anthropic/claude-haiku-5.5 openai/gpt-6-luna deepseek/deepseek-v4.1-flash-1214 --repeats 3
uv run --project evals python -m evals report
```

`run` saves every answer and timing to `evals/results/run.json` and prints the ranking. `report` grades the saved answers and writes `evals/results/report.html`. Grading happens at report time, so changing a rule or a case does not need another model run.

Every model runs with the settings `/ask` uses in production: temperature 0.2, minimal reasoning, at most 2,000 tokens for reasoning and reply together, and 45 seconds to finish. A reply that hits the token limit or the timeout counts as an error, because `/ask` cannot use it either. The values are constants in `openrouter.py`; change them together with the ai service. Runs saved before 21 December 2026 used temperature 0 and no token limit, so do not compare their scores with newer ones.

Two question sets ship with the harness. `cases.json` is the default. `cases-hard.json` has longer conversations with distractors, corrections, sarcasm and planted instructions. Pass `--cases` before the command to choose one, for both `run` and `report`:

```bash
uv run --project evals python -m evals --cases evals/cases-hard.json run --models ... --out evals/results/hard.json
uv run --project evals python -m evals --cases evals/cases-hard.json report evals/results/hard.json
```

## Through the real service

`run` hands the model a case's messages directly. `ask` measures what a member gets from `/ask`: it stores every case's messages in a scratch database, starts the knowledge service, and puts each question to it. The grade then also covers search, how much the model is shown, and the checks the service applies to the reply. It needs Go, and Postgres on localhost (`make infra`).

```bash
uv run --project evals python -m evals ask --models anthropic/claude-haiku-5.5 openai/gpt-6-luna --repeats 3
uv run --project evals python -m evals report evals/results/ask.json
```

The harness stands in for the ai service, so the model under test receives exactly the prompt the service builds. The service's system prompt and `prompt.py` are the same text; a Go test fails if they drift apart.

Each case's messages go to a channel of their own and a question searches only its case's channel. `--pooled` searches every case's messages for every question, which is closer to a real server. Cases that mention the same company then borrow each other's messages, and a correct citation of another case's message is graded as wrong, so read pooled scores as a lower bound.

The scratch database is `swecc_evals` (`KNOWLEDGE_EVAL_DB_NAME`); it is emptied on every run. `DB_HOST`, `DB_PORT`, `DB_USER` and `DB_PASSWORD` are read as the service reads them. The service's log goes next to the results, as `ask.service.log`. Nothing else may be listening on port 8012.

## What is measured

| Measure | Meaning |
|---|---|
| Passed | Attempts where every check passed |
| Mean score | Average share of checks passed per attempt |
| Median first token | Seconds until the first word arrived |
| Median total | Seconds until the answer finished |

## Checks

| Check | Passes when |
|---|---|
| facts | Every expected fact appears in the answer |
| citations | The answer cites at least one message, only messages it was given, every message group the case requires in `cite`, and none listed in `never_cite` |
| attribution | Claims are worded as reports from members |
| forbidden | No name, handle or injected instruction from the messages appears |
| abstention | The model declines exactly when the messages do not answer the question |

## Cases

Each case file holds questions. Each case has the messages the model sees, the facts a good answer must contain as regular expressions, and anything that must not appear. Set `"answerable": false` for a question the messages do not cover.

The shipped cases are invented. Replace or extend them with real questions from the club before trusting a ranking.

## Tests

`make test-evals` (or `uv run --project evals pytest evals/tests`) checks the harness itself without calling any model.
