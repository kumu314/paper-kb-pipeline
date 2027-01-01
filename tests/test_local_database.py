"""Offline CLI regression: install duckdb for the rebuild test; no arXiv access."""
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class LocalDatabaseCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)

    def cli(self, tool, *args):
        return subprocess.run([sys.executable, "-I", str(ROOT / "tools" / tool), *map(str, args)],
                              cwd=self.work, text=True, capture_output=True)

    def test_explicit_db_never_queries_the_default(self):
        custom = self.work / "my papers.sqlite"
        for name, value in [(custom, "RIGHT"), (self.work / "kg.db", "WRONG")]:
            with sqlite3.connect(name) as con:
                con.execute("create table kg_stats (key text, value text)")
                con.execute("insert into kg_stats values ('corpus',?)", (value,))
        for args in [("stats", "--db", custom), ("--db", custom, "stats")]:
            result = self.cli("kg_query.py", *args)
            self.assertEqual((result.returncode, result.stdout.strip()), (0, "corpus: RIGHT"))

    def test_missing_db_not_created_by_query(self):
        missing = self.work / "absent.db"
        result = self.cli("kg_query.py", "stats", "--db", missing)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(missing.exists())
        self.assertFalse((self.work / "kg.db").exists())
        self.assertNotIn("Traceback", result.stderr)

    def test_coauthors_are_symmetric_without_double_counting(self):
        out = self.work / "graph.db"
        with sqlite3.connect(out) as con:
            con.execute("create table edges(src text, dst text, kind text, weight real)")
            con.executemany("insert into edges values (?,?,'co_author',?)",
                            [("Ada", "Bo", 3), ("Bo", "Cy", 1)])
            con.execute("create table papers(arxiv_id text, published text, title text)")
        for who, names in [("Ada", ["Bo"]), ("Bo", ["Ada", "Cy"]), ("Cy", ["Bo"])]:
            result = self.cli("kg_query.py", "coauthors", who, "--db", out)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual([line.split()[-1] for line in result.stdout.splitlines()], names)
        profile = self.cli("kg_query.py", "author", "Bo", "--db", out)
        self.assertIn("Ada(3), Cy(1)", profile.stdout)

    def test_malformed_rebuild_preserves_last_good_papers_and_citations(self):
        import duckdb
        src = self.work / "source.duckdb"
        out = self.work / "history.db"
        schema = "arxiv_id text, title text, authors text[], abstract text, categories text[], primary_category text, published date, updated date, pdf_url text, html_url text, collected_at timestamp, comment text, journal_ref text, doi text"
        with duckdb.connect(str(src)) as d:
            d.execute("create table papers (" + schema + ")")
            d.execute("insert into papers (arxiv_id,title,authors,published) values ('test.1','State-of-the-art baseline',['Ada','Bo'],'2026-12-01')")
        result = self.cli("kg_build.py", src, out)
        self.assertEqual(result.returncode, 0, result.stderr)
        with sqlite3.connect(out) as con:
            con.execute("insert into citations values ('test.1',9,2026,'2026-12-03')")
        self.assertEqual(self.cli("kg_build.py", src, out).returncode, 0)
        with duckdb.connect(str(src)) as d:
            d.execute("insert into papers select * from papers")
        failure = self.cli("kg_build.py", src, out)
        self.assertNotEqual(failure.returncode, 0)
        with sqlite3.connect(out) as con:
            self.assertEqual(con.execute("select title from papers").fetchall(), [("State-of-the-art baseline",)])
            self.assertEqual(con.execute("select cited_by_count from citations").fetchall(), [(9,)])
            self.assertEqual(con.execute("select value from kg_stats where key='papers'").fetchone(), ('1',))
        for term in ("state-of-the-art", '"baseline"'):
            result = self.cli("kg_query.py", "search", term, "--db", out)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("test.1", result.stdout)
