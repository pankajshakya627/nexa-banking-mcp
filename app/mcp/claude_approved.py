"""Local Claude client of hosted MCP; every write requires a native user decision."""

from __future__ import annotations

import asyncio
import sys

import httpx

from app.core.config import get_mcp_settings
from app.mcp.banking_server import build_banking_server
from app.models.validation import ValidationAccess
from app.services.banking_mcp import BankingMCPTransport


async def request_user_approval(tool: str, arguments: str) -> bool:
    """Keep the confirmation out of tool arguments and fail closed on any UI failure."""
    config = get_mcp_settings()
    message = (
        f"Tool: {tool}\nHosted MCP: {config.banking_mcp_url}\n"
        f"Banking backend: {config.banking_base_url}\n\n"
        f"Exact arguments (including retry key):\n{arguments}"
    )
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "app.mcp.claude_approved",
            "--confirm",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        async with asyncio.timeout(115):
            output, _ = await process.communicate(message.encode())
        return process.returncode == 0 and output == b"APPROVE\n"
    except OSError, TimeoutError:
        return False
    finally:
        if process is not None and process.returncode is None:
            process.kill()
            await process.wait()


def confirmation_dialog() -> bool:
    """Display the full literal operation, defaulting to rejection on close or timeout."""
    import tkinter as tk
    from tkinter.scrolledtext import ScrolledText

    message = sys.stdin.read(16385)
    if len(message) > 16384:
        return False
    accepted = False
    window = tk.Tk()
    window.title("NexaBank — approve this write")
    window.geometry("900x650")
    tk.Label(
        window,
        text="Review the exact request. Approve submits it; Reject makes no changes.",
        wraplength=850,
        pady=12,
    ).pack(fill="x")
    body = ScrolledText(window, wrap="word", font=("TkFixedFont", 12))
    body.insert("1.0", message)
    body.configure(state="disabled")
    body.pack(fill="both", expand=True, padx=12)

    def decide(approve: bool = False) -> None:
        nonlocal accepted
        accepted = approve
        window.destroy()

    buttons = tk.Frame(window, pady=12)
    buttons.pack(fill="x")
    reject = tk.Button(buttons, text="Reject", command=decide)
    reject.pack(side="left", padx=12)
    tk.Button(buttons, text="Approve this write", command=lambda: decide(True)).pack(
        side="right", padx=12
    )
    reject.focus_set()
    window.protocol("WM_DELETE_WINDOW", decide)
    window.bind("<Escape>", lambda event: decide())
    window.after(110000, decide)
    window.lift()
    window.mainloop()
    return accepted


async def serve() -> None:
    """Expose the existing twelve tools locally and forward to the deployed OAuth MCP."""
    config = get_mcp_settings()
    if (
        config.banking_mcp_transport != "http"
        or config.banking_mcp_auth_mode != "oauth"
        or config.banking_mcp_url.scheme != "https"
        or not config.banking_mcp_customer_ids
    ):
        raise ValueError("Claude approval requires hosted HTTPS OAuth and explicit customer scope")
    access = ValidationAccess(
        customer_ids=config.banking_mcp_customer_ids, principal_id="claude-user-approved"
    )
    async with httpx.AsyncClient(
        base_url=str(config.banking_base_url), transport=BankingMCPTransport(config, access)
    ) as client:
        server = build_banking_server(client, access, approval_provider=request_user_approval)
        await server.run_async(transport="stdio", show_banner=False)


def main() -> None:
    if sys.argv[1:] == ["--confirm"]:
        sys.stdout.write("APPROVE\n" if confirmation_dialog() else "REJECT\n")
    elif sys.argv[1:]:
        raise SystemExit("Unsupported arguments")
    else:
        asyncio.run(serve())


if __name__ == "__main__":
    main()
