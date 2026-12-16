"""backfill_citations.py - fetch citation counts from OpenAlex (free, no key) into kg.db.

Matching: arXiv DOI 10.48550/arxiv.<id> (OpenAlex indexes these).
Batch: filter=doi:a|b|... 50 DOIs per call, ~0.5s spacing (polite pool).
Storage: kg.db table `citations (arxiv_id, cited_by_count, publication_year, fetched_at)`.
Preservation: kg_build.py re-inserts existing citations rows after rebuild; re-run this
script any time to top up (idempotent OR REPLACE).

Notes:
  - OpenAlex OR syntax: ONE field prefix + pipe-joined values (doi:a|b|c).
    Repeating the prefix per value (doi:a|doi:b) returns HTTP 400.
  - Request volume is rate limited; some batches may fail. Re-running is safe
    (already-stored ids are skipped) and will top up the missing ones.

Usage: python -I backfill_citations.py
"""
import json
import os
import re
import sqlite3
import sys
import time
import urllib.request
from datetime import datetime, timezone

# Use a direct connection to OpenAlex (bypass local proxy env vars)
for _k in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
    os.environ.pop(_k, None)
os.environ["NO_PROXY"] = "*"

KG = "kg.db"
BATCH = 50
SLEEP = 0.5
UA = "paper-kb-backfill/1.0 (mailto:test@example.com)"


def main():
    con = sqlite3.connect(KG)
    ids = [r[0] for r in con.execute("select arxiv_id from papers order by arxiv_id")]
    total = len(ids)
    print(f"[plan] {total} papers to enrich", flush=True)

    cur = con.cursor()
    cur.execute("""
        create table if not exists citations (
            arxiv_id text primary key,
            cited_by_count integer,
            publication_year integer,
            fetched_at text
        )
    """)
    have = {r[0] for r in cur.execute("select arxiv_id from citations")}
    todo = [i for i in ids if i not in have]
    print(f"[plan] {len(have)} already stored, {len(todo)} to fetch", flush=True)
    if not todo:
        con.close()
        print("[DONE] nothing to fetch", flush=True)
        return 0

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    matched, missing, failed_batches = 0, 0, 0
    for i in range(0, len(todo), BATCH):
        chunk = todo[i:i + BATCH]
        dois = "doi:" + "|".join(f"10.48550/arxiv.{pid}" for pid in chunk)
        url = (f"https://api.openalex.org/works?filter={dois}"
               f"&select=id,doi,cited_by_count,publication_year&per-page={BATCH}")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.loads(r.read())
        except Exception as e:
            failed_batches += 1
            print(f"[warn] batch {i // BATCH} failed: {type(e).__name__}: {e}", flush=True)
            time.sleep(5)
            continue
        by_doi = {}
        for w in data.get("results", []):
            doi = (w.get("doi") or "").lower()
            m = re.match(r"https://doi\.org/10\.48550/arxiv\.(.+)$", doi)
            if m:
                by_doi[m.group(1)] = w
        got = 0
        for pid in chunk:
            w = by_doi.get(pid)
            if w is None:
                missing += 1
                continue
            cur.execute("insert or replace into citations values (?,?,?,?)",
                        (pid, w.get("cited_by_count"), w.get("publication_year"), now))
            matched += 1
            got += 1
        print(f"[batch {i // BATCH}] matched {got}/{len(chunk)}", flush=True)
        time.sleep(SLEEP)

    con.commit()
    n = cur.execute("select count(*) from citations").fetchone()[0]
    print(f"[post] citations stored: {n} (matched this run {matched}, "
          f"not-in-index {missing}, failed-batches {failed_batches})", flush=True)
    con.close()
    if failed_batches > len(todo) // BATCH // 2:
        print("[FAIL] majority of batches failed - network/rate issue", flush=True)
        return 1
    print("[DONE] backfill complete", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
