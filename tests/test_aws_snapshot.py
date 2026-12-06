"""Verify the public snapshot's SVG and JSON, and that a snapshot failure never fails the batch."""

import json
import unittest
from datetime import date, datetime, timezone
from unittest.mock import MagicMock, patch

from xml.etree import ElementTree

from infra.aws import snapshot

GENERATED = datetime(2026, 10, 20, 8, tzinfo=timezone.utc)
DATA = {
    "repositories": 2358, "snapshot_days": 60, "mentions": 5625, "as_of": "2026-10-20",
    "stars_gained_7d": 1234, "stars_gained_30d": 5678,
    "gainers": [("a<b>&c", 900), ("vite", 300)], "momentum": [("vite", 61.5)],
}


class SnapshotTests(unittest.TestCase):
    def test_svg_is_valid_xml_and_escapes_names(self):
        svg = snapshot.render_svg(DATA, GENERATED)
        ElementTree.fromstring(svg)
        self.assertIn("a&lt;b&gt;&amp;c", svg)
        self.assertIn("+1,234", svg)

    def test_svg_renders_with_no_history(self):
        ElementTree.fromstring(snapshot.render_svg({**DATA, "gainers": [], "momentum": [], "as_of": None}, GENERATED))

    def test_summary_has_counts_and_date_only(self):
        self.assertEqual(snapshot.summary(DATA, GENERATED), {
            "repositories": 2358, "snapshot_days": 60, "mentions": 5625, "stars_gained_7d": 1234,
            "stars_gained_30d": 5678, "as_of": "2026-10-20", "generated": "2026-10-20",
        })

    def test_publish_writes_both_files_with_content_types(self):
        s3 = MagicMock()
        snapshot.publish(s3, "bucket", "snapshot", DATA, GENERATED)
        puts = {call.kwargs["Key"]: call.kwargs for call in s3.put_object.call_args_list}
        self.assertEqual(puts["snapshot/weekly-growth.svg"]["ContentType"], "image/svg+xml")
        self.assertEqual(json.loads(puts["snapshot/summary.json"]["Body"])["repositories"], 2358)

    def test_r2_destination_uses_the_account_endpoint(self):
        env = {"HECATE_R2_BUCKET": "hecate-public", "HECATE_R2_ACCOUNT_ID": "acct",
               "HECATE_R2_ACCESS_KEY_ID": "id", "HECATE_R2_SECRET_ACCESS_KEY": "secret"}
        with patch.dict("os.environ", env, clear=True), patch.object(snapshot.boto3, "client") as client:
            targets = snapshot.destinations()
        self.assertEqual([(name, bucket) for name, _, bucket in targets], [("r2://hecate-public", "hecate-public")])
        self.assertEqual(client.call_args.kwargs["endpoint_url"], "https://acct.r2.cloudflarestorage.com")
        self.assertEqual(client.call_args.kwargs["region_name"], "auto")

    def test_both_destinations_while_s3_is_kept(self):
        env = {"HECATE_R2_BUCKET": "r2b", "HECATE_R2_ACCOUNT_ID": "a", "HECATE_R2_ACCESS_KEY_ID": "i",
               "HECATE_R2_SECRET_ACCESS_KEY": "s", "HECATE_PUBLIC_BUCKET": "s3b"}
        with patch.dict("os.environ", env, clear=True), patch.object(snapshot.boto3, "client"):
            self.assertEqual([name for name, _, _ in snapshot.destinations()], ["r2://r2b", "s3://s3b"])

    def test_r2_keys_come_from_the_api_secret(self):
        env = {"HECATE_R2_BUCKET": "hecate-public", "HECATE_R2_ACCOUNT_ID": "acct", "API_SECRET_ARN": "arn:secret"}
        secrets = MagicMock()
        secrets.get_secret_value.return_value = {"SecretString": json.dumps({"r2_access_key_id": "kid", "r2_secret_access_key": "ks"})}
        with patch.dict("os.environ", env, clear=True), patch.object(snapshot.boto3, "client", side_effect=lambda name, **kw: secrets if name == "secretsmanager" else MagicMock(kw=kw)):
            [(_, r2, _)] = snapshot.destinations()
        self.assertEqual((r2.kw["aws_access_key_id"], r2.kw["aws_secret_access_key"]), ("kid", "ks"))

    def test_missing_r2_keys_skip_r2_but_keep_s3(self):
        env = {"HECATE_R2_BUCKET": "r2b", "HECATE_R2_ACCOUNT_ID": "a", "API_SECRET_ARN": "arn:secret", "HECATE_PUBLIC_BUCKET": "s3b"}
        secrets = MagicMock()
        secrets.get_secret_value.return_value = {"SecretString": json.dumps({"github_token": "x"})}
        with patch.dict("os.environ", env, clear=True), patch.object(snapshot.boto3, "client", side_effect=lambda name, **kw: secrets if name == "secretsmanager" else MagicMock()):
            self.assertEqual([name for name, _, _ in snapshot.destinations()], ["s3://s3b"])

    def test_one_failed_destination_does_not_stop_the_other(self):
        broken, working = MagicMock(), MagicMock()
        broken.put_object.side_effect = RuntimeError("denied")
        failed = snapshot.publish_all([("r2://a", broken, "a"), ("s3://b", working, "b")], DATA, GENERATED)
        self.assertEqual(failed, ["r2://a"])
        self.assertEqual(working.put_object.call_count, 4)

    def test_all_destinations_failing_raises(self):
        broken = MagicMock()
        broken.put_object.side_effect = RuntimeError("denied")
        with self.assertRaisesRegex(RuntimeError, "everywhere"):
            snapshot.publish_all([("r2://a", broken, "a")], DATA, GENERATED)

    def test_fetch_shapes_query_results(self):
        cursor = MagicMock()
        cursor.fetchone.return_value = (2358, 60, 5625, date(2026, 10, 20), 12, 34)
        cursor.fetchall.side_effect = [[("vite", 9)], [("vite", 61.5)]]
        connection = MagicMock()
        connection.cursor.return_value.__enter__.return_value = cursor
        with patch.object(snapshot, "fetch_dashboard", return_value={"sources": []}):
            data = snapshot.fetch(connection)
        self.assertEqual((data["as_of"], data["gainers"], data["momentum"]), ("2026-10-20", [("vite", 9)], [("vite", 61.5)]))
