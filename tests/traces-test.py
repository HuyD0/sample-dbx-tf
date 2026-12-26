#!/usr/bin/env -S uv run -q --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["duckdb==2.0.1"]
# ///
"""Offline test of tools/traces.py. A local database file stands in for Databricks."""

import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import traces

GATEWAY, DRILL = traces.SCHEMAS
SPANS = [(GATEWAY, "a_otel_spans"), (GATEWAY, "b_otel_spans"), (DRILL, "c_otel_spans")]


def source(rows=1):
    db = duckdb.connect()
    db.execute("attach ':memory:' as source")
    for schema, table in SPANS:
        db.execute(f"create schema if not exists source.{schema}")
        db.execute(f"""create table source.{schema}.{table} as select now() as time, 'gateway.call' as name,
          '{{"gw.app":"{table[0]}","gw.outcome":"ok","gw.cost_micros":2500}}'::json::variant as attributes,
          [{{'attributes': '{{"deep":1}}'::json::variant}}] as events from range({rows})""")
    return db


class Traces(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name) / "it's here"
        for name, value in {"HOME": self.home, "COPY": self.home / "traces.duckdb"}.items():
            patch = mock.patch.object(traces, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def query(self, sql):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            traces.query(sql)
        return out.getvalue()

    def test_copy_then_query(self):
        self.assertEqual(traces.copy(source(), SPANS), 3)
        self.assertEqual(oct(traces.COPY.stat().st_mode)[-3:], "600")
        self.assertEqual(oct(self.home.stat().st_mode)[-3:], "700")
        calls = self.query("select app, usd from calls order by app")
        self.assertIn("0.0025", calls)
        # Only the gateway's tables have its notes.
        self.assertIn("2", self.query("select count(*) as n from calls"))
        self.assertNotIn("c", self.query("select app as x from calls where app = 'c'").replace("varchar", ""))
        self.assertIn("1", self.query(f"select events[1].attributes['deep']::int as deep from {DRILL}.c_otel_spans"))
        self.assertIn("c_otel_spans", self.query(""))

    def test_a_query_cannot_change_the_copy(self):
        traces.copy(source(), SPANS)
        with self.assertRaises(traces.Stop):
            self.query(f"drop table {DRILL}.c_otel_spans")

    def test_a_failed_copy_leaves_the_old_one(self):
        traces.copy(source(), SPANS)
        before = traces.COPY.read_bytes()
        with self.assertRaisesRegex(traces.Stop, "gone could not be read"):
            traces.copy(source(5), [*SPANS, (DRILL, "gone")])
        self.assertEqual(traces.COPY.read_bytes(), before)

    def test_a_rebuilt_databricks_does_not_wipe_the_copy(self):
        traces.copy(source(3), SPANS)
        with contextlib.redirect_stdout(io.StringIO()) as said:
            traces.copy(source(1), SPANS)
            traces.copy(source(1), SPANS)
        kept = list(self.home.glob("traces.before-*.duckdb"))
        self.assertEqual([traces.count(path) for path in kept], [9])
        self.assertEqual(said.getvalue().count("fewer rows"), 1)

    def test_lists_tables_only_and_reads_every_page(self):
        def ask(address, key, path, **values):
            if path == "metastore_summary":
                return {"external_access_enabled": True}
            if values["page_token"]:
                return {"tables": [{"name": "second", "table_type": "MANAGED"}]}
            shown = [{"name": "first", "table_type": "MANAGED"}, {"name": "v", "table_type": "VIEW"}]
            return {"tables": shown, "next_page_token": "2"}

        with mock.patch.object(traces, "ask", ask):
            self.assertEqual([t for _, t in traces.tables("", "")], ["first", "second"] * 2)
        with mock.patch.object(traces, "ask", lambda *a, **k: {}), self.assertRaisesRegex(traces.Stop, "External"):
            traces.tables("", "")

    def test_no_copy_and_no_sign_in_are_said_plainly(self):
        with self.assertRaisesRegex(traces.Stop, "make sync"):
            traces.query("")
        failed = mock.Mock(returncode=1, stdout="", stderr="secret details")
        run = mock.patch.object(traces.subprocess, "run", return_value=failed)
        with run, self.assertRaisesRegex(traces.Stop, "az login"):
            traces.token()


if __name__ == "__main__":
    unittest.main()
