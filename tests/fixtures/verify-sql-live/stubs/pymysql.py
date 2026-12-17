"""Offline stand-in for pymysql: every connection attempt is refused.

verify-sql-live.py imports pymysql only after credentials are present, so the
fixture supplies dummy credentials plus this stub to exercise the extraction and
connection-failure path without a replica tunnel or the real driver.
"""


class Error(Exception):
    pass


def connect(*args, **kwargs):
    raise ConnectionRefusedError("offline fixture: no replica tunnel")
