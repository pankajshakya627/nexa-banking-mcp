# Use the deployed banking MCP from FastAPI

The loopback app exposes one Swagger operation per deployed banking tool.
It calls the Horizon production Streamable HTTP endpoint using OAuth and
server-signed customer scope. The browser sends banking arguments to FastAPI.
Credentials stay in the server's private configuration. FastAPI checks for
Horizon’s OAuth challenge before sending signed scope and checks again
after a write approval.

Configure the hosted MCP URL, matching banking backend URL, API token,
application signing key, OAuth cache encryption key and
`BANKING_MCP_CUSTOMER_IDS` in the repository's private `.env`. Use the MCP
URL displayed by Horizon, ending in `/mcp`, for `BANKING_MCP_URL`.
Authorize the client if its cached consent is missing or expired.

```sh
uv run --locked --no-sync python -m app.mcp.horizon_login
uv run --locked --no-sync uvicorn app.mcp_demo:app --host 127.0.0.1 --port 8081
```

Open [Swagger](http://127.0.0.1:8081/docs). Expand an operation, click
**Try it out**, enter an authorized customer ID, and click **Execute**.
Use **list_accounts** before **list_transactions** to find an owned deposit
account ID. Use **get_case** with an existing case ID belonging to that customer.

Every write opens a separate native confirmation with the destination,
tool name, validated arguments and idempotency key. Review the details and
choose **Approve this write** or **Reject**. Rejection, dismissal or timeout
prevents submission. An unchanged retry needs another approval and the same
key. Approved writes persist in the deployed synthetic bank.

| Swagger group | Tools |
| --- | --- |
| Read tools | `get_customer_profile`, `list_accounts`, `get_kyc_status`, `get_bureau_summary`, `get_income`, `list_applications`, `list_transactions`, `get_case` |
| Write tools | `create_case`, `add_case_note`, `escalate_case`, `create_service_request` |
