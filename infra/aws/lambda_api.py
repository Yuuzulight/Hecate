"""HTTP API adapter. Paid requests require an API Gateway-verified JWT."""

import json
import os
from pathlib import Path
from datetime import datetime, timezone

from aws_runtime import configure_environment


def response(status, value, content_type="application/json"):
    return {
        "statusCode": status,
        "headers": {"content-type": content_type, "cache-control": "no-store", "x-content-type-options": "nosniff", "x-frame-options": "DENY"},
        "body": value if isinstance(value, str) else json.dumps(value),
    }


def handler(event, context):
    path = event.get("rawPath", "/")
    if path == "/":
        return response(200, Path("/app/pipeline/rag/static/index.html").read_text(encoding="utf-8"), "text/html; charset=utf-8")
    if path == "/dashboard":
        result = response(302, "Opening the repository dashboard", "text/plain; charset=utf-8")
        result["headers"]["location"] = os.environ["PUBLIC_DASHBOARD_URL"]
        return result
    if path in ("/operations", "/operations.js"):
        # Public shell contains no operational data. Data requires the JWT route.
        name = "operations.html" if path == "/operations" else "operations.js"
        return response(200, Path("/app/pipeline/rag/static", name).read_text(encoding="utf-8"),
                        "text/html; charset=utf-8" if path == "/operations" else "text/javascript; charset=utf-8")
    if path == "/auth-config":
        return response(200, {"domain": os.environ["COGNITO_DOMAIN"], "clientId": os.environ["COGNITO_CLIENT_ID"]})
    if path == "/health":
        return response(200, {"status": "ok", "rag_enabled": True})
    claims = event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims", {})
    if not claims.get("sub") or claims.get("token_use") != "access":
        return response(401, {"detail": "Sign in to continue"})
    configure_environment(include_api_secrets=path != "/operations/data")
    from pipeline.config import Config
    if path == "/operations/data":
        from pipeline.rag.operations import read_operations
        import psycopg2
        try:
            return response(200, read_operations(Config()))
        except psycopg2.Error as error:
            detail = str(error).lower()
            reason = next((label for marker, label in (
                ("certificate", "certificate verification"), ("timeout", "connection timeout"),
                ("authentication failed", "authentication"), ("could not translate", "DNS lookup"),
            ) if marker in detail), "database error")
            print(f"Operations warehouse read: {type(error).__name__}, {error.pgcode or reason}", flush=True)
            return response(503, {"detail": "Warehouse is unavailable; try again shortly"})
    from pipeline.rag.retriever import WarehouseRetriever
    from pipeline.rag.chain import AnswerChain
    from pipeline.rag.api import build_app
    from mangum import Mangum

    config = Config()
    retriever = WarehouseRetriever(config)
    usage_before, ask_started, request_status = None, None, None
    try:
        if path == "/ask":
            # Atomic shared quota survives cold starts and concurrent invocations.
            key = "hecate:ask-quota:" + datetime.now(timezone.utc).date().isoformat()
            script = "local n=tonumber(redis.call('GET',KEYS[1]) or '0'); if n>=tonumber(ARGV[1]) then return 0 end; redis.call('INCR',KEYS[1]); redis.call('EXPIRE',KEYS[1],172800); return 1"
            if not retriever.cache.client.eval(script, 1, key, int(os.environ.get("DAILY_ASK_LIMIT", "50"))):
                return response(429, {"detail": "Daily question limit reached"})
            from pipeline.rag.operations import usage_snapshot
            usage_before = usage_snapshot()
            ask_started = datetime.now(timezone.utc)
        retriever.connect()
        app = build_app(config, chain=AnswerChain(retriever, config), retriever=retriever)
        if path == "/forecasts":
            return response(200, retriever.forecasts())
        result = Mangum(app, lifespan="off")(event, context)
        request_status = result["statusCode"]
        return result
    finally:
        if usage_before is not None:
            from pipeline.rag.operations import record_usage
            if not record_usage(retriever.cache.client, usage_before, request_status, ask_started):
                print("Operations usage was not recorded", flush=True)
        retriever.close()
        for client in (retriever.cache.client, retriever.embeddings.client):
            if client is not None:
                client.close()
