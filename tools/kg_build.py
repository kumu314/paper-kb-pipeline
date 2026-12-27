"""kg_build.py - build knowledge graph + knowledge base from canonical paper DB.

Source : DuckDB canonical (papers table, metadata only)
Output : kg.db (SQLite) with these layers:
  1. papers        - copied metadata (the searchable knowledge base)
  2. papers_fts    - FTS5 full-text index on title+abstract
  3. nodes         - KG nodes: paper / author / category / theme
  4. edges         - KG edges: authored_by / in_category / in_theme / co_author
  5. monthly_*     - monthly snapshots (month x category / month x theme)
  6. paper_labels  - 17-label multi-label taxonomy (rule-based)
  7. citations     - OpenAlex citation counts (preserved across rebuilds)

Re-runnable: drop-and-rebuild (idempotent, always mirrors source).
Usage: python -I kg_build.py <duckdb_path> [kg_db_path] [labels.json]
"""
import json
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime

import duckdb

THEMES = {
    "Agent/多智能体": r"agent|multi-agent|agentic|swarm|tool use|tool-use|llm-as",
    "推理/CoT": r"reasoning|chain-of-thought|cot\b|thinking|deliberat",
    "RAG/检索": r"retriev|\brag\b|rag-|knowledge graph|memory",
    "评测/Benchmark": r"benchmark|evaluation|evaluating|leaderboard|judge",
    "安全/对抗": r"attack|jailbreak|adversar|safety|privacy|watermark|backdoor|injection",
    "视觉/多模态": r"vision|video|image|multimodal|vlm|diffusion|generation",
    "对齐/训练": r"alignment|rlhf|fine-tun|finetun|pretrain|distill|quantiz|efficient",
}

# fine-grained multi-label taxonomy (title + full abstract, a paper may carry several)
LABELS = {
    "大模型/语言模型": r"\bllm\b|large language model|language models?\b|\bgpt\b|chatgpt|instruction-tuned",
    "视觉/多模态": r"\bimage\b|\bvideo\b|vision|visual|multimodal|multi-modal|\bvlm\b|diffusion|text-to-image|image generation|segmentation|detection",
    "Agent/智能体": r"\bagents?\b|multi-agent|agentic|tool use|tool-use|tool-calling|web agent|gui agent",
    "推理/规划": r"reasoning|chain-of-thought|\bcot\b|planning|math reasoning|logical|problem-solving|test-time",
    "RAG/检索增强": r"retrieval-augmented|\brag\b|retrieval|knowledge-intensive|memory-augmented|long-context retrieval",
    "对齐/训练技术": r"rlhf|alignment|fine-tun|finetun|instruction tuning|pretrain|distill|quantiz|\blora\b|\bpeft\b|efficient (training|inference)|test-time scaling",
    "评测/基准": r"benchmark|evaluation|evaluating|leaderboard|\bjudge\b|\bevals?\b",
    "安全/对抗/隐私": r"attack|jailbreak|adversar|\bsafety\b|privacy|watermark|backdoor|injection|hallucination|robustness",
    "机器人/具身": r"\brobots?\b|robotic|embodied|manipulation|navigation|locomotion|dexterous|\bhumanoid\b",
    "语音/音频": r"\bspeech\b|\baudio\b|voice|acoustic|\btts\b|\basr\b|music generation",
    "图/知识图谱": r"knowledge graph|graph neural|\bgnn\b|ontology|graph learning|graph structure",
    "推荐/信息检索": r"recommend|recommender|information retrieval|\branking\b|click-through|search engine|advertising",
    "AI4Science/医疗": r"protein|molecule|molecular|drug|medical|clinical|health|diagnos|biomedical|biology|climate|weather|astronom|physics|chemistry|materials",
    "代码/软件工程": r"code generation|programming|software engineering|program repair|\bcoding\b|developer|repository",
    "金融/量化": r"financial|finance|\bstock\b|trading|\bmarket\b|portfolio|quantitative",
    "理论/优化": r"theoretical|convergence|generalization|sample complexity|regret|optimization theory|lower bound",
    "时间序列/时空": r"time series|time-series|trajectory|traffic|spatio-temporal|forecasting|\bstock movement|urban",
}


def themes_of(text: str):
    t = (text or "")[:600].lower()
    return [name for name, pat in THEMES.items() if re.search(pat, t)]


def main():
    global LABELS
    src = sys.argv[1]
    out = sys.argv[2] if len(sys.argv) > 2 else "kg.db"
    if len(sys.argv) > 3:  # optional labels taxonomy override (JSON: {label: regex})
        with open(sys.argv[3], encoding="utf-8") as f:
            LABELS = json.load(f)
        print(f"[config] labels taxonomy overridden: {len(LABELS)} labels", flush=True)

    dcon = duckdb.connect(src, read_only=True, config={"memory_limit": "2GB"})
    papers = dcon.execute("""
        select arxiv_id, title, authors, abstract, categories, primary_category,
               published, updated, pdf_url, html_url, collected_at,
               comment, journal_ref, doi
        from papers order by published
    """).fetchall()
    dcon.close()

    # disk-space guard: abort BEFORE touching the existing kg.db if the target volume
    # cannot hold the rebuilt database (~13 KB/paper observed at 19k papers, linear scaling)
    import os
    import shutil
    out_dir = os.path.dirname(os.path.abspath(out)) or "."
    need = len(papers) * 14000
    try:
        free = shutil.disk_usage(out_dir).free
    except OSError:
        free = None
    if free is not None and free < need:
        print(f"[ABORT] disk free {free/1e9:.2f} GB < estimated rebuild need {need/1e9:.2f} GB "
              f"({len(papers)} papers); existing kg.db left untouched", flush=True)
        sys.exit(1)

    con = sqlite3.connect(out)
    cur = con.cursor()
    # preserve enrichment layer across rebuild (citations are fetched externally, not derivable from papers)
    prior_citations = []
    try:
        prior_citations = cur.execute(
            "select arxiv_id, cited_by_count, publication_year, fetched_at from citations").fetchall()
    except sqlite3.OperationalError:
        pass
    if prior_citations:
        print(f"[keep] carrying {len(prior_citations)} citation rows across rebuild", flush=True)
    cur.executescript("""
    drop table if exists papers;
    drop table if exists papers_fts;
    drop table if exists nodes;
    drop table if exists edges;
    drop table if exists kg_stats;

    create table papers (
        arxiv_id text primary key,
        title text not null,
        authors text,
        abstract text,
        categories text,
        primary_category text,
        published text,
        updated text,
        pdf_url text,
        html_url text,
        collected_at text,
        comment text,
        journal_ref text,
        doi text
    );
    create virtual table papers_fts using fts5(arxiv_id, title, abstract, tokenize='unicode61');
    create table nodes (
        id text primary key,
        kind text not null,
        label text not null,
        meta text
    );
    create index idx_nodes_kind on nodes(kind);
    create table edges (
        src text not null,
        dst text not null,
        kind text not null,
        weight real not null default 1,
        meta text,
        primary key (src, dst, kind)
    );
    create index idx_edges_src on edges(src, kind);
    create index idx_edges_dst on edges(dst, kind);
    drop table if exists monthly_stats;
    drop table if exists monthly_theme_stats;
    create table monthly_stats (
        month text not null,
        category text not null,
        papers integer not null,
        primary key (month, category)
    );
    create table monthly_theme_stats (
        month text not null,
        theme text not null,
        papers integer not null,
        primary key (month, theme)
    );
    drop table if exists paper_labels;
    drop table if exists label_stats;
    create table paper_labels (
        arxiv_id text not null,
        label text not null,
        primary key (arxiv_id, label)
    );
    create table label_stats (
        label text primary key,
        papers integer not null
    );
    create table if not exists citations (
        arxiv_id text primary key,
        cited_by_count integer,
        publication_year integer,
        fetched_at text
    );
    """)

    n_auth_nodes, n_edge_auth = 0, 0
    coauth = defaultdict(lambda: defaultdict(int))
    cat_nodes, theme_nodes = set(), set()
    month_cat = Counter()
    month_theme = Counter()
    month_days = defaultdict(set)

    rows = []
    fts_rows = []
    label_rows = []
    label_counter = Counter()
    n_unlabeled = 0
    label_sum = 0
    for (aid, title, authors, abstract, cats, pc, pub, upd, pdf, html, coll, cm, jr, doi) in papers:
        rows.append((aid, title, json.dumps(authors or []), abstract,
                     json.dumps(cats or []), pc, str(pub), str(upd), pdf, html, str(coll), cm, jr, doi))
        fts_rows.append((aid, title, abstract or ""))
        mon = str(pub)[:7]
        month_days[mon].add(str(pub)[:10])
        if pc:
            month_cat[(mon, pc)] += 1
        text = title + " " + (abstract or "")
        full = ((title or "") + " \n " + (abstract or "")).lower()
        n_lab = 0
        for name, pat in LABELS.items():
            if re.search(pat, full):
                label_rows.append((aid, name))
                label_counter[name] += 1
                n_lab += 1
        label_sum += n_lab
        if n_lab == 0:
            n_unlabeled += 1
        for th in themes_of(text):
            theme_nodes.add(th)
            month_theme[(mon, th)] += 1
            cur.execute("insert or replace into edges values (?,?,?,?,'')",
                        (aid, th, "in_theme", 1))
        for c in (cats or []):
            cat_nodes.add(c)
            cur.execute("insert or replace into edges values (?,?,?,?,'')",
                        (aid, c, "in_category", 1))
        names = authors or []
        for i, a in enumerate(names):
            cur.execute("insert or replace into edges values (?,?,?,?,'')",
                        (aid, a, "authored_by", 1))
            n_edge_auth += 1
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                pair = (a, b) if a < b else (b, a)
                coauth[pair[0]][pair[1]] += 1

    cur.executemany("insert into papers values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    cur.executemany("insert into papers_fts values (?,?,?)", fts_rows)

    # author nodes + co-author edges
    author_degrees = cur.execute(
        "select dst, count(*) from edges where kind='authored_by' group by dst").fetchall()
    for a, deg in author_degrees:
        cur.execute("insert or replace into nodes values (?,?,?,?)",
                    (a, "author", a, json.dumps({"papers": deg})))
        n_auth_nodes += 1
    co_edges = 0
    for a, nbrs in coauth.items():
        for b, w in nbrs.items():
            cur.execute("insert or replace into edges values (?,?,?,?,'')",
                        (a, b, "co_author", w))
            co_edges += 1

    for c in sorted(cat_nodes):
        n = cur.execute("select count(*) from edges where kind='in_category' and dst=?",
                        [c]).fetchone()[0]
        cur.execute("insert or replace into nodes values (?,?,?,?)",
                    (c, "category", c, json.dumps({"papers": n})))
    for th in sorted(theme_nodes):
        n = cur.execute("select count(*) from edges where kind='in_theme' and dst=?",
                        [th]).fetchone()[0]
        cur.execute("insert or replace into nodes values (?,?,?,?)",
                    (th, "theme", th, json.dumps({"papers": n})))
    for (aid, title, _a, _ab, _c, pc, pub, *_r) in papers:
        cur.execute("insert or replace into nodes values (?,?,?,?)",
                    (aid, "paper", title[:120], json.dumps({"published": str(pub)[:10], "primary_category": pc})))

    # monthly snapshots (derived at rebuild time; recomputed from papers, always consistent)
    cur.executemany("insert or replace into monthly_stats values (?,?,?)",
                    [(m, c, n) for (m, c), n in sorted(month_cat.items())])
    cur.executemany("insert or replace into monthly_theme_stats values (?,?,?)",
                    [(m, t, n) for (m, t), n in sorted(month_theme.items())])
    # fine-grained classification layer
    cur.executemany("insert or replace into paper_labels values (?,?)", label_rows)
    cur.executemany("insert or replace into label_stats values (?,?)",
                    sorted(label_counter.items(), key=lambda x: -x[1]))
    # enrichment layer restore
    cur.executemany("insert or replace into citations values (?,?,?,?)", prior_citations)
    months_covered = ",".join(sorted(month_days.keys()))
    month_day_counts = ",".join(f"{m}:{len(d)}" for m, d in sorted(month_days.items()))

    totals = {
        "built_at": datetime.now().isoformat(timespec="seconds"),
        "source_duckdb": src,
        "papers": len(papers),
        "nodes_authors": n_auth_nodes,
        "nodes_categories": len(cat_nodes),
        "nodes_themes": len(theme_nodes),
        "nodes_papers": len(papers),
        "edges_authored_by": n_edge_auth,
        "edges_co_author": co_edges,
        "edges_in_category": cur.execute(
            "select count(*) from edges where kind='in_category'").fetchone()[0],
        "edges_in_theme": cur.execute(
            "select count(*) from edges where kind='in_theme'").fetchone()[0],
        "months_covered": months_covered,
        "month_days": month_day_counts,
        "labels_taxonomy": len(LABELS),
        "labels_assigned": sum(label_counter.values()),
        "labels_avg_per_paper": round(label_sum / max(len(papers), 1), 2),
        "labels_unclassified": n_unlabeled,
    }
    cur.execute("create table kg_stats (key text primary key, value text)")
    cur.executemany("insert into kg_stats values (?,?)", list(totals.items()))
    con.commit()
    con.close()
    print("[DONE] kg.db built:", json.dumps(totals, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
