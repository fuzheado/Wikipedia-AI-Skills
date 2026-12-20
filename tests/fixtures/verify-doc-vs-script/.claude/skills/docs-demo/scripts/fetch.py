#!/usr/bin/env python3
import argparse

ap = argparse.ArgumentParser()
ap.add_argument("--page", required=True)
a = ap.parse_args()
print(a.page)
