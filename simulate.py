"""Two scripted agent runs against the same fake backend.

Task for both runs: "build a feature that needs full backend knowledge"
(a small API client that touches every table, uploads to storage, calls a
function, and signs users in).

Strategy A discovers the topology incrementally, one tool call per turn,
guesses the non-queryable auth configuration, fails at runtime, and needs a
developer to paste the real auth settings before a retry succeeds.

Strategy B fetches one compact manifest up front and writes correct code on
the first attempt.

Both runs are metered by the same ConversationLedger, so the comparison
isolates the effect of *how the agent learns the topology*.
"""

from __future__ import annotations

import json

from mock_backend import MockBackend
from token_meter import ConversationLedger, RunStats

SYSTEM_PROMPT = (
    "You are a coding agent working against a hosted backend. You can call "
    "tools to inspect the backend and you produce code as your final output. "
    "Every one of your turns is a stateless API call: the client re-sends "
    "the system prompt and the full conversation history each time. Be "
    "economical. When a run fails, read the error output, fix the code, and "
    "try again. If information is unavailable through tools, state your "
    "assumption explicitly before relying on it."
)

TASK = (
    "Build the 'workspace sync' feature: a client module that lists and "
    "creates records in every table of the backend, uploads attachments to "
    "the right storage bucket, invokes the notification function after each "
    "sync, and signs the user in first. It must match the real backend "
    "topology exactly -- schema, storage, functions, and the auth "
    "configuration (providers and JWT settings)."
)

# What Strategy A assumes when auth turns out to be non-queryable. It is a
# plausible default -- and wrong on every axis that matters at runtime.
GUESSED_AUTH: dict = {
    "providers": ["email"],
    "jwt": {
        "algorithm": "RS256",
        "access_ttl_seconds": 900,
        "refresh_ttl_seconds": 86400,
        "claims": ["sub"],
    },
    "require_email_verification": False,
    "anonymous_sign_in": True,
}


def write_client_code(table_names: list[str], auth: dict) -> str:
    """Deterministically render the client module the agent would produce.

    The same generator is used for every attempt so that code size (a big
    share of per-turn cost) is identical across strategies and attempts.
    """
    lines = [
        "# workspace_sync.py -- generated client module",
        "import json",
        "import urllib.request",
        "",
        f"AUTH_PROVIDERS = {auth['providers']!r}",
        f"JWT_ALGORITHM = {auth['jwt']['algorithm']!r}",
        f"ACCESS_TTL_SECONDS = {auth['jwt']['access_ttl_seconds']}",
        f"REFRESH_TTL_SECONDS = {auth['jwt']['refresh_ttl_seconds']}",
        f"JWT_CLAIMS = {auth['jwt']['claims']!r}",
        f"REQUIRE_EMAIL_VERIFICATION = {auth['require_email_verification']}",
        "",
        "def sign_in(client, provider, credentials):",
        "    assert provider in AUTH_PROVIDERS",
        "    return client.post('/api/auth/sign-in', "
        "{'provider': provider, **credentials})",
        "",
        "def upload_attachment(client, task_id, path):",
        "    return client.put(f'/storage/attachments/{task_id}', path)",
        "",
        "def notify(client, payload):",
        "    return client.post('/functions/send-notification', payload)",
        "",
    ]
    for table in table_names:
        singular = table.rstrip("s")
        lines.extend(
            [
                f"def list_{table}(client, limit=100):",
                f"    return client.get('/api/records/{table}?limit=' + str(limit))",
                "",
                f"def get_{singular}(client, record_id):",
                f"    return client.get('/api/records/{table}/' + record_id)",
                "",
                f"def create_{singular}(client, payload):",
                f"    return client.post('/api/records/{table}', payload)",
                "",
                f"def update_{singular}(client, record_id, patch):",
                f"    return client.patch('/api/records/{table}/' + record_id, patch)",
                "",
                f"def delete_{singular}(client, record_id):",
                f"    return client.delete('/api/records/{table}/' + record_id)",
                "",
            ]
        )
    return "\n".join(lines)


def run_incremental(backend: MockBackend) -> RunStats:
    """Strategy A: discover the topology one tool call at a time."""
    ledger = ConversationLedger(SYSTEM_PROMPT)
    ledger.add_user(TASK)

    # Turn 1: start mapping the backend.
    ledger.model_turn(
        "I need the full topology before writing code. Calling list_tables()."
    )
    ledger.add_tool_result("list_tables", backend.list_tables())

    # One full round-trip per table: the conversation grows every time.
    for name in backend.table_names():
        ledger.model_turn(
            f"Now calling describe_table({name!r}) to learn its columns."
        )
        ledger.add_tool_result(f"describe_table({name})", backend.describe_table(name))

    ledger.model_turn("Schema mapped. Calling list_buckets() for storage.")
    ledger.add_tool_result("list_buckets", backend.list_buckets())

    ledger.model_turn("Calling list_functions() for the edge functions.")
    ledger.add_tool_result("list_functions", backend.list_functions())

    # There is no tool for auth config -- the agent has to guess.
    first_attempt = write_client_code(backend.table_names(), GUESSED_AUTH)
    ledger.model_turn(
        "No discovery tool exposes the auth configuration, so I will assume "
        "email-only sign-in with RS256 tokens and short-lived sessions.\n\n"
        + first_attempt
    )

    # The guess is wrong; the run fails with an unstructured stack trace.
    ledger.add_tool_result("run_app", backend.simulate_run(GUESSED_AUTH))
    ledger.retries += 1

    # The error does not say what the correct settings are, so a developer
    # has to intervene and paste the real auth configuration.
    ledger.manual_interventions += 1
    ledger.add_user(
        "That failed because your auth assumptions are wrong. Here is the "
        "actual auth configuration, copied from the project dashboard:\n"
        + json.dumps(backend.auth_config(), indent=2)
    )

    # Retry: the whole grown conversation (plus the error and the pasted
    # config) is re-sent, and a second full code block is produced.
    second_attempt = write_client_code(backend.table_names(), backend.auth_config())
    ledger.model_turn(
        "Thanks -- rewriting the module with the real auth configuration: "
        "three providers, HS256, hour-long access tokens, verified email "
        "required.\n\n" + second_attempt
    )
    ledger.add_tool_result("run_app", backend.simulate_run(backend.auth_config()))

    return ledger.snapshot("A: incremental discovery")


def run_manifest(backend: MockBackend) -> RunStats:
    """Strategy B: fetch one compact manifest, then write the code once."""
    ledger = ConversationLedger(SYSTEM_PROMPT)
    ledger.add_user(TASK)

    # Turn 1: a single call returns the entire topology, auth included.
    ledger.model_turn(
        "Fetching the backend manifest first: one call covers schema, "
        "storage, functions, auth, and exit codes."
    )
    ledger.add_tool_result("get_manifest", backend.get_manifest())

    # Turn 2: write correct code in one attempt -- nothing was guessed.
    attempt = write_client_code(backend.table_names(), backend.auth_config())
    ledger.model_turn(
        "The manifest gives me everything, including the auth configuration, "
        "so no assumptions are needed.\n\n" + attempt
    )
    ledger.add_tool_result("run_app", backend.simulate_run(backend.auth_config()))

    # Turn 3: confirm the clean exit using the manifest's exit-code table.
    ledger.model_turn("Run finished with exit code 0 (ok, per the manifest). Done.")

    return ledger.snapshot("B: upfront manifest")


def format_report(a: RunStats, b: RunStats) -> str:
    """Render a plain-text comparison table plus the headline ratio."""
    rows = [
        ("total tokens sent", a.total_tokens_sent, b.total_tokens_sent),
        ("model turns", a.model_turns, b.model_turns),
        ("tool calls", a.tool_calls, b.tool_calls),
        ("retries", a.retries, b.retries),
        ("manual interventions", a.manual_interventions, b.manual_interventions),
    ]
    ratio = a.total_tokens_sent / b.total_tokens_sent

    label_w = max(len(r[0]) for r in rows)
    col_w = max(len(a.name), len(b.name), 12)
    sep = "-" * (label_w + 2 * col_w + 8)

    lines = [
        "How an agent learns backend topology: discovery vs. manifest",
        sep,
        f"{'metric':<{label_w}}  | {a.name:>{col_w}} | {b.name:>{col_w}}",
        sep,
    ]
    for label, va, vb in rows:
        lines.append(f"{label:<{label_w}}  | {va:>{col_w}} | {vb:>{col_w}}")
    lines.append(sep)
    lines.append(
        f"token ratio (A / B): {ratio:.2f}x -- the manifest strategy sends "
        f"{ratio:.2f} times fewer tokens for the same task."
    )
    return "\n".join(lines)


def run_comparison() -> str:
    backend = MockBackend()
    stats_a = run_incremental(backend)
    stats_b = run_manifest(backend)
    return format_report(stats_a, stats_b)
