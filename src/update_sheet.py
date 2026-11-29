#!/usr/bin/env python3
"""Compatibility shim for src.pipeline.sheets."""
from src.pipeline.sheets import main

if __name__ == "__main__":
    raise SystemExit(main())
