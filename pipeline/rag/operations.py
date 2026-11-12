"""Authenticated aggregate operations data. No questions, answers or raw logs."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import sys

import psycopg2
import redis

from pipeline import metrics
from pipeline.rag.cache import ContextCache

RUN_KEY = "hecate:operations:runs:v1"
USAGE_PREFIX = "hecate:operations:usage:v1:"
RETENTION = 32 * 86400


def _counter(counter, labels=None):
    return sum(sample.value for family in counter.collect() for sample in family.samples
               if sample.name.endswith("_total") and (labels is None or sample.labels == labels))


def usage_snapshot():
    return {"input_tokens": _counter(metrics.rag_tokens, {"kind": "input"}),
            "output_tokens": _counter(metrics.rag_tokens, {"kind": "output"}),
            "estimated_cost_microusd": _counter(metrics.rag_cost) * 1_000_000,
            "cache_hits": _counter(metrics.rag_context_cache, {"result": "hit"})}


def record_usage(client, before, status, started):
    """Persist deltas, not process totals, so Lambda cold starts don't reset usage."""
    if client is None:
        return False
    after = usage_snapshot()
    values = {key: max(0, round(after[key] - before[key])) for key in after}
    values.update(questions=1, failed_requests=int(status is None or status >= 400))
    key = USAGE_PREFIX + started.date().isoformat()
    try:
        script = """
            for i = 3, #ARGV, 2 do
                redis.call('HINCRBY', KEYS[1], ARGV[i], ARGV[i + 1])
            end
            redis.call('HSET', KEYS[1], 'last_recorded_at', ARGV[1])
            redis.call('EXPIRE', KEYS[1], ARGV[2])
            return 1
        """
        fields = [part for field, value in values.items() for part in (field, value)]
        client.eval(script, 1, key, datetime.now(timezone.utc).isoformat(), RETENTION, *fields)
        return True
    except redis.RedisError:
        return False


def record_batch(client, report):
    """Store only allowlisted status/timing fields; never exception messages."""
    clean = {key: report.get(key) for key in ("started_at", "finished_at", "status", "mode")}
    clean["phases"] = [{key: phase.get(key) for key in ("name", "status", "seconds", "error_type")}
                       for phase in report.get("phases", [])[:10]]
    # One-key Lua works with clustered Valkey too and keeps retention atomic.
    client.eval("redis.call('LPUSH',KEYS[1],ARGV[1]); redis.call('LTRIM',KEYS[1],0,59); redis.call('EXPIRE',KEYS[1],ARGV[2]); return 1",
                1, RUN_KEY, json.dumps(clean), RETENTION)


def _plain(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    return value


def read_operations(config):
    now = datetime.now(timezone.utc)
    result = {"collected_at": now.isoformat(), "usage": {"status": "unavailable", "days": []},
              "batches": {"status": "unavailable", "runs": []},
              "evaluations": {"status": "not recorded", "days": []},
              "notes": ["Usage covers instrumented /ask requests only, not embedding, forecast or judge workloads.",
                        "Estimated model spend uses the application's configured token pricing; it is not the AWS or provider invoice.",
                        "History begins after instrumentation is deployed. Missing days are unobserved, not zero.",
                        "Pods are not applicable to the AWS batch runtime. Batch phases report outcomes, not raw logs."]}
    connection = psycopg2.connect(host=config.db_host, port=config.db_port, user=config.db_user,
                                  password=config.db_password, dbname=config.db_name, connect_timeout=5)
    try:
        connection.set_session(readonly=True)
        with connection.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout = '5s'")
            cur.execute("SELECT max(extracted_at), count(*) FROM raw_repositories")
            extracted, count = cur.fetchone()
            result["warehouse"] = {"status": "connected", "repositories": count, "last_extraction": _plain(extracted)}
            cur.execute("SELECT to_regclass('public.rag_evaluations')")
            if cur.fetchone()[0]:
                cur.execute("""SELECT (evaluated_at AT TIME ZONE 'UTC')::date AS day,
                    count(*) AS evaluations, count(faithfulness) AS faithfulness_scored,
                    avg(faithfulness) AS faithfulness, count(relevance) AS relevance_scored,
                    avg(relevance) AS relevance, count(hallucination) AS hallucination_scored,
                    count(*) FILTER (WHERE hallucination) AS hallucinations,
                    avg(latency_ms) AS mean_latency_ms
                    FROM rag_evaluations WHERE evaluated_at >= now() - interval '30 days'
                    GROUP BY 1 ORDER BY 1 DESC LIMIT 31""")
                columns = [column[0] for column in cur.description]
                result["evaluations"] = {"status": "available", "days": [dict(zip(columns, map(_plain, row))) for row in cur.fetchall()]}
    finally:
        connection.close()
    cache = ContextCache(config.redis_url)
    try:
        if cache.client is not None:
            days = [(now - timedelta(days=i)).date().isoformat() for i in range(30)]
            pipe = cache.client.pipeline(transaction=False)
            for day in days:
                pipe.hgetall(USAGE_PREFIX + day)
            pipe.lrange(RUN_KEY, 0, 59)
            rows = pipe.execute()
            result["usage"] = {"status": "available", "days": [{"day": day, **row} for day, row in zip(days, rows[:-1]) if row]}
            cutoff = (now - timedelta(seconds=RETENTION)).isoformat()
            runs = [json.loads(row) for row in rows[-1]]
            result["batches"] = {"status": "available", "runs": [run for run in runs if run["finished_at"] >= cutoff]}
    except (redis.RedisError, ValueError):
        result["notes"].append("Operational history store is unreachable; current warehouse and evaluation reads are independent.")
    finally:
        if cache.client is not None:
            cache.client.close()
    return result


def main():
    import os
    cache = ContextCache(os.environ.get("REDIS_URL", ""))
    try:
        if cache.client is None:
            raise RuntimeError("Operations store is not configured")
        record_batch(cache.client, json.load(sys.stdin))
    finally:
        if cache.client is not None:
            cache.client.close()


if __name__ == "__main__":
    main()
