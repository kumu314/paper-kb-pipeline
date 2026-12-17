# Paper Knowledge Graph & Knowledge Base — Build Report

**Snapshot**: 2026-12-17 · data source: arXiv metadata (DuckDB canonical)
**Artifact**: `kg.db` (SQLite, single file) + CLI (`kg_query.py`)

---

## 1. Scale

| layer | contents | size |
|---|---|---|
| papers | full metadata (title/authors/abstract/categories/dates) | **18,968** |
| full-text index | FTS5 on title+abstract | 18,968 rows |
| graph nodes | paper 18,968 · **author 66,165** · category 130 · theme 7 | **85,270** |
| graph edges | authored_by 96,728 · **co_author 603,082** · in_category 35,104 · in_theme 23,256 | **758,170** |
| classification | 17-label multi-label taxonomy | 54,085 labels · avg 2.85/paper · 904 unclassified (4.8%) |
| citations | OpenAlex `cited_by_count` | 15,496 / 18,968 = **81.7%** |
| snapshots | monthly month × category / month × theme | 2026-10 (24 days) · 2026-11 (30 days) · 2026-12 (16 days) |

Published range: 2026-10-08 → 2026-12-16 (arXiv search index lags 3–4 days).

## 2. The four graph edge kinds

1. **authored_by** — paper → author (96,728). Author nodes carry paper counts as metadata.
2. **co_author** — author ↔ author (603,082, `weight` = number of shared papers).
3. **in_category** — paper → arXiv category (35,104), 130 categories incl. cross-lists.
4. **in_theme** — paper → coarse theme (23,256), 7 themes via regex on title+first-600-chars.

## 3. Observations (recomputed from kg.db)

**Monthly rate** (papers per day): 2026-11 = 9,965 papers / 30 days = 332.2/day;
2026-12 (partial, 16 days) = 7,981 papers / 16 days = **498.8/day**.

> Sampling-depth caveat: earlier cross-month comparisons were distorted by catch-up
> sampling depth (shallow backfill vs deep recent window). After two deep catch-up
> passes on both months, December genuinely leads November (year-end surge).

**Theme tags** (coarse, multi-labelled): 视觉/多模态 · 评测/Benchmark · 对齐/训练 ·
Agent/多智能体 · 安全/对抗 · RAG/检索 · 推理/CoT.

**Top-cited papers** are recent by definition (corpus only spans Oct–Dec 2026);
citation counts will keep growing over time.

## 4. Usage

```bash
python -I kg_query.py search "watermark" 10    # FTS5 full-text
python -I kg_query.py author "Yang Liu" 5      # author papers + co-authors
python -I kg_query.py labels                   # label distribution
python -I kg_query.py label "Agent/智能体" 8
python -I kg_query.py trend-months
python -I kg_query.py report 2026-12 draft.md
```

Rebuild (idempotent, drop-and-recreate):

```bash
python -I kg_build.py <canonical.duckdb> kg.db
```

## 5. Known limits (honest list)

1. **Author names not disambiguated** — "Yang Liu" may be several people; spelling
   variants ("K. S." vs "K S") count as different authors.
2. **No citation-graph edges** — only OpenAlex `cited_by_count`; reference-level edges
   need another data source (Semantic Scholar / OpenAlex references).
3. **Themes/labels are regex heuristics** — "mentions the area" ≠ "is exclusively the area".
4. **Published window** — arXiv search index lags 3–4 days; older months are partially
   covered by sorted sampling.
5. **No full text** — metadata-only knowledge base (abstracts are public arXiv metadata).

## 6. Ties to the collection line

- Canonical DB is fed by `daily_collect.py` (idempotent, normalized arXiv ids).
- `kg.db` rebuild is seconds-level; rerun after any large catch-up collection.
- Metrics can be recomputed anytime — all numbers here are reproducible.
