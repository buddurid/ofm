"""Self-contained HTML reports. No assets, no network, no build step."""

from __future__ import annotations

from pathlib import Path

from ..coverage.digest import Digest
from ..coverage.query import DigestDiff

STYLE = """
 body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;
      margin:2rem;background:#0f1115;color:#e7e9ee}
 h1{font-size:1.25rem} h2{font-size:1.05rem;margin-top:2rem}
 .muted{color:#8b93a7;font-size:.85em}
 table{border-collapse:collapse;width:100%;margin-top:1rem;font-size:.92rem}
 th,td{padding:.5rem .7rem;border-bottom:1px solid #262b36;text-align:right}
 th:nth-child(-n+3),td:nth-child(-n+3){text-align:left}
 thead th{color:#9aa3b8;font-weight:600;border-bottom:2px solid #333a49}
 .pos{color:#4ade80;font-weight:600} .neg{color:#f87171;font-weight:600}
 .zero{color:#6b7280}
 .card{background:#171a21;border:1px solid #262b36;border-radius:10px;
       padding:1rem 1.2rem;margin:1rem 0}
 .big{font-size:1.6rem;font-weight:700}
 code{color:#c3cad9}
"""


def _page(title: str, body: str) -> str:
    return (f'<!doctype html><html><head><meta charset="utf-8">\n'
            f"<title>{title}</title>\n<style>{STYLE}</style></head><body>\n"
            f"<h1>{title}</h1>\n{body}\n</body></html>")


def _sign(value: int | float) -> str:
    cls = "pos" if value > 0 else ("neg" if value < 0 else "zero")
    return f"<span class='{cls}'>{value:+,}</span>"


def render_progress(timeline: list[dict], out: Path, title: str) -> Path:
    """Per-tick coverage, stated as a gain over the corpus we started from."""
    base = timeline[0] if timeline else {}
    last = timeline[-1] if timeline else {}
    rows = []
    for snap in timeline:
        gained = (f"+{snap.get('gained_functions', 0)} fn / "
                  f"+{snap.get('gained_lines', 0)} ln / "
                  f"+{snap.get('gained_branches', 0)} br")
        cls = "pos" if snap.get("gained_functions", 0) > 0 else "zero"
        rows.append(
            f"<tr><td>{snap['tick']}</td><td>{snap['time']}</td>"
            f"<td>{snap['label']}</td><td>{snap['queue']:,}</td>"
            f"<td>{snap['functions']:,} <span class='muted'>"
            f"({snap['functions_pct']}%)</span></td>"
            f"<td>{snap['lines']:,} <span class='muted'>"
            f"({snap['lines_pct']}%)</span></td>"
            f"<td>{snap['branches']:,} <span class='muted'>"
            f"({snap['branches_pct']}%)</span></td>"
            f"<td class='{cls}'>{gained}</td></tr>"
        )
    body = f"""<div class="card">
 <div>Baseline (tick 0): <b>{base.get('functions', 0):,}</b> functions,
 <b>{base.get('lines', 0):,}</b> lines, <b>{base.get('branches', 0):,}</b> branches</div>
 <div>Latest (tick {last.get('tick', 0)}):
 <span class="big">+{last.get('gained_lines', 0):,}</span> lines,
 +{last.get('gained_functions', 0)} functions,
 +{last.get('gained_branches', 0):,} branches vs baseline</div>
</div>
<table><thead><tr>
 <th>tick</th><th>time</th><th>label</th><th>queue</th>
 <th>functions</th><th>lines</th><th>branches</th><th>gained vs baseline</th>
</tr></thead><tbody>
{''.join(rows)}
</tbody></table>"""
    out = Path(out)
    out.write_text(_page(title, body))
    return out


def render_compare(a: Digest, b: Digest, diff: DigestDiff, out: Path,
                   *, label_a: str = "A", label_b: str = "B",
                   title: str = "Coverage comparison") -> Path:
    totals_rows = "".join(
        f"<tr><td>{metric}</td><td>{d['a']:,} <span class='muted'>"
        f"({d['a_pct']}%)</span></td>"
        f"<td>{d['b']:,} <span class='muted'>({d['b_pct']}%)</span></td>"
        f"<td>{_sign(d['delta'])}</td>"
        f"<td>{_sign(d['delta_pct'])} pp</td></tr>"
        for metric, d in diff.totals.items()
    )

    def name_list(names: list[str], limit: int = 40) -> str:
        if not names:
            return "<div class='muted'>none</div>"
        shown = "".join(f"<code>{n}</code><br>" for n in names[:limit])
        extra = len(names) - limit
        return shown + (f"<div class='muted'>+{extra} more</div>" if extra > 0 else "")

    changed_rows = "".join(
        f"<tr><td><code>{d.name}</code></td>"
        f"<td>{d.a.lines_covered if d.a else 0}/{d.a.lines_total if d.a else 0}</td>"
        f"<td>{d.b.lines_covered if d.b else 0}/{d.b.lines_total if d.b else 0}</td>"
        f"<td>{_sign(d.delta_lines)}</td>"
        f"<td class='muted'>{', '.join(f'{x}-{y}' if x != y else str(x) for x, y in d.dark_only_in_b[:4])}</td>"
        f"</tr>"
        for d in diff.changed
    )

    body = f"""<div class="card">
 <b>{label_a}</b> vs <b>{label_b}</b> — same build, different corpora.
</div>
<h2>Totals</h2>
<table><thead><tr><th>metric</th><th>{label_a}</th><th>{label_b}</th>
<th>delta</th><th>delta pct</th></tr></thead>
<tbody>{totals_rows}</tbody></table>

<h2>Functions reached only by {label_a} ({len(diff.functions_only_in_a)})</h2>
{name_list(diff.functions_only_in_a)}

<h2>Functions reached only by {label_b} ({len(diff.functions_only_in_b)})</h2>
{name_list(diff.functions_only_in_b)}

<h2>Same function, different coverage inside</h2>
<table><thead><tr><th>function</th><th>{label_a}</th><th>{label_b}</th>
<th>delta</th><th>dark only in {label_b}</th></tr></thead>
<tbody>{changed_rows}</tbody></table>"""
    out = Path(out)
    out.write_text(_page(title, body))
    return out


def render_dashboard(result, out: Path, *, title: str = "Campaign") -> Path:
    """One row per cycle: what the generator produced and what AFL did with it."""
    rows = []
    for record in result.cycles:
        injected = record.injected
        cls = "pos" if injected else "zero"
        rows.append(
            f"<tr><td>{record.cycle}</td><td>{record.time}</td>"
            f"<td>{record.status}</td><td>{record.duration_sec:.0f}s</td>"
            f"<td>{record.accepted if record.accepted is not None else '—'}</td>"
            f"<td class='{cls}'>{injected}</td>"
            f"<td>{record.queue if record.queue is not None else '—'}</td>"
            f"<td>{record.imported_delta if record.imported_delta is not None else '—'}</td>"
            f"<td>{record.edges_delta if record.edges_delta is not None else '—'}</td>"
            f"<td class='muted'>{record.summary}</td></tr>"
        )
    counters = "  ".join(f"<code>{k}={v}</code>" for k, v in result.stats.items())
    body = f"""<div class="card">
 <div><span class="big">{result.injected_total}</span> inputs injected,
 <b>{len(result.imported)}</b> of them reached the queue</div>
 <div class="muted">{counters}</div>
</div>
<table><thead><tr>
 <th>cycle</th><th>time</th><th>status</th><th>took</th><th>accepted</th>
 <th>injected</th><th>queue</th><th>imported Δ</th><th>edges Δ</th><th>summary</th>
</tr></thead><tbody>
{''.join(rows)}
</tbody></table>"""
    out = Path(out)
    out.write_text(_page(title, body))
    return out
