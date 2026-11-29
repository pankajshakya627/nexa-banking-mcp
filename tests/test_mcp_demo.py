import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from app import mcp_demo
from app.core.config import MCPSettings
from app.models.banking_mcp import BANKING_TOOLS
from app.services import banking_mcp
from app.services.banking_mcp import BankingMCPTransport

CUSTOMER = "NXC-0010"
CASE = "NXCASE-000001"
KEY = "synthetic-demo-operation"
READS = [
    ("/demo/profile", "get_customer_profile"),
    ("/demo/accounts", "list_accounts"),
    ("/demo/kyc-status", "get_kyc_status"),
    ("/demo/bureau-summary", "get_bureau_summary"),
    ("/demo/income", "get_income"),
    ("/demo/applications", "list_applications"),
    (
        f"/demo/transactions?customer_id={CUSTOMER}&account_id=NXA-100010&from_date=2026-09-01",
        "list_transactions",
    ),
    (f"/demo/case?customer_id={CUSTOMER}&case_id={CASE}", "get_case"),
]
WRITES = [
    (
        "/demo/case",
        "create_case",
        {
            "customer_id": CUSTOMER,
            "category": "LOAN_ENQUIRY",
            "priority": "LOW",
            "summary": "Demo case",
        },
    ),
    ("/demo/case/note", "add_case_note", {"text": "Demo note"}),
    (
        "/demo/case/escalation",
        "escalate_case",
        {"reason": "COMPLAINT", "summary": "Demo escalation"},
    ),
    (
        "/demo/service-request",
        "create_service_request",
        {"customer_id": CUSTOMER, "request_type": "CALLBACK"},
    ),
]


def settings():
    return MCPSettings(
        _env_file=None,
        banking_api_token="synthetic-api-token",
        banking_mcp_signing_key="test-signing-key-" * 2,
        banking_mcp_oauth_storage_key="synthetic-oauth-storage",
        banking_mcp_customer_ids={CUSTOMER},
        banking_base_url="https://bank.example/",
        banking_mcp_url="https://mcp.example/mcp",
    )


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(mcp_demo, "get_mcp_settings", settings)
    monkeypatch.setattr(mcp_demo, "gateway_requires_oauth", AsyncMock(return_value=True))
    with TestClient(mcp_demo.app, base_url="http://localhost") as client:
        yield client


def test_swagger_lists_and_invokes_all_hosted_tools(client, monkeypatch):
    approval = []
    sent = []

    async def approve(tool, serialized):
        assert len(approval) == len(sent) - len(READS)
        approval.append((tool, json.loads(serialized)))
        return True

    async def send(transport, request):
        assert transport.settings.banking_mcp_transport == "http"
        assert transport.settings.banking_mcp_auth_mode == "oauth"
        assert transport.access.customer_ids == {CUSTOMER}
        assert not transport.access.can_approve
        tool, arguments = transport.operation(request)
        sent.append((tool, arguments))
        if request.method == "POST":
            assert approval[-1] == (tool, arguments)
        if tool == "list_transactions":
            assert arguments["from_date"] == "2026-09-01"
        return httpx.Response(
            201 if request.method == "POST" else 200,
            json={"tool": tool},
            headers={"Idempotent-Replayed": "true", "X-Internal": "private"},
        )

    monkeypatch.setattr(mcp_demo, "request_user_approval", approve)
    monkeypatch.setattr(BankingMCPTransport, "handle_async_request", send)
    assert client.get("/docs").status_code == 200
    spec = client.get("/openapi.json").json()
    assert {
        op["operationId"] for path in spec["paths"].values() for op in path.values()
    } == BANKING_TOOLS
    for path, tool in READS:
        response = client.get(path)
        assert response.status_code == 200 and response.json()["tool"] == tool
    assert approval == []
    for path, tool, payload in WRITES:
        args = {"payload": payload, "idempotency_key": KEY}
        if tool in {"add_case_note", "escalate_case"}:
            args.update(customer_id=CUSTOMER, case_id=CASE)
        response = client.post(path, json=args)
        assert response.status_code == 201 and response.json()["tool"] == tool
        assert response.headers["Idempotent-Replayed"] == "true"
        assert "X-Internal" not in response.headers
    assert len(approval) == 4
    assert {name for name, _ in sent} == BANKING_TOOLS


def test_rejection_scope_and_unavailable_upstream(client, monkeypatch):
    approvals = []
    sends = []

    async def reject(tool, serialized):
        approvals.append(tool)
        return False

    async def unavailable(transport, request):
        sends.append(request.method)
        raise httpx.ConnectError("Synthetic internal transport error", request=request)

    monkeypatch.setattr(mcp_demo, "request_user_approval", reject)
    monkeypatch.setattr(BankingMCPTransport, "handle_async_request", unavailable)
    for path, tool, payload in WRITES:
        args = {"payload": payload, "idempotency_key": KEY}
        if tool in {"add_case_note", "escalate_case"}:
            args.update(customer_id=CUSTOMER, case_id=CASE)
        assert client.post(path, json=args).status_code == 403
    assert approvals == [tool for _, tool, _ in WRITES]
    assert (
        client.post(
            "/demo/case",
            json={"payload": {**WRITES[0][2], "customer_id": "NXC-0037"}, "idempotency_key": KEY},
        ).status_code
        == 403
    )
    assert client.get("/demo/accounts?customer_id=NXC-0037").status_code == 403
    assert sends == [] and len(approvals) == 4
    response = client.get("/demo/accounts")
    assert response.status_code == 502 and "internal transport error" not in response.text
    monkeypatch.setattr(
        mcp_demo,
        "get_mcp_settings",
        lambda: settings().model_copy(update={"banking_api_token": None}),
    )
    assert client.get("/demo/accounts").status_code == 503


def test_disabled_gateway_blocks_calls_and_approval(client, monkeypatch):
    approvals = AsyncMock(return_value=True)
    sends = AsyncMock()
    challenge = AsyncMock(return_value=False)
    monkeypatch.setattr(mcp_demo, "request_user_approval", approvals)
    monkeypatch.setattr(mcp_demo, "gateway_requires_oauth", challenge)
    monkeypatch.setattr(BankingMCPTransport, "handle_async_request", sends)
    write = {"payload": WRITES[0][2], "idempotency_key": KEY}
    assert client.get("/demo/accounts").status_code == 503
    assert client.post("/demo/case", json=write).status_code == 503
    assert approvals.await_count == 0
    challenge.side_effect = [True, False]
    assert client.post("/demo/case", json=write).status_code == 503
    assert approvals.await_count == 1
    assert sends.await_count == 0
    challenge.side_effect = httpx.ConnectError("synthetic connection error")
    assert client.get("/demo/accounts").status_code == 502


@pytest.mark.parametrize(
    ("status", "header", "required"), [(200, "", False), (401, "Bearer", True)]
)
def test_gateway_probe_sends_no_credentials(monkeypatch, status, header, required):
    def respond(request):
        assert request.url == httpx.URL("https://mcp.example/mcp")
        assert "authorization" not in request.headers
        assert "x-nexa-banking-context" not in request.headers
        assert json.loads(request.content)["method"] == "initialize"
        return httpx.Response(status, headers={"WWW-Authenticate": header})

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(banking_mcp.httpx, "AsyncClient", lambda **kwargs: client)
    assert asyncio.run(banking_mcp.gateway_requires_oauth(settings())) is required
