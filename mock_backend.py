"""An in-memory fake backend used by the simulation.

The backend exposes its topology in two very different ways:

1. Incremental discovery tools: ``list_tables()``, ``describe_table(name)``,
   ``list_buckets()``, ``list_functions()``. Each call returns one slice of
   the picture. Deliberately, there is NO tool that returns the auth
   configuration -- it models information that simply is not queryable at
   runtime, so an agent relying on discovery alone has to guess it.

2. ``get_manifest()``: a single compact JSON document that covers everything
   at once -- tables, auth, storage, functions, and structured exit codes --
   so an agent never has to guess or probe.

Everything is deterministic and lives in memory; nothing touches the network.
"""

from __future__ import annotations

import json

_TABLES: dict[str, list[dict[str, str]]] = {
    "users": [
        {"name": "id", "type": "uuid", "constraints": "primary key"},
        {"name": "email", "type": "text", "constraints": "unique, not null"},
        {"name": "display_name", "type": "text", "constraints": ""},
        {"name": "role", "type": "text", "constraints": "default 'member'"},
        {"name": "created_at", "type": "timestamptz", "constraints": "default now()"},
    ],
    "projects": [
        {"name": "id", "type": "uuid", "constraints": "primary key"},
        {"name": "owner_id", "type": "uuid", "constraints": "references users(id)"},
        {"name": "title", "type": "text", "constraints": "not null"},
        {"name": "status", "type": "text", "constraints": "default 'active'"},
        {"name": "created_at", "type": "timestamptz", "constraints": "default now()"},
    ],
    "tasks": [
        {"name": "id", "type": "uuid", "constraints": "primary key"},
        {"name": "project_id", "type": "uuid", "constraints": "references projects(id)"},
        {"name": "assignee_id", "type": "uuid", "constraints": "references users(id)"},
        {"name": "title", "type": "text", "constraints": "not null"},
        {"name": "done", "type": "boolean", "constraints": "default false"},
        {"name": "due_at", "type": "timestamptz", "constraints": ""},
    ],
    "comments": [
        {"name": "id", "type": "uuid", "constraints": "primary key"},
        {"name": "task_id", "type": "uuid", "constraints": "references tasks(id)"},
        {"name": "author_id", "type": "uuid", "constraints": "references users(id)"},
        {"name": "body", "type": "text", "constraints": "not null"},
        {"name": "created_at", "type": "timestamptz", "constraints": "default now()"},
    ],
    "attachments": [
        {"name": "id", "type": "uuid", "constraints": "primary key"},
        {"name": "task_id", "type": "uuid", "constraints": "references tasks(id)"},
        {"name": "bucket", "type": "text", "constraints": "not null"},
        {"name": "object_key", "type": "text", "constraints": "not null"},
        {"name": "size_bytes", "type": "bigint", "constraints": ""},
    ],
    "activity_log": [
        {"name": "id", "type": "bigint", "constraints": "primary key"},
        {"name": "actor_id", "type": "uuid", "constraints": "references users(id)"},
        {"name": "verb", "type": "text", "constraints": "not null"},
        {"name": "target", "type": "text", "constraints": ""},
        {"name": "logged_at", "type": "timestamptz", "constraints": "default now()"},
    ],
}

_AUTH: dict = {
    "providers": ["email", "google", "github"],
    "jwt": {
        "algorithm": "HS256",
        "access_ttl_seconds": 3600,
        "refresh_ttl_seconds": 1209600,
        "claims": ["sub", "email", "role"],
    },
    "require_email_verification": True,
    "anonymous_sign_in": False,
}

_BUCKETS: list[dict] = [
    {"name": "avatars", "public": True, "max_file_mb": 5},
    {"name": "attachments", "public": False, "max_file_mb": 50},
]

_FUNCTIONS: list[dict] = [
    {"name": "send-notification", "trigger": "http", "purpose": "fan out task updates"},
    {"name": "generate-report", "trigger": "cron", "purpose": "nightly project summary"},
    {"name": "resize-image", "trigger": "storage", "purpose": "thumbnail new avatars"},
]

# Structured exit codes: the manifest publishes these so an agent can map a
# failure to a cause without guessing.
_EXIT_CODES: dict[str, str] = {
    "0": "ok",
    "10": "schema mismatch",
    "20": "storage bucket missing or forbidden",
    "30": "function invocation failed",
    "40": "auth misconfigured (provider or JWT settings wrong)",
}


class MockBackend:
    """Deterministic fake backend with discovery tools and a manifest."""

    # ---- incremental discovery interface (auth is NOT exposed here) ----

    def table_names(self) -> list[str]:
        return list(_TABLES.keys())

    def list_tables(self) -> str:
        names = ", ".join(_TABLES)
        return f"tables ({len(_TABLES)}): {names}"

    def describe_table(self, name: str) -> str:
        if name not in _TABLES:
            return f"error: no such table {name!r}"
        lines = [f"table {name}:"]
        for col in _TABLES[name]:
            extra = f" ({col['constraints']})" if col["constraints"] else ""
            lines.append(f"  - {col['name']}: {col['type']}{extra}")
        return "\n".join(lines)

    def list_buckets(self) -> str:
        lines = ["storage buckets:"]
        for b in _BUCKETS:
            vis = "public" if b["public"] else "private"
            lines.append(f"  - {b['name']} ({vis}, max {b['max_file_mb']} MB)")
        return "\n".join(lines)

    def list_functions(self) -> str:
        lines = ["edge functions:"]
        for f in _FUNCTIONS:
            lines.append(f"  - {f['name']} [{f['trigger']}]: {f['purpose']}")
        return "\n".join(lines)

    # ---- manifest interface ----

    def get_manifest(self) -> str:
        """One compact JSON document covering the whole topology, auth included."""
        manifest = {
            "version": 1,
            "auth": _AUTH,
            "tables": {
                name: {c["name"]: c["type"] for c in cols}
                for name, cols in _TABLES.items()
            },
            "storage": _BUCKETS,
            "functions": _FUNCTIONS,
            "exit_codes": _EXIT_CODES,
        }
        return json.dumps(manifest, separators=(",", ":"))

    # ---- helpers used by the simulation ----

    def auth_config(self) -> dict:
        """The real auth config. In the story, only a human (or the manifest)
        can supply this; there is no discovery tool for it."""
        return _AUTH

    def simulate_run(self, assumed_auth: dict) -> str:
        """Pretend to run the generated app against the backend.

        Returns the console output the agent would see. If the assumed auth
        configuration does not match reality, the run fails with an
        unstructured stack trace (the worst case for an agent).
        """
        if assumed_auth == _AUTH:
            return "app started; smoke tests passed; exit code 0 (ok)"
        return (
            "Traceback (most recent call last):\n"
            '  File "app.py", line 41, in <module>\n'
            "    session = sign_in(provider, credentials)\n"
            '  File "auth.py", line 17, in sign_in\n'
            "    raise TokenVerificationError(\n"
            "TokenVerificationError: token signed with unexpected algorithm; "
            "provider handshake rejected\n"
            "process exited with code 1"
        )
