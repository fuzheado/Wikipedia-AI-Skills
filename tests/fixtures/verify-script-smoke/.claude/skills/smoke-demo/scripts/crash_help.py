#!/usr/bin/env python3
"""Fixture that crashes while handling --help."""
import argparse

if __name__ == "__main__":
    raise RuntimeError("boom while handling --help")
