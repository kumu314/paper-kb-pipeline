"""daily_collect.py - idempotent arXiv metadata collector (DuckDB).

Collects metadata only (title/authors/abstract/categories/dates/urls) for a set of
arXiv categories, deduped by normalized arXiv base id (version suffix stripped).

Usage:
  python -I daily_collect.py --days 7 --per-topic 60
  python -I daily_collect.py --days 3 --topics cs.RO --db data/robotics.db

Exit codes: 0 ok / 1 nothing fetched (network?) / 2 db error.
Design notes:
  - INSERT OR IGNORE so re-runs never drift collected_at
  - one query per category (arXiv API '+' means AND, not OR)
  - no AI processing; metadata only
"""
import argparse
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import arxiv
import duckdb

DB = Path(__file__).resolve().parent / "data" / "intelligence.db"
TOPICS = ["cs.AI", "cs.LG", "cs.CL", "cs.CV", "cs.CR", "q-fin.TR"]

CREATE_SQL = """
CREATE TABLE IF NOT EXISTS papers (
    arxiv_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    authors TEXT[],
    abstract TEXT,
    categories TEXT[],
    primary_category TEXT,
    published TIMESTAMP,
    updated TIMESTAMP,
    pdf_url TEXT,
    html_url TEXT,
    link_count INTEGER DEFAULT 0,
    title_keywords TEXT[],
    ai_summary TEXT,
    ai_tags TEXT[],
    relevance_score REAL,
    comment TEXT,
    journal_ref TEXT,
    doi TEXT,
    collected_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_papers_updated ON papers(updated);
CREATE INDEX IF NOT EXISTS idx_papers_categories ON papers(primary_category);
"""

INSERT_SQL = """
INSERT OR IGNORE INTO papers
    (arxiv_id, title, authors, abstract, categories, primary_category,
     published, updated, pdf_url, html_url, link_count, collected_at,
     comment, journal_ref, doi)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?)
"""


def base_id(entry_id: str) -> str:
    tail = entry_id.rstrip("/").split("/")[-1]
    return re.sub(r"v[0-9]+$", "", tail)


def clean_title(t: str) -> str:
    return re.sub(r"\s+", " ", (t or "")).strip()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7, help="only keep papers published within N days")
    ap.add_argument("--per-topic", type=int, default=60, help="max results per topic query")
    ap.add_argument("--topics", type=str, default=",".join(TOPICS),
                    help="comma-separated arXiv categories (default: AI line)")
    ap.add_argument("--db", type=str, default=str(DB), help="db path override (spin up a new instance)")
    args = ap.parse_args()

    topics = [t.strip() for t in args.topics.split(",") if t.strip()]
    db_path = Path(args.db)
    log_path = db_path.resolve().parent / "logs" / "collect.log"
    cutoff = datetime.now().replace(tzinfo=None) - timedelta(days=args.days)
    now = datetime.now()
    client = arxiv.Client(delay_seconds=3.0, num_retries=3)

    fetched, seen = 0, set()
    rows = []
    for topic in topics:
        try:
            search = arxiv.Search(
                query=f"cat:{topic}",
                max_results=args.per_topic,
                sort_by=arxiv.SortCriterion.SubmittedDate,
                sort_order=arxiv.SortOrder.Descending,
            )
            for r in client.results(search):
                fetched += 1
                pid = base_id(r.entry_id)
                if pid in seen:
                    continue
                seen.add(pid)
                published = r.published.replace(tzinfo=None) if r.published and r.published.tzinfo else r.published
                if published and published < cutoff:
                    continue
                cats = list(r.categories)
                rows.append((
                    pid,
                    clean_title(r.title),
                    [a.name for a in r.authors],
                    r.summary,
                    cats,
                    r.primary_category or (cats[0] if cats else None),
                    published,
                    (r.updated.replace(tzinfo=None) if r.updated and r.updated.tzinfo else r.updated),
                    str(r.pdf_url) if r.pdf_url else None,
                    f"https://arxiv.org/abs/{pid}",
                    now,
                    getattr(r, "comment", None) or None,
                    getattr(r, "journal_ref", None) or None,
                    getattr(r, "doi", None) or None,
                ))
        except Exception as e:
            print(f"[warn] topic {topic} failed: {type(e).__name__}: {e}", flush=True)
            time.sleep(5)
        time.sleep(2)

    if not rows:
        print(f"[FAIL] fetched={fetched} rows=0 (network or API issue)", flush=True)
        return 1

    try:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        con = duckdb.connect(str(db_path), config={"memory_limit": "2GB"})
        con.execute(CREATE_SQL)
        inserted = 0
        for row in rows:
            before = con.execute("select 1 from papers where arxiv_id=?", [row[0]]).fetchone()
            con.execute(INSERT_SQL, row)
            if before is None:
                inserted += 1
        total = con.execute("select count(*) from papers").fetchone()[0]
        con.close()
    except Exception as e:
        print(f"[FAIL] db error: {type(e).__name__}: {e}", flush=True)
        return 2

    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{stamp}] fetched={fetched} unique={len(rows)} inserted={inserted} total={total} days_back={args.days} db={db_path.name}"
    print(line, flush=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
