"""Token accounting for a simulated agent conversation.

The key cost driver being modeled: chat-completion APIs are stateless, so on
every model turn the client re-sends the *entire* conversation so far (system
prompt + every prior message + the new content). A conversation that grows by
a little on each turn therefore accumulates cost roughly quadratically in the
number of turns.
"""

from __future__ import annotations

from dataclasses import dataclass


def estimate_tokens(text: str) -> int:
    """Cheap deterministic token estimate: about four characters per token."""
    return max(1, len(text) // 4)


@dataclass
class RunStats:
    """Snapshot of a completed run, used for the comparison report."""

    name: str
    total_tokens_sent: int
    model_turns: int
    tool_calls: int
    retries: int
    manual_interventions: int


class ConversationLedger:
    """Models one agent conversation and meters every token it sends.

    Turn cost = tokens(system prompt) + tokens(all messages so far, including
    the message produced on this turn). The total accumulates across turns,
    which is exactly why long incremental-discovery sessions get expensive.
    """

    def __init__(self, system_prompt: str) -> None:
        self.system_prompt = system_prompt
        self.messages: list[tuple[str, str]] = []
        self.total_tokens_sent = 0
        self.model_turns = 0
        self.tool_calls = 0
        self.retries = 0
        self.manual_interventions = 0

    # -- message plumbing ------------------------------------------------

    def add_user(self, text: str) -> None:
        """A user (or developer) message; costs nothing until the next turn."""
        self.messages.append(("user", text))

    def add_tool_result(self, tool_name: str, output: str) -> None:
        """Record a tool call and append its output to the conversation."""
        self.tool_calls += 1
        self.messages.append(("tool", f"[{tool_name}]\n{output}"))

    # -- the metered event -----------------------------------------------

    def model_turn(self, agent_text: str) -> int:
        """The agent produces ``agent_text``; the whole history is re-sent.

        Returns the token cost of this single turn and adds it to the total.
        """
        self.messages.append(("assistant", agent_text))
        cost = estimate_tokens(self.system_prompt) + sum(
            estimate_tokens(text) for _, text in self.messages
        )
        self.total_tokens_sent += cost
        self.model_turns += 1
        return cost

    # -- reporting ---------------------------------------------------------

    def snapshot(self, name: str) -> RunStats:
        return RunStats(
            name=name,
            total_tokens_sent=self.total_tokens_sent,
            model_turns=self.model_turns,
            tool_calls=self.tool_calls,
            retries=self.retries,
            manual_interventions=self.manual_interventions,
        )
