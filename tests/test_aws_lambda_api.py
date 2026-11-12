"""Ensure anonymous requests cannot initialize paid cloud dependencies."""

import importlib.util
from pathlib import Path
import sys
from unittest.mock import patch

from infra.aws import runtime

sys.modules.setdefault("aws_runtime", runtime)
spec = importlib.util.spec_from_file_location("hecate_lambda_api", Path(__file__).parents[1] / "infra/aws/lambda_api.py")
api = importlib.util.module_from_spec(spec)
spec.loader.exec_module(api)


def test_anonymous_ask_rejected_before_secret_lookup():
    with patch.object(api, "configure_environment") as configure:
        result = api.handler({"rawPath": "/ask"}, None)
    assert result["statusCode"] == 401
    configure.assert_not_called()


def test_id_token_not_accepted_as_access_token():
    event = {"rawPath": "/ask", "requestContext": {"authorizer": {"jwt": {"claims": {"sub": "owner", "token_use": "id"}}}}}
    with patch.object(api, "configure_environment") as configure:
        result = api.handler(event, None)
    assert result["statusCode"] == 401
    configure.assert_not_called()


def test_health_does_not_keep_database_awake():
    with patch.object(api, "configure_environment") as configure:
        result = api.handler({"rawPath": "/health"}, None)
    assert result["statusCode"] == 200
    configure.assert_not_called()


def test_operations_data_rejects_anonymous_and_id_tokens_before_configuration():
    for claims in ({}, {"sub": "owner", "token_use": "id"}):
        event = {"rawPath": "/operations/data", "requestContext": {"authorizer": {"jwt": {"claims": claims}}}}
        with patch.object(api, "configure_environment") as configure:
            result = api.handler(event, None)
        assert result["statusCode"] == 401
        configure.assert_not_called()


def test_operations_access_token_reads_aggregates_without_model_credentials(monkeypatch):
    monkeypatch.setenv("DB_PASSWORD", "fixture-db-password")
    event = {"rawPath": "/operations/data", "requestContext": {"authorizer": {"jwt": {"claims": {"sub": "owner", "token_use": "access"}}}}}
    with patch.object(api, "configure_environment") as configure, patch("pipeline.rag.operations.read_operations", return_value={"batches": {"runs": []}}) as read:
        result = api.handler(event, None)
    assert result["statusCode"] == 200
    assert result["headers"]["cache-control"] == "no-store"
    configure.assert_called_once_with(include_api_secrets=False)
    read.assert_called_once()
