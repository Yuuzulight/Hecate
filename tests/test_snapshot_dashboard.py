"""Public data boundary, missing observations and dashboard export contract."""

from datetime import date
from decimal import Decimal
import json
from unittest.mock import MagicMock

from infra.aws import snapshot, snapshot_dashboard as dashboard
from test_aws_snapshot import DATA, GENERATED


def test_all_panels_are_exported_and_empty_sections_are_explicit():
    html = dashboard.render_html(DATA, GENERATED)
    for key, title, _, _ in dashboard.PANELS:
        assert f'id="{key}"' in html
        assert title in html
    assert "No observations available" in html
    assert "not a live feed" in html
    assert "private questions" in html
    assert "Forecast median" in html
    assert "Cumulative mentions" in html
    assert "Today’s brief" in html
    assert "Hecate found this" in html
    assert "Compare projects" in html
    assert "Daily AWS data lineage" in html
    assert "window.history.replaceState" in html


def test_html_escapes_untrusted_values_without_executing_scripts():
    html = dashboard.render_html({**DATA, "dashboard": {
        "popular": [{"name": '<script>alert("x")</script>', "stars": None}]
    }}, GENERATED)
    assert '<script>alert("x")</script>' not in html
    assert html.count("<script>") == 1
    assert "&lt;script&gt;" in html
    assert "Unavailable" in html
    assert "Content-Security-Policy" in html


def test_export_shapes_dates_decimals_and_nonfinite_values():
    cursor = MagicMock()
    cursor.description = [("day",), ("value",), ("missing",)]
    cursor.fetchall.return_value = [(date(2026, 10, 20), Decimal("1.25"), Decimal("NaN"))]
    sections = dashboard.fetch_dashboard(cursor)
    assert len(sections) == len(dashboard.QUERIES)
    assert sections["sources"] == [{"day": "2026-10-20", "value": 1.25, "missing": None}]
    assert cursor.execute.call_count == len(dashboard.QUERIES)


def test_json_contains_only_allowlisted_analytics_not_arbitrary_input():
    result = json.loads(dashboard.dashboard_json({**DATA, "password": "private", "question": "private"}, GENERATED))
    assert set(result) == {"schema_version", "generated_at", "as_of", "sections"}
    assert "private" not in json.dumps(result)


def test_all_four_objects_have_correct_types_and_html_is_published_last():
    s3 = MagicMock()
    snapshot.publish(s3, "test", "snapshot", DATA, GENERATED)
    calls = [c.kwargs for c in s3.put_object.call_args_list]
    assert [c["Key"] for c in calls] == ["snapshot/weekly-growth.svg", "snapshot/summary.json", "snapshot/dashboard.json", "snapshot/index.html"]
    assert calls[-1]["ContentType"] == "text/html; charset=utf-8"
    assert all(c["CacheControl"] == "public, max-age=3600" for c in calls)
    assert json.loads(calls[2]["Body"])["schema_version"] == 1


def test_history_chart_breaks_lines_at_gaps_and_handles_negative_growth():
    rows = [{"day": day, "language": "<Python>", "stars_gained": value} for day, value in
            [("2026-10-01", -3), ("2026-10-02", 0), ("2026-10-04", 8)]]
    svg = dashboard.history_chart(rows)
    assert "&lt;Python&gt;" in svg
    assert "<Python>" not in svg
    assert "M40.0" in svg and "L213.3" in svg and "M560.0" in svg
    assert dashboard.history_chart([]) == ""


def test_main_reads_consistent_readonly_snapshot_before_upload(monkeypatch):
    connection, s3 = MagicMock(), MagicMock()
    for key in ("DB_HOST", "DB_USER", "DB_PASSWORD", "DB_NAME", "HECATE_PUBLIC_BUCKET"):
        monkeypatch.setenv(key, "fixture")
    monkeypatch.setattr(snapshot.psycopg2, "connect", lambda **kwargs: connection)
    monkeypatch.setattr(snapshot.boto3, "client", lambda service: s3)
    monkeypatch.setattr(snapshot, "fetch", lambda conn: DATA)
    snapshot.main()
    connection.set_session.assert_called_once_with(readonly=True, isolation_level="REPEATABLE READ")
    connection.cursor.return_value.__enter__.return_value.execute.assert_called_with("SET LOCAL statement_timeout = '15s'")
    connection.close.assert_called_once()
    assert s3.put_object.call_count == 4


def test_forecast_scores_use_identical_observed_cohort_for_baseline_and_model():
    forecast = {"horizon_days": 7, "model_version": "fixture", "target_date": "2026-10-20",
                "observed_through": "2026-10-20", "actual_stars": 120, "baseline_stars": 100,
                "predicted_stars_p50": 115, "predicted_stars_p10": 110, "predicted_stars_p90": 130}
    rows = [forecast, {**forecast, "actual_stars": None},
            {**forecast, "target_date": "2026-10-21", "actual_stars": None},
            {**forecast, "suppressed_reason": "insufficient_history"}]
    score, = dashboard.score_forecasts(rows)
    assert (score["scored"], score["missing_outcome"], score["pending"], score["suppressed"]) == (1, 1, 1, 1)
    assert (score["mae"], score["baseline_mae"], score["improvement_pct"], score["interval_coverage_pct"]) == (5, 20, 75, 100)


def test_same_day_export_preserves_previous_day_for_momentum_comparison():
    data = {**DATA, "dashboard": {"projects": [{"id": "github_1", "momentum": 30}]}}
    previous = {"2026-10-19": {"github_1": 20}, "2026-10-20": {"github_1": 25}}
    stored = dashboard.prepare_insights(data, GENERATED, previous)
    assert data["dashboard"]["projects"][0]["momentum_change"] == 10
    assert stored == {"2026-10-19": {"github_1": 20}, "2026-10-20": {"github_1": 30}}
