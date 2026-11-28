"""Command-line entry points for generating, loading, and reviewing dispatch data."""
import argparse
from pathlib import Path

import duckdb

from .dashboard import serve
from .fixtures import seed
from .pipeline import load


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    seed_command = commands.add_parser("seed", help="generate fictional dispatch extracts")
    seed_command.add_argument("--output", type=Path, default=Path("work/dispatch"))
    load_command = commands.add_parser("load", help="load a folder of three source CSVs")
    load_command.add_argument("source", type=Path)
    load_command.add_argument("--db", type=Path, default=Path("work/mine.duckdb"))
    serve_command = commands.add_parser("serve", help="open a dashboard on this machine")
    serve_command.add_argument("--db", type=Path, default=Path("work/mine.duckdb"))
    serve_command.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    try:
        if args.command == "seed":
            seed(args.output)
            print(f"Generated initial and correction extracts in {args.output}")
        elif args.command == "load":
            result = load(args.db, args.source)
            for name, count in result.inserted.items():
                print(f"{name}: {count} inserted")
            print(f"Rejected: {result.rejected} ({result.new_rejects} new)")
        else:
            serve(args.db, args.port)
    except (ValueError, OSError, duckdb.Error) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()
