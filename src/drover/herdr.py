"""Read live agent state from herdr, and focus an agent's pane.

Phase 1 step 1 uses `herdr api snapshot` as a subprocess. Event subscription over the
API socket comes in step 7. `focus` is the only action drover takes in herdr.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import asdict, dataclass
from typing import Any

SUPPORTED_PROTOCOLS = {22}


class HerdrError(RuntimeError):
    """herdr is not installed, not running, or returned something unexpected."""


@dataclass(frozen=True)
class HerdrAgent:
    kind: str
    status: str
    pane_id: str
    workspace_id: str
    workspace: str
    tab_id: str
    tab: str
    cwd: str
    title: str
    focused: bool
    session_id: str | None
    state_change_seq: int | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class HerdrSnapshot:
    version: str | None
    protocol: int | None
    agents: list[HerdrAgent]

    def to_dict(self) -> dict[str, Any]:
        return {
            "herdr_version": self.version,
            "protocol": self.protocol,
            "agents": [a.to_dict() for a in self.agents],
        }


def run_snapshot(timeout: float = 5.0) -> dict[str, Any]:
    """Run `herdr api snapshot` and return the parsed JSON response."""
    try:
        proc = subprocess.run(
            ["herdr", "api", "snapshot"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise HerdrError("herdr is not installed or not on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise HerdrError(f"herdr api snapshot timed out after {timeout}s") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip() or f"exit code {proc.returncode}"
        raise HerdrError(f"herdr api snapshot failed: {detail}")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise HerdrError("herdr api snapshot did not return JSON") from exc


def parse_snapshot(response: dict[str, Any]) -> HerdrSnapshot:
    """Turn a `herdr api snapshot` response into a HerdrSnapshot."""
    if "error" in response:
        raise HerdrError(f"herdr returned an error: {response['error']}")
    try:
        snap = response["result"]["snapshot"]
    except (KeyError, TypeError) as exc:
        raise HerdrError("unexpected herdr snapshot shape") from exc

    workspaces = {w.get("workspace_id"): w.get("label", "") for w in snap.get("workspaces", [])}
    tabs = {t.get("tab_id"): t.get("label", "") for t in snap.get("tabs", [])}

    agents = []
    for a in snap.get("agents", []):
        session = a.get("agent_session") or {}
        agents.append(
            HerdrAgent(
                kind=a.get("agent", "unknown"),
                status=a.get("agent_status", "unknown"),
                pane_id=a.get("pane_id", ""),
                workspace_id=a.get("workspace_id", ""),
                workspace=workspaces.get(a.get("workspace_id"), ""),
                tab_id=a.get("tab_id", ""),
                tab=tabs.get(a.get("tab_id"), ""),
                cwd=a.get("foreground_cwd") or a.get("cwd", ""),
                title=a.get("terminal_title_stripped") or a.get("terminal_title", ""),
                focused=bool(a.get("focused", False)),
                session_id=session.get("value") if session.get("kind") == "id" else None,
                state_change_seq=a.get("state_change_seq"),
            )
        )
    return HerdrSnapshot(version=snap.get("version"), protocol=snap.get("protocol"), agents=agents)


def snapshot(timeout: float = 5.0) -> HerdrSnapshot:
    return parse_snapshot(run_snapshot(timeout))


def focus(pane_id: str, timeout: float = 5.0) -> None:
    """Make herdr show an agent's pane: `herdr agent focus <pane_id>`."""
    if not pane_id or pane_id.startswith("-"):
        raise HerdrError(f"not a pane ID: {pane_id!r}")
    try:
        proc = subprocess.run(
            ["herdr", "agent", "focus", pane_id],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise HerdrError("herdr is not installed or not on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise HerdrError(f"herdr agent focus timed out after {timeout}s") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip() or f"exit code {proc.returncode}"
        raise HerdrError(f"herdr agent focus {pane_id} failed: {detail}")
