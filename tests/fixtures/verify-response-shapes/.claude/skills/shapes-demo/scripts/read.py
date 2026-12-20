#!/usr/bin/env python3
"""Fixture script that reads a response path the recorded shape does not have."""
import requests

def main():
    r = requests.get("https://en.wikipedia.org/w/api.php", params={
        "action": "query", "list": "pagetriagelist", "format": "json"}, timeout=30)
    data = r.json()
    pages = data["query"]["pagetriagelist"]["pages"]

if __name__ == "__main__":
    main()
