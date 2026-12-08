#!/usr/bin/env python3
"""Entry point: run `python main.py <command> [args...]`.

Delegates to src.cli.main() so the CLI implementation stays inside src/.
"""
import sys

from src.cli import main

if __name__ == "__main__":
    sys.exit(main())