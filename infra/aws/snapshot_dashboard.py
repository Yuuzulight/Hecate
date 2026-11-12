"""Bounded public warehouse analytics and a dependency-free static dashboard.

Only explicitly selected repository/package statistics leave the warehouse.
No operational logs, RAG questions, evaluation records or credentials are read.
"""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from html import escape
from pathlib import Path
import base64
import hashlib
import json
import math


QUERIES = {
    "sources": """
        SELECT source, repository_count, with_stars, with_downloads, with_language,
               with_created_at, last_extracted_at
        FROM analytics_marts.dim_sources ORDER BY source LIMIT 20
    """,
    "languages": """
        SELECT coalesce(language_normalized, 'Unknown') AS language,
               count(*) AS repositories, sum(stars) AS stars
        FROM analytics_marts.fct_repositories
        WHERE source_key IN (SELECT source_key FROM analytics_marts.dim_sources
                             WHERE source IN ('github', 'gitlab'))
        GROUP BY 1 ORDER BY repositories DESC, language LIMIT 20
    """,
    "popular": """
        SELECT r.name, s.source, r.language, r.stars, r.forks, r.stars_per_fork
        FROM analytics_marts.fct_repositories r
        JOIN analytics_marts.dim_sources s USING (source_key)
        WHERE s.source IN ('github', 'gitlab') AND r.stars IS NOT NULL
        ORDER BY r.stars DESC, r.id LIMIT 20
    """,
    "downloads": """
        SELECT r.name, s.source, r.downloads
        FROM analytics_marts.fct_repositories r
        JOIN analytics_marts.dim_sources s USING (source_key)
        WHERE r.downloads IS NOT NULL
        ORDER BY r.downloads DESC, r.id LIMIT 20
    """,
    "growth": """
        SELECT r.name, s.source, g.as_of, g.days_observed, g.stars_gained_1d,
               g.stars_gained_7d, g.stars_gained_30d, g.stars_growth_pct_7d
        FROM analytics_marts.fct_repository_growth g
        JOIN analytics_marts.fct_repositories r ON r.id = g.repository_id
        JOIN analytics_marts.dim_sources s USING (source_key)
        WHERE s.source IN ('github', 'gitlab') AND g.stars_gained_7d IS NOT NULL
        ORDER BY g.stars_gained_7d DESC, r.id LIMIT 20
    """,
    "momentum_detail": """
        SELECT r.name, s.source, g.as_of, m.momentum, m.growth_component,
               m.usage_component, m.attention_component, m.signals_measured
        FROM analytics_marts.fct_momentum m
        JOIN analytics_marts.fct_repositories r ON r.id = m.repository_id
        JOIN analytics_marts.dim_sources s USING (source_key)
        JOIN analytics_marts.fct_repository_growth g ON g.repository_id = r.id
        WHERE m.signals_measured >= 2
        ORDER BY m.momentum DESC, m.signals_measured DESC, r.id LIMIT 20
    """,
    "stale": """
        SELECT name, source, language, stars, days_since_update
        FROM analytics_staging.stg_repositories
        WHERE stars > 5000 AND days_since_update > 180 AND NOT archived
        ORDER BY days_since_update DESC, id LIMIT 20
    """,
    "discovered": """
        SELECT name, source, stars, loaded_at::date AS discovered_on
        FROM raw_repositories WHERE origin = 'discovered'
        ORDER BY loaded_at DESC, id LIMIT 20
    """,
    "discussion": """
        SELECT r.name, sum(m.posts) AS posts, sum(m.linked_posts) AS linked_posts,
               sum(m.decayed_score) AS attention
        FROM analytics_marts.fct_repository_mentions m
        JOIN analytics_marts.fct_repositories r ON r.id = m.repository_id
        GROUP BY r.id, r.name ORDER BY attention DESC, r.id LIMIT 20
    """,
    "untracked": """
        SELECT split_part(split_part(target_url, '?', 1), '#', 1) AS project,
               posts, platforms, decayed_score AS attention, last_posted_at
        FROM analytics_marts.fct_undiscovered_mentions
        WHERE target_url ~ '^https://(github[.]com|gitlab[.]com|www[.]npmjs[.]com|npmjs[.]com|pypi[.]org)/'
        ORDER BY decayed_score DESC, target_key LIMIT 20
    """,
    "forecasts": """
        SELECT r.name, f.forecast_date, f.baseline_stars, f.predicted_stars_p10,
               f.predicted_stars_p50, f.predicted_stars_p90,
               f.predicted_stars_p50 - f.baseline_stars AS predicted_gain,
               f.suppressed_reason, f.model_version
        FROM repository_forecasts f
        JOIN analytics_marts.fct_repositories r ON r.id = f.repository_id
        WHERE f.horizon_days = 7 AND f.forecast_date =
              (SELECT max(forecast_date) FROM repository_forecasts WHERE horizon_days = 7)
        ORDER BY predicted_gain DESC NULLS LAST, r.id LIMIT 20
    """,
    "forecast_coverage": """
        SELECT forecast_date, count(*) AS total,
               count(*) FILTER (WHERE suppressed_reason IS NULL) AS published,
               count(*) FILTER (WHERE suppressed_reason IS NOT NULL) AS suppressed
        FROM repository_forecasts WHERE horizon_days = 7 AND forecast_date =
             (SELECT max(forecast_date) FROM repository_forecasts WHERE horizon_days = 7)
        GROUP BY forecast_date
    """,
    "coverage": """
        SELECT count(*) AS repositories, count(g.stars_gained_1d) AS with_1d,
               count(g.stars_gained_7d) AS with_7d, count(g.stars_gained_30d) AS with_30d,
               min(g.as_of) AS oldest_data, max(g.as_of) AS newest_data
        FROM analytics_marts.fct_repository_growth g
        JOIN analytics_marts.fct_repositories r ON r.id = g.repository_id
        JOIN analytics_marts.dim_sources s USING (source_key)
        WHERE s.source IN ('github', 'gitlab')
    """,
    "quality": """
        SELECT count(*) AS repositories,
               count(*) FILTER (WHERE url ~ '^https?://') AS with_http_url,
               count(*) FILTER (WHERE created_at <= now()) AS valid_creation_date,
               count(*) FILTER (WHERE created_at IS NULL) AS missing_creation_date,
               count(*) FILTER (WHERE created_at > now()) AS future_creation_date
        FROM analytics_marts.fct_repositories
    """,
    # Difference each repository's adjacent calendar-day observations before
    # aggregation: adding a newly tracked repository must not masquerade as growth.
    "history": """
        WITH changes AS (
            SELECT s.repository_id, s.captured_on, s.stars,
                   lag(s.stars) OVER w AS previous_stars,
                   lag(s.captured_on) OVER w AS previous_date,
                   coalesce(r.language_normalized, 'Unknown') AS language
            FROM repository_snapshots s
            JOIN analytics_marts.fct_repositories r ON r.id = s.repository_id
            JOIN analytics_marts.dim_sources d USING (source_key)
            WHERE d.source IN ('github', 'gitlab') AND s.captured_on >=
                  (SELECT max(captured_on) - 90 FROM repository_snapshots)
            WINDOW w AS (PARTITION BY s.repository_id ORDER BY s.captured_on)
        ), top_languages AS (
            SELECT language FROM changes GROUP BY language
            ORDER BY count(DISTINCT repository_id) DESC, language LIMIT 8
        )
        SELECT captured_on AS day, language, sum(stars - previous_stars) AS stars_gained,
               count(*) AS compared_repositories
        FROM changes WHERE previous_date = captured_on - 1
             AND stars IS NOT NULL AND previous_stars IS NOT NULL
             AND language IN (SELECT language FROM top_languages)
        GROUP BY captured_on, language ORDER BY captured_on, language LIMIT 720
    """,
}

# A bounded catalogue drives filters before ranking, rather than filtering an
# already truncated top-20 list. Histories are bounded separately and labelled.
QUERIES.update({
    "projects": """
        SELECT r.id, r.name, s.source, r.language_normalized AS language,
               split_part(split_part(r.url, '?', 1), '#', 1) AS url,
               CASE WHEN s.source IN ('github', 'gitlab') THEN r.stars END AS stars,
               r.forks, r.downloads, r.days_since_update, r.extracted_at,
               r.stars_per_fork, r.created_at IS NOT NULL AS has_created_at,
               r.loaded_at::date AS discovered_on, raw.origin, raw.archived,
               g.as_of, g.days_observed,
               CASE WHEN s.source IN ('github', 'gitlab') THEN g.stars_gained_1d END AS stars_gained_1d,
               CASE WHEN s.source IN ('github', 'gitlab') THEN g.stars_gained_7d END AS stars_gained_7d,
               CASE WHEN s.source IN ('github', 'gitlab') THEN g.stars_gained_30d END AS stars_gained_30d,
               g.stars_growth_pct_7d, m.momentum,
               m.growth_component, m.usage_component, m.attention_component,
               m.signals_measured, coalesce(a.posts, 0) AS posts,
               coalesce(a.linked_posts, 0) AS linked_posts, a.attention,
               (SELECT count(*) FROM analytics_marts.fct_repositories) AS catalogue_total
        FROM analytics_marts.fct_repositories r
        JOIN analytics_marts.dim_sources s USING (source_key)
        JOIN raw_repositories raw ON raw.id = r.id
        LEFT JOIN analytics_marts.fct_repository_growth g ON g.repository_id = r.id
        LEFT JOIN analytics_marts.fct_momentum m ON m.repository_id = r.id
        LEFT JOIN (SELECT repository_id, sum(posts) AS posts,
                          sum(linked_posts) AS linked_posts, sum(decayed_score) AS attention
                   FROM analytics_marts.fct_repository_mentions GROUP BY repository_id) a ON a.repository_id = r.id
        ORDER BY r.id LIMIT 5000
    """,
    "project_history": """
        WITH targets AS (
            SELECT g.repository_id FROM analytics_marts.fct_repository_growth g
            JOIN analytics_marts.fct_repositories r ON r.id = g.repository_id
            JOIN analytics_marts.dim_sources s USING (source_key)
            WHERE s.source IN ('github', 'gitlab')
            ORDER BY g.stars_gained_7d DESC NULLS LAST, g.repository_id LIMIT 60
        )
        SELECT s.repository_id AS id, s.captured_on AS day, s.stars, s.mention_count
        FROM repository_snapshots s JOIN targets t USING (repository_id)
        WHERE s.captured_on >= (SELECT max(captured_on) - 90 FROM repository_snapshots)
        ORDER BY s.repository_id, s.captured_on LIMIT 5460
    """,
    "project_forecasts": """
        SELECT repository_id AS id, forecast_date, horizon_days, baseline_stars,
               predicted_stars_p10, predicted_stars_p50, predicted_stars_p90,
               suppressed_reason, model_version
        FROM repository_forecasts WHERE forecast_date =
             (SELECT max(forecast_date) FROM repository_forecasts)
        ORDER BY repository_id, horizon_days LIMIT 5000
    """,
    "forecast_outcomes": """
        SELECT f.repository_id AS id, f.forecast_date, f.horizon_days,
               f.baseline_stars, f.predicted_stars_p10, f.predicted_stars_p50,
               f.predicted_stars_p90, f.suppressed_reason, f.model_version,
               f.forecast_date + f.horizon_days AS target_date, s.stars AS actual_stars,
               (SELECT max(captured_on) FROM repository_snapshots) AS observed_through
        FROM repository_forecasts f LEFT JOIN repository_snapshots s
          ON s.repository_id = f.repository_id
         AND s.captured_on = f.forecast_date + f.horizon_days
        WHERE f.forecast_date >= (SELECT max(forecast_date) - 90 FROM repository_forecasts)
        ORDER BY f.forecast_date DESC, f.repository_id, f.horizon_days LIMIT 12000
    """,
    "snapshot_calendar": """
        SELECT captured_on AS day, count(*) AS projects, count(stars) AS with_stars
        FROM repository_snapshots
        WHERE captured_on >= (SELECT max(captured_on) - 90 FROM repository_snapshots)
        GROUP BY captured_on ORDER BY captured_on LIMIT 91
    """,
})


def score_forecasts(rows):
    """Score stored forecasts on exact target-day outcomes, against no change."""
    groups = {}
    for row in rows:
        key = (row["horizon_days"], row["model_version"])
        group = groups.setdefault(key, {"horizon_days": key[0], "model_version": key[1],
            "scored": 0, "pending": 0, "missing_outcome": 0, "suppressed": 0,
            "invalid_prediction": 0, "absolute_error": 0, "baseline_error": 0,
            "band_scored": 0, "inside_band": 0})
        if row.get("suppressed_reason"):
            group["suppressed"] += 1
        elif not row.get("observed_through") or row["target_date"] > row["observed_through"]:
            group["pending"] += 1
        elif row.get("actual_stars") is None:
            group["missing_outcome"] += 1
        elif row.get("predicted_stars_p50") is None or row.get("baseline_stars") is None:
            group["invalid_prediction"] += 1
        else:
            actual = row["actual_stars"]
            group["scored"] += 1
            group["absolute_error"] += abs(actual - row["predicted_stars_p50"])
            group["baseline_error"] += abs(actual - row["baseline_stars"])
            lo, hi = row.get("predicted_stars_p10"), row.get("predicted_stars_p90")
            if lo is not None and hi is not None and lo <= hi:
                group["band_scored"] += 1
                group["inside_band"] += lo <= actual <= hi
    for group in groups.values():
        n = group["scored"]
        error, baseline_error = group.pop("absolute_error"), group.pop("baseline_error")
        group["mae"] = error / n if n else None
        group["baseline_mae"] = baseline_error / n if n else None
        group["improvement_pct"] = (100 * (1 - group["mae"] / group["baseline_mae"])) if group["baseline_mae"] else None
        group["interval_coverage_pct"] = 100 * group["inside_band"] / group["band_scored"] if group["band_scored"] else None
    return list(groups.values())


def freshness(data, generated):
    details = data.get("dashboard", {})
    result = []
    for source in details.get("sources", []):
        raw = source.get("last_extracted_at")
        stamp = datetime.fromisoformat(raw.replace("Z", "+00:00")) if raw else None
        hours = (generated - stamp.replace(tzinfo=stamp.tzinfo or timezone.utc)).total_seconds() / 3600 if stamp else None
        result.append({"source": source["source"], "last_extracted_at": raw,
                       "age_hours": round(hours, 1) if hours is not None else None,
                       "status": "unavailable" if hours is None else "future timestamp" if hours < -1 else "stale" if hours > 36 else "recent"})
    days = [date.fromisoformat(r["day"]) for r in details.get("snapshot_calendar", [])]
    missing = []
    if days:
        current, present = min(days), set(days)
        while current <= max(days):
            if current not in present:
                missing.append(current.isoformat())
            current += timedelta(days=1)
    return {"sources": result, "missing_snapshot_dates": missing,
            "latest_observation": data.get("as_of"),
            "forecast_date": max((r["forecast_date"] for r in details.get("project_forecasts", [])), default=None)}


def serializable(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value) if value.is_finite() else None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def fetch_dashboard(cursor):
    result = {}
    for section, query in QUERIES.items():
        cursor.execute(query)
        columns = [column[0] for column in cursor.description]
        result[section] = [dict(zip(columns, map(serializable, row))) for row in cursor.fetchall()]
    return result


def prepare_insights(data, generated, previous=None):
    """Keep two dated momentum snapshots; same-day retries don't erase comparison."""
    details = data.setdefault("dashboard", {})
    details["freshness"] = freshness(data, generated)
    details["forecast_scores"] = score_forecasts(details.get("forecast_outcomes", []))
    dated = dict(previous or {})
    as_of = data.get("as_of")
    earlier = sorted(key for key in dated if as_of and key < as_of)
    compare_date = earlier[-1] if earlier else None
    comparison = dated.get(compare_date, {})
    for project in details.get("projects", []):
        before = comparison.get(project["id"])
        now = project.get("momentum")
        project["previous_momentum"] = before
        project["previous_momentum_date"] = compare_date
        project["momentum_change"] = now - before if now is not None and before is not None else None
    details["comparison_date"] = compare_date
    if as_of:
        dated[as_of] = {p["id"]: p.get("momentum") for p in details.get("projects", [])}
    return {key: dated[key] for key in sorted(dated)[-2:]}


# The columns are an explicit second allowlist for rendering; never use SELECT *.
PANELS = [
    ("sources", "Sources and field coverage", "Coverage counts; star coverage means positive stars. Extraction times are UTC.",
     [("source", "Source"), ("repository_count", "Projects"), ("with_stars", "With stars"), ("with_downloads", "Downloads"), ("with_language", "Language"), ("with_created_at", "Created date"), ("last_extracted_at", "Last extraction")]),
    ("languages", "Languages", "Top 20 by tracked GitHub/GitLab project count; unknown languages remain visible.",
     [("language", "Language"), ("repositories", "Projects"), ("stars", "Stars")]),
    ("popular", "Most starred", "Top 20 GitHub/GitLab projects. Popularity is cumulative, not growth.",
     [("name", "Project"), ("source", "Source"), ("language", "Language"), ("stars", "Stars"), ("forks", "Forks"), ("stars_per_fork", "Stars / fork")]),
    ("downloads", "Package downloads", "Source-reported download counts; reporting windows differ between registries and are not directly comparable.",
     [("name", "Package"), ("source", "Source"), ("downloads", "Downloads")]),
    ("growth", "Fastest growing", "Ranked by 7-day star gains. Missing history is unavailable, never zero. Windows use the nearest observation on or before the boundary.",
     [("name", "Project"), ("source", "Source"), ("as_of", "As of"), ("days_observed", "Days observed"), ("stars_gained_1d", "1d gain"), ("stars_gained_7d", "7d gain"), ("stars_gained_30d", "30d gain"), ("stars_growth_pct_7d", "7d %")]),
    ("momentum_detail", "Momentum, explained", "Mean of available components; at least two measured signals required. Components use heuristic caps, not probabilities.",
     [("name", "Project"), ("source", "Source"), ("as_of", "As of"), ("momentum", "Score"), ("growth_component", "Growth"), ("usage_component", "Usage"), ("attention_component", "Attention"), ("signals_measured", "Signals")]),
    ("history", "Daily star gains by language", "Last 90 days, top eight languages. Only adjacent calendar-day observations of the same project are compared. Coverage changes; gaps are not filled.",
     [("day", "Day"), ("language", "Language"), ("stars_gained", "Star gain"), ("compared_repositories", "Projects compared")]),
    ("forecasts", "7-day forecasts", "Latest forecast run, top 20 by median predicted gain. P10/P50/P90 are model quantiles, not guaranteed outcomes. Suppressed predictions remain unavailable.",
     [("name", "Project"), ("forecast_date", "Run date"), ("baseline_stars", "Baseline"), ("predicted_stars_p10", "P10 stars"), ("predicted_stars_p50", "P50 stars"), ("predicted_stars_p90", "P90 stars"), ("predicted_gain", "P50 gain"), ("suppressed_reason", "Suppression reason"), ("model_version", "Model")]),
    ("forecast_coverage", "Forecast coverage", "All 7-day rows in the latest forecast run, including suppressed predictions.",
     [("forecast_date", "Run date"), ("total", "Total"), ("published", "Published"), ("suppressed", "Suppressed")]),
    ("stale", "Popular but going stale", "More than 5,000 stars and no update for over 180 days; archived projects excluded.",
     [("name", "Project"), ("source", "Source"), ("language", "Language"), ("stars", "Stars"), ("days_since_update", "Days since update")]),
    ("discussion", "Discussion attention", "Aggregate public mention counts; linked posts have direct URL matches. No post text is exported. Attention uses the warehouse decay score.",
     [("name", "Project"), ("posts", "Posts"), ("linked_posts", "Linked posts"), ("attention", "Attention")]),
    ("untracked", "Discussed but not tracked", "Public project URLs on supported registries only; query strings and fragments removed. No post text is exported.",
     [("project", "Project URL"), ("posts", "Posts"), ("platforms", "Platforms"), ("attention", "Attention"), ("last_posted_at", "Last post")]),
    ("discovered", "Found through discussion", "Latest projects added by discovery rather than the popularity seed.",
     [("name", "Project"), ("source", "Source"), ("stars", "Stars"), ("discovered_on", "Discovered")]),
    ("coverage", "Growth history coverage", "Star history coverage for GitHub and GitLab projects. Each project has its own observation dates.",
     [("repositories", "Projects"), ("with_1d", "1d history"), ("with_7d", "7d history"), ("with_30d", "30d history"), ("oldest_data", "Oldest observation"), ("newest_data", "Newest observation")]),
    ("quality", "Data quality checks", "Separate completeness and validity counts; missing creation dates are not counted as valid dates.",
     [("repositories", "Projects"), ("with_http_url", "HTTP URLs"), ("valid_creation_date", "Valid dates"), ("missing_creation_date", "Missing dates"), ("future_creation_date", "Future dates")]),
]


def cell(value):
    if value is None:
        return '<span class="muted">Unavailable</span>'
    if isinstance(value, (int, float)):
        return escape(f"{value:,.2f}".rstrip("0").rstrip(".") if isinstance(value, float) else f"{value:,}")
    return escape(str(value), quote=True)


def history_chart(records):
    """Small multiples share a scale; a missing calendar day breaks the line."""
    if not records:
        return ""
    dates = sorted({r["day"] for r in records})
    first, last = date.fromisoformat(dates[0]), date.fromisoformat(dates[-1])
    span = max((last - first).days, 1)
    low = min(0, min(r["stars_gained"] for r in records))
    high = max(1, max(r["stars_gained"] for r in records))
    y = lambda value: 100 - (value - low) / (high - low) * 80
    plots = []
    for language in sorted({r["language"] for r in records}):
        points, previous = [], None
        for row in sorted((r for r in records if r["language"] == language), key=lambda r: r["day"]):
            day = date.fromisoformat(row["day"])
            x = 40 + (day - first).days / span * 520
            command = "L" if previous and (day - previous).days == 1 else "M"
            points.append(f'{command}{x:.1f},{y(row["stars_gained"]):.1f}')
            previous = day
        label = escape(language, quote=True)
        plots.append(f'<figure><figcaption>{label}</figcaption><svg viewBox="0 0 600 130" role="img" aria-label="{label}: daily star gains; values in the table below"><path d="M40,{y(0):.1f}H560" stroke="#65718c"/><path d="{" ".join(points)}" fill="none" stroke="#b2a2ff" stroke-width="2" stroke-linecap="round"/><text x="40" y="125" fill="#b4bfd4" font-size="11">{dates[0]}</text><text x="560" y="125" text-anchor="end" fill="#b4bfd4" font-size="11">{dates[-1]}</text><text x="4" y="20" fill="#b4bfd4" font-size="10">{high:,.0f}</text><text x="4" y="100" fill="#b4bfd4" font-size="10">{low:,.0f}</text></svg></figure>')
    return '<div class="charts">' + ''.join(plots) + '</div>'


def render_html(data, generated):
    sections = []
    details = data.get("dashboard", {})
    script = Path(__file__).with_name("dashboard_assets").joinpath("dashboard.js").read_text(encoding="utf-8")
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    payload = json.dumps({"generated_at": generated.isoformat(), "sections": details,
                          "panels": PANELS}, allow_nan=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    for key, title, note, columns in PANELS:
        records = details.get(key, [])
        heads = "".join(f'<th scope="col">{escape(label)}</th>' for _, label in columns)
        body = "".join('<tr>' + ''.join(f'<td>{cell(row.get(field))}</td>' for field, _ in columns) + '</tr>' for row in records)
        content = f'<div class="scroll" tabindex="0" role="region" aria-label="{escape(title)}"><table><thead><tr>{heads}</tr></thead><tbody>{body}</tbody></table></div>' if records else '<p class="empty">No observations available for this section.</p>'
        if key == "history":
            content = history_chart(records) + content
        sections.append(f'<section id="{key}"><h2>{escape(title)}</h2><p class="muted">{escape(note)}</p>{content}</section>')
    kpis = ''.join(f'<div class="kpi"><strong>{cell(data[key])}</strong><span>{label}</span></div>' for key, label in (
        ("repositories", "Projects tracked"), ("mentions", "Public mentions"),
        ("snapshot_days", "Distinct snapshot dates"), ("stars_gained_7d", "Stars gained over 7 days"),
        ("stars_gained_30d", "Stars gained over 30 days")))
    nav = ''.join(f'<a href="#{key}">{escape(title)}</a>' for key, title, _, _ in PANELS)
    # Static tables remain usable without JavaScript. The script is hash-pinned
    # and works entirely on embedded public data, including when opened offline.
    chart = []
    for key, label, value_key in (("sources", "Projects by source", "repository_count"), ("languages", "Projects by language", "repositories")):
        records = details.get(key, [])
        maximum = max((r[value_key] for r in records), default=1) or 1
        bars = ''.join(f'<div class="barrow"><span>{cell(r.get("source", r.get("language")))}</span><meter min="0" max="{maximum}" value="{r[value_key]}">{r[value_key]}</meter><b>{cell(r[value_key])}</b></div>' for r in records)
        chart.append(f'<section><h2>{label}</h2>{bars or "<p>No observations available.</p>"}</section>')
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'sha256-{digest}'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>Hecate | Repository intelligence</title><style>
:root{{color-scheme:dark;--bg:#10121a;--panel:#191d2a;--line:#343b50;--muted:#b4bfd4;--ink:#f1f4ff;--accent:#b2a2ff}}
*{{box-sizing:border-box}}html{{scroll-behavior:smooth}}body{{margin:0;background:var(--bg);color:var(--ink);font:16px/1.6 system-ui,sans-serif}}main{{max-width:1400px;margin:auto;padding:40px 24px}}h1{{font-size:clamp(2rem,5vw,3.5rem);line-height:1.1;letter-spacing:-.04em;margin:16px 0}}h2{{font-size:1.2rem;margin:0 0 8px}}a{{color:var(--accent)}}.eyebrow{{color:var(--accent);letter-spacing:.12em;text-transform:uppercase;font-size:.8rem}}.muted,small,.kpi span{{color:var(--muted)}}.notice{{border-left:3px solid var(--accent);padding:12px 18px;background:var(--panel)}}.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px;margin:26px 0}}.kpi,section{{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:22px}}.kpi strong{{display:block;font-size:1.8rem}}.kpi span{{font-size:.85rem}}nav{{display:flex;flex-wrap:wrap;gap:10px 20px;margin:24px 0}}nav a{{font-size:.85rem}}section{{margin:20px 0;scroll-margin-top:20px}}section p{{font-size:.9rem;margin:0 0 16px}}.charts{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,380px),1fr));gap:20px}}.charts section{{min-width:0}}.barrow{{display:grid;grid-template-columns:minmax(80px,1fr) 2fr auto;align-items:center;gap:12px;margin:10px 0;font-size:.85rem}}meter{{width:100%;accent-color:var(--accent)}}.scroll{{overflow:auto;max-height:520px}}table{{width:100%;border-collapse:collapse;font-size:.85rem;text-align:left}}th,td{{padding:10px 12px;border-bottom:1px solid var(--line);vertical-align:top;overflow-wrap:anywhere;min-width:100px}}th{{position:sticky;top:0;background:var(--panel);color:var(--muted);white-space:nowrap}}td:first-child{{min-width:180px}}.empty{{padding:16px 0;color:var(--muted)}}footer{{margin-top:40px;color:var(--muted);font-size:.85rem}}:focus-visible{{outline:2px solid var(--accent);outline-offset:4px}}@media(max-width:600px){{main{{padding:24px 12px}}section{{padding:16px}}.kpis{{grid-template-columns:1fr 1fr}}.kpi{{padding:14px}}.kpi strong{{font-size:1.4rem}}}}
.controls{{display:flex;flex-wrap:wrap;gap:12px;align-items:end;background:var(--panel);padding:20px;border:1px solid var(--line);border-radius:12px}}label{{display:grid;gap:6px;font-size:.85rem;color:var(--muted)}}input,select,button{{font:inherit;color:var(--ink);background:#242a3d;border:1px solid var(--line);border-radius:6px;padding:10px;max-width:100%}}input[type=search]{{min-width:220px}}button{{cursor:pointer}}button:disabled{{cursor:not-allowed;opacity:.55}}.project-link{{border:0;padding:0;background:none;color:var(--accent);text-align:left;text-decoration:underline}}.warning{{color:#ffd48c;border-left:3px solid #ffd48c;padding:10px}}figure{{margin:12px 0;min-width:0}}figure svg{{width:100%;height:auto}}figure circle{{cursor:help}}h3{{font-size:1rem;margin:22px 0 12px}}#project-detail>select{{width:100%}}.brief-grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:18px}}.brief-item{{border-left:3px solid var(--accent);padding:0 0 0 14px}}.brief-item h3{{margin:0 0 6px}}.brief-item strong{{display:block;font-size:1.05rem;overflow-wrap:anywhere}}.brief-item p{{margin:4px 0 10px}}.brief-item button{{font-size:.85rem;padding:7px 10px}}.pins{{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 14px}}.pins button{{font-size:.85rem;padding:7px 10px}}details{{border-left:3px solid var(--accent);padding:10px 14px;background:#151927}}summary{{cursor:pointer;font-weight:600}}details ul{{margin:12px 0 0;padding-left:22px}}details li{{margin:8px 0}}[hidden]{{display:none!important}}
</style></head><body><main><header><span class="eyebrow">Hecate / public warehouse snapshot</span>
<h1>Repository intelligence</h1><p>Popularity, growth, attention and coverage across the projects Hecate tracks.</p>
<p class="notice">Generated <strong>{escape(generated.isoformat())}</strong> (UTC). Latest growth observation: <strong>{cell(data.get("as_of"))}</strong>.<br>
Daily batch export, not a live feed. Each source and forecast run has its own timestamp. An older generation time can indicate a delayed or failed export.</p>
<p><a href="dashboard.json">Download dashboard data (JSON)</a> · <a href="weekly-growth.svg">Compact growth chart</a> · <a href="summary.json">Summary JSON</a></p></header>
<div class="kpis">{kpis}</div><div id="dashboard-controls" class="controls" role="group" aria-label="Project filters"></div><p id="dashboard-noscript" class="notice">Static tables are shown below. Enable JavaScript for filters, project drilldowns, freshness indicators and forecast performance.</p><nav aria-label="Dashboard sections"><a href="#changes">What changed?</a><a href="#freshness">Freshness</a><a href="#project-detail">Project details</a><a href="#forecast-performance">Forecast performance</a>{nav}</nav><div class="charts">{''.join(chart)}</div>
{''.join(sections)}<footer>Public repository/package statistics only. Rankings show up to 20 rows; daily history covers up to 90 days and eight languages. Empty sections and unavailable fields are explicit.<br>
Operational health, pod metrics, spend, tokens, private questions and answer evaluations are not included in this public export. These require a separate authenticated operations view.</footer>
</main><script id="dashboard-payload" type="application/json">{payload}</script><script>{script}</script></body></html>'''


def dashboard_json(data, generated):
    return json.dumps({"schema_version": 1, "generated_at": generated.isoformat(),
                       "as_of": data.get("as_of"), "sections": data.get("dashboard", {})},
                      indent=2, allow_nan=False) + "\n"
