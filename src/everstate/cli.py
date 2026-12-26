"""Command line: `python -m everstate <command>`.

    serve     run the service (API + dashboard) with uvicorn
    ddl       print the Spanner DDL for the configured table names and dimensions
    health    print adapter health for the configured profile
    reindex   rebuild the vector index for one tenant from the store
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys

from everstate.config import Settings


def _serve(args: argparse.Namespace) -> int:
    import uvicorn

    from everstate.domain import ConfigurationError

    try:   # fail before binding the port: a mis-configured deploy must not start
        Settings.from_env().check_deployable()
    except ConfigurationError as exc:
        print(f"everstate: {exc}", file=sys.stderr)
        return 2
    uvicorn.run("everstate.api.app:app", host=args.host, port=args.port, reload=args.reload,
                proxy_headers=True, forwarded_allow_ips="*", lifespan="on")
    return 0


def _ddl(args: argparse.Namespace) -> None:
    from everstate.adapters.google.spanner_schema import ddl

    s = Settings.from_env()
    g = s.google
    for stmt in ddl(g.spanner_table, g.spanner_vector_index, s.embedding.dimensions, events_table=g.spanner_events_table,
                    directory_table=g.spanner_directory_table, ann=args.ann):
        print(stmt + ";\n")


async def _health() -> int:
    from everstate.engine import Everstate

    async with Everstate.from_env() as es:
        report = await es.health()
    print(json.dumps(report, indent=2, default=str))
    return 0 if report.get("ok") else 1


async def _reindex(tenant: str) -> int:
    from everstate.engine import Everstate

    async with Everstate.from_env() as es:
        print(f"indexed {await es.reindex(tenant)} memories for {tenant}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="everstate", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve", help="run the API and dashboard")
    serve.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"))
    serve.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8080")))
    serve.add_argument("--reload", action="store_true")
    ddl = sub.add_parser("ddl", help="print Spanner DDL")
    ddl.add_argument("--ann", action="store_true", help="include the ANN vector index (Enterprise edition)")
    sub.add_parser("health", help="check the configured adapters")
    reindex = sub.add_parser("reindex", help="rebuild one tenant's vector index")
    reindex.add_argument("tenant")
    args = parser.parse_args(argv)
    if args.command == "serve":
        return _serve(args)
    if args.command == "ddl":
        _ddl(args)
        return 0
    if args.command == "health":
        return asyncio.run(_health())
    return asyncio.run(_reindex(args.tenant))


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
