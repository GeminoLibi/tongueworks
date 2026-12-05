#!/usr/bin/env python3
"""Tongueworks CLI alias. Same engine as conlang.py; either name works."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from conlang import main

if __name__ == "__main__":
    raise SystemExit(main())
