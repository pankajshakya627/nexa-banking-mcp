from __future__ import annotations

import asyncio
import io
import runpy
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from app.core.config import MCPSettings
from app.mcp import claude_approved


def settings(**changes):
    values = {
        "banking_mcp_transport": "http",
        "banking_mcp_auth_mode": "oauth",
        "banking_mcp_url": "https://mcp.example/mcp",
        "banking_base_url": "https://bank.example/",
        "banking_mcp_customer_ids": frozenset({"NXC-0010"}),
    }
    return MCPSettings(_env_file=None, **{**values, **changes})


@pytest.mark.parametrize("action", ["approve", "reject", "close", "escape", "timeout", "none"])
def test_native_dialog_defaults_to_reject_and_displays_complete_request(monkeypatch, action):
    window = Mock()
    handlers = {}
    commands = {}
    body = Mock()

    def button(parent, *, text, command):
        commands[text] = command
        return Mock()

    window.protocol.side_effect = lambda name, fn: handlers.update(close=fn)
    window.bind.side_effect = lambda name, fn: handlers.update(escape=lambda: fn(None))
    window.after.side_effect = lambda delay, fn: handlers.update(timeout=fn)
    window.mainloop.side_effect = lambda: (
        commands["Approve this write"]()
        if action == "approve"
        else commands["Reject"]()
        if action == "reject"
        else handlers[action]()
        if action in handlers
        else None
    )
    monkeypatch.setitem(
        sys.modules,
        "tkinter",
        SimpleNamespace(Tk=lambda: window, Label=Mock(), Frame=Mock(), Button=button),
    )
    monkeypatch.setitem(
        sys.modules, "tkinter.scrolledtext", SimpleNamespace(ScrolledText=lambda *a, **k: body)
    )
    message = 'Tool: create_case\nExact arguments: {"idempotency_key":"fixed-operation-key"}'
    monkeypatch.setattr(sys, "stdin", io.StringIO(message))
    assert claude_approved.confirmation_dialog() is (action == "approve")
    body.insert.assert_called_once_with("1.0", message)
    body.configure.assert_called_once_with(state="disabled")


def test_oversized_confirmation_fails_closed(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("x" * 16385))
    assert claude_approved.confirmation_dialog() is False


@pytest.mark.parametrize(
    ("output", "returncode", "expected"),
    [
        (b"APPROVE\n", 0, True),
        (b"REJECT\n", 0, False),
        (b"APPROVE\n", 1, False),
        (b"yes", 0, False),
    ],
)
def test_only_the_confirmation_process_can_approve(monkeypatch, output, returncode, expected):
    monkeypatch.setattr(claude_approved, "get_mcp_settings", settings)
    process = Mock(returncode=returncode)
    process.communicate = AsyncMock(return_value=(output, b""))
    create = AsyncMock(return_value=process)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    assert (
        asyncio.run(claude_approved.request_user_approval("create_case", '{"payload":"exact"}'))
        is expected
    )
    assert create.call_args.args[-1] == "--confirm"
    assert "https://mcp.example/mcp" in process.communicate.call_args.args[0].decode()
    assert '{"payload":"exact"}' in process.communicate.call_args.args[0].decode()


@pytest.mark.parametrize("failure", ["launch", "timeout", "cancel"])
def test_ui_failure_or_client_cancellation_cannot_leave_a_late_approval(monkeypatch, failure):
    monkeypatch.setattr(claude_approved, "get_mcp_settings", settings)
    process = Mock(returncode=None)
    process.wait = AsyncMock()
    process.communicate = AsyncMock(
        side_effect=asyncio.CancelledError() if failure == "cancel" else TimeoutError()
    )
    create = (
        AsyncMock(side_effect=OSError()) if failure == "launch" else AsyncMock(return_value=process)
    )
    monkeypatch.setattr(asyncio, "create_subprocess_exec", create)
    if failure == "cancel":
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(claude_approved.request_user_approval("create_case", "{}"))
    else:
        assert asyncio.run(claude_approved.request_user_approval("create_case", "{}")) is False
    if failure != "launch":
        process.kill.assert_called_once()
        process.wait.assert_awaited_once()


@pytest.mark.parametrize(
    "changes",
    [
        {"banking_mcp_transport": "stdio"},
        {"banking_mcp_auth_mode": "token"},
        {"banking_mcp_url": "http://mcp.example/mcp"},
        {"banking_mcp_customer_ids": frozenset()},
    ],
)
def test_operator_client_requires_hosted_oauth_and_explicit_scope(monkeypatch, changes):
    monkeypatch.setattr(claude_approved, "get_mcp_settings", lambda: settings(**changes))
    with pytest.raises(ValueError, match="hosted HTTPS OAuth"):
        asyncio.run(claude_approved.serve())


def test_operator_client_forwards_only_through_existing_hosted_adapter(monkeypatch):
    config = settings()
    monkeypatch.setattr(claude_approved, "get_mcp_settings", lambda: config)
    backend = AsyncMock()
    backend.__aenter__.return_value = backend
    adapter = Mock()
    factory = Mock(return_value=adapter)
    http = Mock(return_value=backend)
    server = Mock(run_async=AsyncMock())
    build = Mock(return_value=server)
    monkeypatch.setattr(claude_approved, "BankingMCPTransport", factory)
    monkeypatch.setattr(claude_approved.httpx, "AsyncClient", http)
    monkeypatch.setattr(claude_approved, "build_banking_server", build)
    asyncio.run(claude_approved.serve())
    assert factory.call_args.args[0] is config
    assert factory.call_args.args[1].customer_ids == frozenset({"NXC-0010"})
    assert http.call_args.kwargs["transport"] is adapter
    assert build.call_args.kwargs["approval_provider"] is claude_approved.request_user_approval
    server.run_async.assert_awaited_once_with(transport="stdio", show_banner=False)


@pytest.mark.parametrize("decision", [True, False])
def test_confirmation_entrypoint_outputs_only_decision(monkeypatch, capsys, decision):
    monkeypatch.setattr(sys, "argv", ["operator", "--confirm"])
    monkeypatch.setattr(claude_approved, "confirmation_dialog", lambda: decision)
    claude_approved.main()
    assert capsys.readouterr().out == ("APPROVE\n" if decision else "REJECT\n")


def test_main_rejects_unknown_arguments_and_runs_stdio_entrypoint(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["operator", "--unknown"])
    with pytest.raises(SystemExit, match="Unsupported"):
        claude_approved.main()
    monkeypatch.setattr(sys, "argv", ["operator"])
    run = Mock(side_effect=lambda coroutine: coroutine.close())
    monkeypatch.setattr(asyncio, "run", run)
    claude_approved.main()
    monkeypatch.delitem(sys.modules, "app.mcp.claude_approved")
    runpy.run_module("app.mcp.claude_approved", run_name="__main__")
    assert run.call_count == 2


def test_claude_transaction_forwarding_preserves_scope_and_filters() -> None:
    import httpx
    from fastmcp import Client

    from app.mcp.banking_server import build_banking_server
    from app.models.validation import ValidationAccess
    from app.services.banking_mcp import BankingMCPTransport

    config = settings()
    access = ValidationAccess(customer_ids=frozenset({"NXC-0010"}))
    adapter = BankingMCPTransport(config, access)
    captured: list[tuple[str, dict]] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        tool, arguments = adapter.operation(request)
        captured.append((tool, arguments))
        if tool == "list_accounts":
            return httpx.Response(
                200,
                json={
                    "customer_id": "NXC-0010",
                    "accounts": [{"account_id": "NXA-100010"}],
                    "loans": [],
                },
            )
        assert tool == "list_transactions"
        return httpx.Response(200, json={"items": [], "next_cursor": None})

    async def run() -> None:
        async with (
            httpx.AsyncClient(
                base_url="https://bank.example/", transport=httpx.MockTransport(upstream)
            ) as http,
            Client(build_banking_server(http, access)) as client,
        ):
            result = await client.call_tool(
                "list_transactions",
                {
                    "request": {
                        "customer_id": "NXC-0010",
                        "account_id": "NXA-100010",
                        "limit": 2,
                        "from_date": "2026-11-01",
                        "to_date": "2026-11-19",
                        "cursor": "2",
                    }
                },
                raise_on_error=False,
            )
        assert not result.is_error
        assert result.structured_content is not None
        assert result.structured_content["status_code"] == 200

    asyncio.run(run())
    assert captured[-1] == (
        "list_transactions",
        {
            "customer_id": "NXC-0010",
            "account_id": "NXA-100010",
            "limit": 2,
            "from_date": "2026-11-01",
            "to_date": "2026-11-19",
            "cursor": "2",
        },
    )
