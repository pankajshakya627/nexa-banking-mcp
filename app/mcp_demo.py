"""Loopback Swagger client for the deployed banking MCP."""

import json
from typing import Annotated, Any

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.core.config import MCPSettings, get_mcp_settings
from app.mcp.claude_approved import request_user_approval
from app.models.banking_mcp import (
    CUSTOMER_TOOLS,
    CaseRead,
    CaseWrite,
    CustomerId,
    EscalationWrite,
    NoteWrite,
    ServiceWrite,
    TransactionRead,
)
from app.models.validation import ValidationAccess
from app.services.banking_mcp import BankingMCPTransport, gateway_requires_oauth

app = FastAPI(title="NexaBank Hosted MCP Demo")
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


async def require_gateway(settings: MCPSettings) -> None:
    try:
        if not await gateway_requires_oauth(settings):
            raise HTTPException(503, "Horizon gateway OAuth must be enabled for banking calls")
    except httpx.RequestError:
        raise HTTPException(502, "Horizon gateway could not be reached") from None


async def call_banking(
    customer_id: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    payload: BaseModel | None = None,
    key: str | None = None,
) -> JSONResponse:
    settings = get_mcp_settings().model_copy(
        update={"banking_mcp_transport": "http", "banking_mcp_auth_mode": "oauth"}
    )
    if (
        settings.banking_mcp_url.scheme != "https"
        or settings.banking_base_url.scheme != "https"
        or settings.banking_api_token is None
        or settings.banking_mcp_signing_key is None
        or settings.banking_mcp_oauth_storage_key is None
        or not settings.banking_mcp_customer_ids
    ):
        raise HTTPException(503, "Hosted banking MCP is unconfigured")
    if customer_id not in settings.banking_mcp_customer_ids:
        raise HTTPException(403, "Customer is outside the configured banking scope")

    await require_gateway(settings)
    access = ValidationAccess(
        customer_ids=settings.banking_mcp_customer_ids, principal_id="local-swagger"
    )
    transport = BankingMCPTransport(settings, access)
    async with httpx.AsyncClient(
        base_url=str(settings.banking_base_url), transport=transport
    ) as bank:
        request = bank.build_request(
            "GET" if payload is None else "POST",
            path,
            params=params,
            json=payload.model_dump(mode="json") if payload is not None else None,
            headers={"Idempotency-Key": key} if key is not None else None,
        )
        if payload is not None:
            # Review the same typed arguments the transport signs on send.
            tool, arguments = transport.operation(request)
            if not await request_user_approval(
                tool, json.dumps(arguments, indent=2, sort_keys=True)
            ):
                raise HTTPException(403, "Write was not approved")
            await require_gateway(settings)
        try:
            result = await bank.send(request)
        except httpx.RequestError:
            raise HTTPException(502, "Hosted banking MCP result could not be confirmed") from None
    return JSONResponse(
        result.json(),
        status_code=result.status_code,
        headers={
            name: value
            for name, value in result.headers.items()
            if name in {"etag", "idempotent-replayed", "retry-after"}
        },
    )


def register_customer_read(tool: str, suffix: str) -> None:
    async def read(customer_id: CustomerId = "NXC-0010") -> JSONResponse:
        return await call_banking(customer_id, f"v1/customers/{customer_id}{suffix}")

    app.add_api_route(
        "/demo" + (suffix or "/profile"),
        read,
        methods=["GET"],
        summary=tool,
        operation_id=tool,
        tags=["Read tools"],
    )


for tool_name, tool_suffix in CUSTOMER_TOOLS.items():
    register_customer_read(tool_name, tool_suffix)


@app.get("/demo/transactions", operation_id="list_transactions", tags=["Read tools"])
async def list_transactions(args: Annotated[TransactionRead, Query()]) -> JSONResponse:
    params = {
        name.removesuffix("_date"): value
        for name, value in args.model_dump(
            mode="json", exclude_none=True, exclude={"account_id"}
        ).items()
    }
    return await call_banking(
        args.customer_id, f"v1/accounts/{args.account_id}/transactions", params=params
    )


@app.get("/demo/case", operation_id="get_case", tags=["Read tools"])
async def get_case(args: Annotated[CaseRead, Query()]) -> JSONResponse:
    return await call_banking(
        args.customer_id, f"v1/cases/{args.case_id}", params={"customer_id": args.customer_id}
    )


@app.post("/demo/case", status_code=201, operation_id="create_case", tags=["Write tools"])
async def create_case(args: CaseWrite) -> JSONResponse:
    return await call_banking(
        args.payload.customer_id, "v1/cases", payload=args.payload, key=args.idempotency_key
    )


@app.post("/demo/case/note", status_code=201, operation_id="add_case_note", tags=["Write tools"])
async def add_case_note(args: NoteWrite) -> JSONResponse:
    return await call_banking(
        args.customer_id,
        f"v1/cases/{args.case_id}/notes",
        params={"customer_id": args.customer_id},
        payload=args.payload,
        key=args.idempotency_key,
    )


@app.post(
    "/demo/case/escalation", status_code=201, operation_id="escalate_case", tags=["Write tools"]
)
async def escalate_case(args: EscalationWrite) -> JSONResponse:
    return await call_banking(
        args.customer_id,
        f"v1/cases/{args.case_id}/escalations",
        params={"customer_id": args.customer_id},
        payload=args.payload,
        key=args.idempotency_key,
    )


@app.post(
    "/demo/service-request",
    status_code=201,
    operation_id="create_service_request",
    tags=["Write tools"],
)
async def create_service_request(args: ServiceWrite) -> JSONResponse:
    return await call_banking(
        args.payload.customer_id,
        "v1/service-requests",
        payload=args.payload,
        key=args.idempotency_key,
    )
