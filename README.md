# paper-kb-pipeline

**arXiv paper flow → self-organizing knowledge base.**
A small, dependency-light pipeline that turns the daily arXiv stream into a queryable
SQLite knowledge base + knowledge graph + monthly intelligence reports.

18,968 papers collected in production (Oct–Dec 2026) · 66,165 author nodes ·
603,082 co-author edges · 17-label taxonomy · OpenAlex citation layer.

---

## What it is

```
arXiv API ──► canonical DuckDB (metadata) ──► knowledge base kg.db (SQLite)
                                              ├─ papers + FTS5 full-text index
                                              ├─ knowledge graph (nodes / edges)
                                              ├─ monthly snapshots (month × category / theme)
                                              ├─ 17-label multi-label classification
                                              └─ citations (OpenAlex)
                                                    │
                                                    ▼
                                            daily/weekly/monthly reports
```

Four small scripts, no API keys, no services:

| script | role |
|---|---|
| `tools/daily_collect.py` | idempotent arXiv metadata collector → DuckDB |
| `tools/kg_build.py` | rebuild `kg.db`: graph + snapshots + 17-label classifier (+ keeps citations across rebuilds) |
| `tools/kg_query.py` | CLI queries (search / author / theme / label / trend / report …) |
| `tools/backfill_citations.py` | OpenAlex citation counts, idempotent top-up |

## Quick start

```bash
pip install arxiv duckdb

# 1. collect (idempotent; re-runs never duplicate or drift)
python -I tools/daily_collect.py --days 7 --per-topic 60
#    → data/intelligence.db (DuckDB)
#    custom instance: --db data/robotics.db --topics cs.RO

# 2. build the knowledge base / graph
python -I tools/kg_build.py data/intelligence.db kg.db
#    optional custom labels: python -I tools/kg_build.py src.db kg.db my_labels.json

# 3. query
python -I tools/kg_query.py search "knowledge graph" 5
python -I tools/kg_query.py author "Yang Liu" 5
python -I tools/kg_query.py labels
python -I tools/kg_query.py trend-months
python -I tools/kg_query.py report 2026-11 out.md

# 4. optional: citation counts from OpenAlex (free, no key)
python -I tools/backfill_citations.py
```

Requirements: Python 3.10+, `arxiv`, `duckdb`. SQLite FTS5 (bundled with Python) for search.

## Layer map (`kg.db`)

| layer | tables | notes |
|---|---|---|
| knowledge base | `papers`, `papers_fts` | full metadata copy + FTS5 (title+abstract) |
| graph | `nodes`, `edges` | paper / author / category / theme nodes; `authored_by`, `co_author` (weighted), `in_category`, `in_theme` |
| monthly snapshots | `monthly_stats`, `monthly_theme_stats`, `kg_stats.month_days` | recomputed at every rebuild |
| classification | `paper_labels`, `label_stats` | 17-label rule taxonomy (title+abstract, multi-label, avg 2.85/paper) |
| citations | `citations` | OpenAlex `cited_by_count`; preserved across rebuilds (enrichment layer) |

Rebuild contract: layers 1–4 are **drop-and-recreate** (always mirror the DuckDB source);
`citations` is **snapshot-and-restore** (fetched externally, not derivable from papers).

## Query cheat sheet

```bash
python -I kg_query.py stats                 # totals
python -I kg_query.py search "watermark" 10  # FTS5
python -I kg_query.py author "Yang Liu" 5    # papers + co-authors
python -I kg_query.py coauthors "Yang Liu" 10
python -I kg_query.py label "Agent/智能体" 8
python -I kg_query.py theme "安全/对抗" 8
python -I kg_query.py top-cited 10           # OpenAlex citation ranking
python -I kg_query.py trend-months           # per-day rates + theme × month + MoM deltas
python -I kg_query.py report 2026-12 report.md
```

## Monthly report discipline

`report <YYYY-MM>` drafts a markdown report from `kg.db` (category table, theme heat,
top authors, newest 10 papers). Every draft carries a **sampling-depth disclaimer**:
cross-month rate comparisons are only meaningful when both months were sampled at the
same depth. (Deep-catch-up sampling changes per-day rates by large factors — we observed
a "−76%" month-over-month that was purely depth, not the field.)

## Automation notes (what we learned running this for months)

- **arXiv search index lags 3–4 days**; burst requests get reset (WinError 10054). Space
  requests ≥3 s, cool down 60–90 s.
- **One query per category** — arXiv API `+` means AND, not OR.
- **Never `INSERT OR REPLACE`** when re-collecting — it drifts `collected_at`. Use
  `INSERT OR IGNORE` + normalized arXiv base id (strip `vN` version suffix).
- **DuckDB needs `memory_limit`** (we use 2 GB) — default ~80% RAM can OOM on tight machines.
- **Disk full ⇒ DuckDB commit rolls back** the whole transaction (db intact, this run lost).
  Check free disk before deep collections.
- **Windows Task Scheduler**: `DisallowStartIfOnBatteries=false`,
  `StartWhenAvailable=true`; in a `.bat` under Task Scheduler `timeout /t` can hang without
  stdin — use `powershell -NoProfile -Command "Start-Sleep -Seconds N"` for retry backoff.
- **OpenAlex**: OR syntax is `filter=doi:A|B|C` (one prefix, pipe-joined). Free pool may
  rate-limit; the backfill is idempotent — re-run to top up.

## Data red lines

- `*.db` (both the DuckDB source and `kg.db`) are **never committed / never published**
  (`.gitignore`). Only tools and reports live in this repo.
- Metadata only: titles/authors/abstracts/categories are public arXiv metadata. No paper
  full text is stored.
- No API keys, no credentials anywhere in the repo.

## Repo layout

```
tools/          daily_collect.py · kg_build.py · kg_query.py · backfill_citations.py
reports/        monthly-report-2026-11.md · monthly-report-2026-12.md · knowledge-base-report.md
```

## Known limits

- Author names are not disambiguated ("Yang Liu" may be several people).
- The 17-label taxonomy is rule-based (regex on title+abstract) — a paper carries a label
  when it *mentions* that area, not necessarily when it *is* that area.
- No citation graph edges (only `cited_by_count`); reference-level edges would need
  Semantic Scholar / OpenAlex references.

## License

MIT
