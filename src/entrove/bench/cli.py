"""`entrove-bench`: the local test bench's one command.

    entrove-bench [web] [--port 8765]                      the web chat on http://127.0.0.1:<port>
    entrove-bench chat [--toolset T] [--agent A] [--as E]  chat as a customer in the terminal
    entrove-bench run  [--toolset T] [--agent A] [--ticket N] [--out F]   run an agent over its dataset

Every form takes `--env <name>` (also load `.env.<name>`) and `--data <dataset>`. The web chat binds 127.0.0.1 only and
has no option to bind anything else: the bench is a local testing tool, never a hosted service.
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from .env import Unsupported, describe_error, load_env
from .toolset import Toolset, get_toolset, toolsets

HOST = "127.0.0.1"


def _pick(toolset: str | None, agent: str | None) -> tuple[Toolset, str]:
    """The toolset and agent asked for; either may be left out when there is only one."""
    if toolset is None:
        found = toolsets()
        if len(found) != 1:
            raise Unsupported(f"pass --toolset: installed are {', '.join(found) or 'none'}")
        toolset = next(iter(found))
    ts = get_toolset(toolset)
    if agent is None:
        if len(ts.agents) != 1:
            raise Unsupported(f"pass --agent: toolset {ts.name} has {', '.join(ts.agents)}")
        agent = next(iter(ts.agents))
    return ts, agent


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="entrove-bench", description="Entrove bench: a local testing tool.")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--env", help="also load .env.<env>; the shell wins, then it, then .env")
    sub = parser.add_subparsers(dest="command")
    web = sub.add_parser("web", parents=[common], help="the web chat (default)")
    web.add_argument("--port", type=int, default=8765)
    for name, help in (("chat", "chat as a customer in the terminal"), ("run", "run an agent over its dataset")):
        p = sub.add_parser(name, parents=[common], help=help)
        p.add_argument("--toolset", help="an installed toolset (default: the only one)")
        p.add_argument("--agent", help="one of the toolset's agents (default: its only one)")
        p.add_argument("--data", help="a dataset of the toolset (default: the agent's)")
        if name == "chat":
            p.add_argument("--as", dest="email", help="a customer email from the dataset")
        else:
            p.add_argument("--ticket", type=int)
            p.add_argument("--out", help="write the rows to this JSON file")
    return parser


def _web(port: int, env: str | None) -> None:
    import uvicorn

    from .web import create_app

    print(f"Entrove bench, a local testing tool (never a hosted service): http://{HOST}:{port}", flush=True)
    uvicorn.run(create_app(env=env or "local"), host=HOST, port=port, log_level="warning")


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or (argv[0].startswith("-") and argv[0] not in ("-h", "--help")):
        argv = ["web", *argv]  # the web chat is the default command
    args = _parser().parse_args(argv)
    try:
        load_env(args.env)
        if args.command == "web":
            _web(args.port, args.env)
        elif args.command == "chat":
            from .chat import main_async as chat

            ts, agent = _pick(args.toolset, args.agent)
            asyncio.run(chat(ts, agent, args.data, args.email))
        else:
            from .runner import main_async as run

            ts, agent = _pick(args.toolset, args.agent)
            asyncio.run(run(ts, agent, args.data, args.ticket, args.out))
    except (Unsupported, KeyError) as e:
        raise SystemExit(f"entrove-bench: {describe_error(e)}") from None
