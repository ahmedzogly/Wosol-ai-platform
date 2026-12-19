"""HTTP integration checks for fail-closed department-tag validation on sovereign_test."""
from __future__ import annotations

import pytest

from tests.integration.conftest import requires_pg

pytestmark = requires_pg


def test_upload_rejects_empty_or_unknown_department_tags_before_ingestion(dsn):
    from fastapi.testclient import TestClient
    from app import app

    with TestClient(app) as client:
        empty = client.post(
            "/v1/documents", headers={"x-demo-user": "fin-user"},
            files={"file": ("sample.txt", b"content", "text/plain")},
            data={"acl_tags": ""})
        assert empty.status_code == 400
        assert empty.json()["detail"]["code"] == "ACL_REQUIRED"
        assert "اختر قسماً" in empty.json()["detail"]["message"]

        unknown = client.post(
            "/v1/documents", headers={"x-demo-user": "fin-user"},
            files={"file": ("sample.txt", b"content", "text/plain")},
            data={"tags": "finance,finanace"})
        assert unknown.status_code == 422
        assert unknown.json()["detail"]["code"] == "ACL_TAG_INVALID"
        assert "finance أو hr أو legal" in unknown.json()["detail"]["message"]
