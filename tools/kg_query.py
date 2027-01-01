"""kg_query.py - query the paper knowledge base / knowledge graph (kg.db).

Subcommands:
  stats                          - build totals
  search <keyword> [N]           - FTS5 full-text on title+abstract
  author <name> [N]              - author's papers + top co-authors
  coauthors <name> [N]           - co-author network 1-hop (weighted)
  theme <name> [N]               - papers in a coarse theme (newest first)
  category <code> [N]            - papers in an arXiv category (newest first)
  label <name> [N]               - papers in a fine-grained label
  labels                         - label distribution
  top-authors [N]                - by paper count
  top-coauthor-pairs [N]         - strongest collaborations
  top-cited [N]                  - highest cited papers (OpenAlex)
  trend                          - monthly published counts + theme totals
  trend-months                   - monthly rates, theme x month matrix, MoM deltas
  report <YYYY-MM> [outfile.md]  - monthly report draft
Usage: python -I kg_query.py <cmd> [args...] [--db kg.db]
"""
import argparse
import json
from pathlib import Path
import sqlite3
import sys

DB = "kg.db"


def q(con, sql, args=()):
    return con.execute(sql, args).fetchall()


def coauthor_rows(con, name, limit):
    # Each collaboration is stored only once, with the names in lexical order.
    return q(con, """select dst as colleague, weight from edges where kind='co_author' and src=?
                     union all
                     select src as colleague, weight from edges where kind='co_author' and dst=? and src<>dst
                     order by weight desc, colleague limit ?""", [name, name, limit])


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument("--db", default=DB, help="existing SQLite knowledge base (default: kg.db)")
    cli.add_argument("cmd")
    cli.add_argument("rest", nargs="*")
    options = cli.parse_intermixed_args()
    cmd, rest = options.cmd, options.rest
    if cmd in {"search", "label", "author", "coauthors", "theme", "category", "report"} and not rest:
        cli.error(f"{cmd} requires an argument")
    if cmd == "search" and not rest[0].strip():
        cli.error("search needs a nonempty keyword")
    if cmd in {"top-cited", "top-authors", "top-coauthor-pairs"}:
        raw_limit = rest[0] if rest else None
    else:
        raw_limit = rest[1] if len(rest) > 1 and cmd != "report" else None
    if raw_limit is not None and (not raw_limit.isdecimal() or int(raw_limit) < 1):
        cli.error("result limit must be a positive integer")
    limit = int(raw_limit) if raw_limit is not None else 10
    database = Path(options.db).resolve()
    try:
        con = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
    except sqlite3.OperationalError as exc:
        print(f"cannot open knowledge base {database}: {exc}", file=sys.stderr)
        return 2
    con.row_factory = sqlite3.Row

    if cmd == "accepted":
        # papers whose arXiv comment mentions acceptance at a conference (author-reported)
        kw = rest[0] if rest else ""
        rows = q(con, """select p.arxiv_id, p.title, p.published, p.comment
                         from papers p where p.comment is not null
                         order by p.published desc limit ?""", [limit])
        import re as _re
        pats = [r"accepted", r"\baccept\b", r"to appear", r"published in"]
        seen = 0
        for r in rows:
            cm = r["comment"] or ""
            if kw and kw.lower() not in cm.lower():
                continue
            if not any(_re.search(p, cm, _re.I) for p in pats):
                continue
            print(f"[{r['published'][:10]}] {r['arxiv_id']}  {r['title'][:70]}")
            print(f"    {cm[:110]}")
            seen += 1
        print(f"-- {seen} acceptance mentions (of {len(rows)} comments scanned)")
    elif cmd == "code":
        kw = rest[0] if rest else ""
        rows = q(con, """select p.arxiv_id, p.title, p.comment
                         from papers p where p.comment like '%github.com/%'
                         order by p.published desc limit ?""", [limit])
        for r in rows:
            cm = r["comment"] or ""
            if kw and kw.lower() not in cm.lower():
                continue
            print(f"  {r['arxiv_id']}  {r['title'][:60]}  |  {cm[:90]}")
        print(f"-- {len(rows)} papers with GitHub links in comment")
    elif cmd == "top-cited":
        rows = q(con, """select p.arxiv_id, p.title, p.published, c.cited_by_count
                         from citations c join papers p on p.arxiv_id=c.arxiv_id
                         order by c.cited_by_count desc limit ?""", [limit])
        n = q(con, "select count(*) from citations")[0][0]
        print(f"top-cited (of {n} papers with citation data):")
        for r in rows:
            print(f"  {int(r['cited_by_count']):6d}x  [{r['published'][:10]}] {r['title'][:72]}")
    elif cmd == "labels":
        rows = q(con, "select label, papers from label_stats order by papers desc")
        tot = q(con, "select count(*) from papers")[0][0]
        meta = dict(q(con, "select key, value from kg_stats"))
        print(f"corpus {tot} papers, taxonomy {meta.get('labels_taxonomy')} labels, "
              f"avg {meta.get('labels_avg_per_paper')}/paper, unclassified {meta.get('labels_unclassified')}")
        for r in rows:
            print(f"{r['papers']:6d}  {r['label']}  ({r['papers'] / tot * 100:.1f}%)")
    elif cmd == "label":
        name = rest[0]
        rows = q(con, """select p.arxiv_id, p.title, p.published, p.primary_category
                         from paper_labels l join papers p on p.arxiv_id=l.arxiv_id
                         where l.label=? order by p.published desc limit ?""", [name, limit])
        n = q(con, "select papers from label_stats where label=?", [name])
        print(f"label '{name}': showing {len(rows)} of {n[0][0] if n else 0}")
        for r in rows:
            print(f"  [{r['published'][:10]}]({r['primary_category']}) {r['arxiv_id']}  {r['title'][:80]}")
    elif cmd == "stats":
        for k, v in q(con, "select key, value from kg_stats"):
            print(f"{k}: {v}")
    elif cmd == "search":
        kw = rest[0]
        # CLI keywords are text, not FTS syntax. Quote both alternatives so
        # hyphenated terms, C++, embedded quotes and operator words stay literal.
        quote_term = lambda term: '"' + term.replace('"', '""') + '"'
        terms = kw.split()
        expression = quote_term(kw)
        if len(terms) > 1:
            expression += " OR (" + " AND ".join(map(quote_term, terms)) + ")"
        rows = q(con, """select p.arxiv_id, p.title, p.authors, p.published
                         from papers_fts f join papers p on p.arxiv_id = f.arxiv_id
                         where papers_fts match ? order by rank limit ?""",
                  [expression, limit])
        for r in rows:
            print(f"[{r['published'][:10]}] {r['arxiv_id']}  {r['title'][:90]}")
            print(f"    authors: {', '.join(json.loads(r['authors'])[:4])}")
        print(f"-- {len(rows)} hits for '{kw}'")
    elif cmd == "author":
        name = rest[0]
        papers = q(con, """select p.* from edges e join papers p on p.arxiv_id=e.src
                           where e.kind='authored_by' and e.dst=? order by p.published desc limit ?""",
                   [name, limit])
        print(f"{name}: {len(papers)} papers (showing up to {limit})")
        for p in papers:
            print(f"  [{p['published'][:10]}] {p['arxiv_id']}  {p['title'][:80]}")
        co = coauthor_rows(con, name, 5)
        print("  top co-authors: " + ", ".join(f"{row['colleague']}({int(row['weight'])})" for row in co))
    elif cmd == "coauthors":
        for row in coauthor_rows(con, rest[0], limit):
            print(f"{int(row['weight']):3d}x  {row['colleague']}")
    elif cmd == "theme":
        th = rest[0]
        rows = q(con, """select p.arxiv_id, p.title, p.published, p.primary_category
                         from edges e join papers p on p.arxiv_id=e.src
                         where e.kind='in_theme' and e.dst=? order by p.published desc limit ?""",
                 [th, limit])
        print(f"theme '{th}': showing {len(rows)} of "
              f"{q(con, 'select count(*) from edges where kind=? and dst=?', ['in_theme', th])[0][0]}")
        for r in rows:
            print(f"  [{r['published'][:10]}]({r['primary_category']}) {r['arxiv_id']}  {r['title'][:80]}")
    elif cmd == "category":
        c = rest[0]
        rows = q(con, """select p.arxiv_id, p.title, p.published
                         from edges e join papers p on p.arxiv_id=e.src
                         where e.kind='in_category' and e.dst=? order by p.published desc limit ?""",
                 [c, limit])
        print(f"category '{c}': showing {len(rows)} of "
              f"{q(con, 'select count(*) from edges where kind=? and dst=?', ['in_category', c])[0][0]}")
        for r in rows:
            print(f"  [{r['published'][:10]}] {r['arxiv_id']}  {r['title'][:80]}")
    elif cmd == "top-authors":
        rows = q(con, """select n.label, json_extract(n.meta,'$.papers') deg from nodes n
                         where n.kind='author' order by deg desc limit ?""", [limit])
        for r in rows:
            print(f"{r['deg']:4d}  {r['label']}")
    elif cmd == "top-coauthor-pairs":
        rows = q(con, """select src, dst, weight from edges where kind='co_author'
                         order by weight desc limit ?""", [limit])
        for r in rows:
            print(f"{int(r['weight']):3d}x  {r['src']}  <->  {r['dst']}")
    elif cmd == "trend":
        rows = q(con, """select substr(published,1,7) m, count(*) from papers group by 1 order by 1""")
        for m, n in rows:
            print(f"{m}: {n}")
        th = q(con, """select e.dst, count(*) from edges e join papers p on p.arxiv_id=e.src
                       where e.kind='in_theme' group by e.dst order by 2 desc""")
        print("-- themes overall:")
        for d, n in th:
            print(f"  {d}: {n}")
    elif cmd == "trend-months":
        months = [r[0] for r in q(con, "select distinct month from monthly_stats order by month")]
        daymap = {}
        row = q(con, "select value from kg_stats where key='month_days'")
        if row:
            for pair in row[0][0].split(","):
                m, d = pair.split(":")
                daymap[m] = int(d)
        print("== month totals (papers / days-covered / per-day rate) ==")
        for m in months:
            tot = q(con, "select sum(papers) from monthly_stats where month=?", [m])[0][0]
            rate = tot / daymap[m] if daymap.get(m) else 0
            print(f"  {m}: {tot} papers / {daymap.get(m, '?')} days / {rate:.1f}/day"
                  + ("  [partial month]" if m == months[-1] else ""))
        print("== theme x month (papers) ==")
        themes = [r[0] for r in q(con, "select distinct theme from monthly_theme_stats order by theme")]
        mat = {t: {m: q(con, "select papers from monthly_theme_stats where month=? and theme=?",
                          [m, t])[0][0] for m in months} for t in themes}
        header = "  theme".ljust(20) + "".join(m[2:] for m in months)
        print(header)
        for t in themes:
            print(t.ljust(20) + "".join(f"{mat[t][m]:>6}" for m in months))
        rate_mult = {m: (1 / daymap[m]) if daymap.get(m) else 0 for m in months}
        print("== latest vs previous month (per-day rate delta) ==")
        if len(months) >= 2:
            last, pv = months[-1], months[-2]
            for t in themes:
                rp = mat[t][pv] * rate_mult[pv]
                rl = mat[t][last] * rate_mult[last]
                d = (rl - rp) / rp * 100 if rp > 0 else float("nan")
                tag = "RISING" if d >= 20 else ("EASING" if d <= -20 else "~")
                print(f"  {t}: {rp:.2f}/day -> {rl:.2f}/day  ({d:+.0f}%) {tag}")
    elif cmd == "report":
        mon = rest[0]
        out = rest[1] if len(rest) > 1 else None
        months = [r[0] for r in q(con, "select distinct month from monthly_stats order by month")]
        pv = months[months.index(mon) - 1] if mon in months and months.index(mon) > 0 else None
        md_row = q(con, "select value from kg_stats where key='month_days'")
        mdmap = {p.split(":")[0]: p.split(":")[1] for p in (md_row[0][0].split(",") if md_row else [])}
        days = mdmap.get(mon, "?")
        tot = q(con, "select sum(papers) from monthly_stats where month=?", [mon])[0][0]
        if tot is None:
            msg = f"month {mon} has no data yet (not collected)"
            if out:
                print(f"[skip] {msg}")
            else:
                sys.stdout.buffer.write((msg + "\n").encode("utf-8"))
            con.close()
            return 0
        L = [f"# 月报底稿 {mon}（自动生成，人审后可发布）", ""]
        L.append(f"- 本月入库 {tot} 篇 / 覆盖 {days} 个发布日（部分月，含索引滞后），上一月：{pv or '无'}")
        L.append(f"- ⚠️ 采样深度声明：{months[0] if months else '?'} 月为浅采样回溯（历史窗口受 --per-topic 上限约束），"
                 f"最近月份为深采样。**两月速率对比当前主要反映采样深度差异，不代表领域真实增速**；"
                 f"自两个连续月份达到同等采样深度起，速率对比才具解读价值。")
        L.append("")
        L.append("## 类目分布")
        L.append("| 类目 | 本月 | " + (f"上月 | 变化 |" if pv else "|"))
        L.append("|---|---|" + ("---|---|" if pv else "|"))
        for c, n in q(con, "select category, papers from monthly_stats where month=? order by papers desc limit 10", [mon]):
            if pv:
                p = q(con, "select papers from monthly_stats where month=? and category=?", [pv, c])
                p = p[0][0] if p else 0
                L.append(f"| {c} | {n} | {p} | {(n - p) / p * 100:+.0f}% |" if p else f"| {c} | {n} | 0 | new |")
            else:
                L.append(f"| {c} | {n} | |")
        L.append("")
        L.append("## 主题热度（标题+摘要正则）")
        L.append("| 主题 | 本月 | " + (f"上月 | 速率变化 |" if pv else "|"))
        L.append("|---|---|" + ("---|---|" if pv else "|"))
        md_raw = q(con, "select value from kg_stats where key='month_days'")[0][0]
        daysmap = {p.split(":")[0]: int(p.split(":")[1]) for p in md_raw.split(",")}
        for t, n in q(con, "select theme, papers from monthly_theme_stats where month=? order by papers desc", [mon]):
            if pv:
                p = q(con, "select papers from monthly_theme_stats where month=? and theme=?", [pv, t])[0][0]
                if p and daysmap.get(pv) and daysmap.get(mon):
                    rp, rl = p / daysmap[pv], n / daysmap[mon]
                    d = (rl - rp) / rp * 100
                    L.append(f"| {t} | {n} | {p} | {d:+.0f}%/day |")
                else:
                    L.append(f"| {t} | {n} | {p} | - |")
            else:
                L.append(f"| {t} | {n} | |")
        L.append("")
        L.append("## 本月最高产作者 Top10")
        rows = q(con, """select e.dst, count(*) from edges e join papers p on p.arxiv_id=e.src
                         where e.kind='authored_by' and substr(p.published,1,7)=?
                         group by e.dst order by 2 desc limit 10""", [mon])
        for a, n in rows:
            L.append(f"- {a}（{n} 篇）")
        L.append("")
        L.append("## 本月最新 10 篇")
        for r in q(con, "select arxiv_id, title, primary_category, published from papers where substr(published,1,7)=? order by published desc limit 10", [mon]):
            L.append(f"- [{r['primary_category']}] {r['title'][:76]} · {r['published'][:10]} · https://arxiv.org/abs/{r['arxiv_id']}")
        L.append("")
        L.append("---")
        L.append("*由 kg_query.py report 命令从 kg.db 现算生成；数字可复跑。同名作者未消歧。*")
        text = "\n".join(L)
        if out:
            with open(out, "w", encoding="utf-8") as f:
                f.write(text)
            print(f"[DONE] report -> {out}")
        else:
            sys.stdout.buffer.write((text + "\n").encode("utf-8"))
    else:
        print(f"unknown cmd {cmd}")
        return 1
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
