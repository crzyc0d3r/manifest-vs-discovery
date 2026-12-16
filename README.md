# Backend manifests vs. tool discovery

Compare how many tokens a coding agent spends discovering a backend
step by step with the cost of supplying a manifest up front. The offline
simulation is deterministic and draws on [InsForge](https://github.com/InsForge/InsForge).

## The problem

Chat-completion APIs are stateless: on every model turn the client re-sends
the system prompt plus the **entire conversation so far**. If an agent maps a
backend incrementally -- `list_tables`, then one `describe_table` per table,
then buckets, then functions -- each answer is appended to the conversation
and re-sent on every later turn. A session of *n* growing turns therefore
costs roughly quadratically in *n*, not linearly.

It gets worse when some information is not queryable at all. In this
simulation there is deliberately no tool that returns the auth configuration.
The discovery-based agent has to guess it, ships code with the wrong JWT
algorithm and provider list, hits an unstructured runtime stack trace, and
needs a human to paste the real settings before a retry -- one more full
round-trip carrying the entire grown conversation, plus a second full code
block.

The alternative is context engineering for backends: expose the complete
topology (auth, schema, storage, functions) in **one compact machine-readable
manifest** of a few hundred tokens, plus structured exit codes so failures
map to causes without guessing. The agent fetches it once, up front, and
writes correct code on the first attempt.

Both strategies here run against the same in-memory fake backend, produce the
same generated code, and are metered by the same ledger. The only variable is
*how the agent learns the topology* -- and that alone yields roughly a 3x
difference in tokens sent, zero retries, and zero manual interventions for
the manifest strategy. That is the same shape as the source case study behind
InsForge, where an identical app build dropped from about 10.4M tokens with
10 manual interventions to about 3.7M tokens with none.

## Code map

| File | Responsibility |
| --- | --- |
| `mock_backend.py` | In-memory fake backend: tables, auth config, storage buckets, edge functions. Exposes incremental discovery tools (no auth tool, on purpose) and `get_manifest()` returning one compact JSON document with structured exit codes. |
| `token_meter.py` | `estimate_tokens` (about 4 chars per token) and `ConversationLedger`, which models the cost driver: every model turn re-sends system prompt + full history, accumulating total tokens sent, turns, and tool calls. |
| `simulate.py` | The two scripted agent runs (Strategy A: incremental discovery with a failed auth guess and a manual intervention; Strategy B: one manifest fetch, one correct attempt) and the plain-text comparison report. |
| `main.py` | Entry point: runs both strategies and prints the report. |
| `requirements.txt` | Empty on purpose -- standard library only. |

## Data flow

![Backend manifests vs. tool discovery · Architecture and data flow](docs/architecture.svg)

## Run it

```
pip install -r requirements.txt   # optional -- it is a no-op, stdlib only
python main.py
```

Requires Python 3.10+. The run is fully deterministic: you get identical
numbers every time.

## Sample output

The exact figures are stable across runs; the shape looks like this, with the
ratio landing around 3x:

```
How an agent learns backend topology: discovery vs. manifest
----------------------------------------------------------------------
metric                |  A: incremental discovery |  B: upfront manifest
----------------------------------------------------------------------
total tokens sent     |                      ~9000 |                ~3000
model turns           |                         11 |                    3
tool calls            |                         11 |                    2
retries               |                          1 |                    0
manual interventions  |                          1 |                    0
----------------------------------------------------------------------
token ratio (A / B): ~3x -- the manifest strategy sends ~3 times fewer
tokens for the same task.
```
