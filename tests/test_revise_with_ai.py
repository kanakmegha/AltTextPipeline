import io
import json
import os
import uuid
from unittest.mock import MagicMock

import httpx
import pytest
from PIL import Image
from starlette.testclient import TestClient

from src.ai.config import AIConfig
from src.ai.models import GenerationRequest
from src.ai.providers import HuggingFaceInferenceProvider
from src.web.app import create_app


def _seed_project_and_image(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setenv("SESSION_SECRET_KEY", "test-secret-key-at-least-32-bytes-long")
    app = create_app(
        db_path=str(tmp_path / "revise.db"),
        storage_dir=str(tmp_path / "storage"),
    )
    client = TestClient(app)
    repo = app.state.repo
    filestore = app.state.filestore

    pid = str(uuid.uuid4())
    img_id = str(uuid.uuid4())
    buf = io.BytesIO()
    Image.new("RGB", (120, 90), color=(40, 120, 200)).save(buf, format="PNG")
    img_key, chk, _ = filestore.save_image(pid, img_id, buf.getvalue(), "png")
    repo.create_project(pid, "Revise Test", "doc.pdf", f"{pid}/source/doc.pdf", "chk")
    repo.create_image_asset(
        image_id=img_id,
        project_id=pid,
        page_number=1,
        xref=1,
        placement_index=1,
        bbox={"x0": 0, "y0": 0, "x1": 100, "y1": 100},
        original_caption="Figure 1: Sample chart.",
        caption_position="below",
        needs_caption_review=False,
        review_reasons=[],
        suggested_filename="fig1.png",
        file_storage_key=img_key,
        file_checksum=chk,
        image_format="png",
        processing_status="ready_for_review",
    )
    return app, client, repo, pid, img_id


def _make_hf_provider():
    cfg = AIConfig(
        hf_token="hf_test_secret_token_value",
        hf_model="test/vision-model",
        hf_provider="novita",
        max_retries=0,
        request_timeout_seconds=5.0,
    )
    return HuggingFaceInferenceProvider(cfg)


def test_hf_http_200_empty_output_fails_validation_and_logs_metadata(monkeypatch, caplog):
    provider = _make_hf_provider()
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.headers = {"x-request-id": "req_123"}
    mock_resp.json.return_value = {
        "id": "chatcmpl-1",
        "choices": [{"index": 0, "finish_reason": "length", "message": {"role": "assistant", "content": ""}}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
    }

    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.return_value = mock_resp
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: mock_client)

    buf = io.BytesIO()
    Image.new("RGB", (60, 60), color=(10, 20, 30)).save(buf, format="PNG")
    req = GenerationRequest(
        project_id="p1",
        image_id="i1",
        image_bytes=buf.getvalue(),
        image_format="png",
        caption="Figure 1",
        language="en-GB",
        revision_instruction="Make it more concise",
        prior_draft="A bar chart showing revenue.",
    )
    with caplog.at_level("WARNING"):
        res = provider.generate(req)

    assert res.status == "failed"
    assert "token limit" in res.error_message.lower()
    assert "finish_reason=length" in caplog.text
    assert "hf_test_secret_token_value" not in caplog.text


def test_hf_malformed_json_and_timeout_fail_cleanly(monkeypatch):
    provider = _make_hf_provider()
    buf = io.BytesIO()
    Image.new("RGB", (60, 60), color=(10, 20, 30)).save(buf, format="PNG")
    req = GenerationRequest(
        project_id="p1",
        image_id="i1",
        image_bytes=buf.getvalue(),
        image_format="png",
        caption="Figure 1",
    )

    # Malformed JSON on HTTP 200
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.side_effect = ValueError("Invalid JSON")
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.return_value = mock_resp
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: mock_client)
    res_bad = provider.generate(req)
    assert res_bad.status == "failed"
    assert "malformed json" in res_bad.error_message.lower()

    # Timeout
    mock_client.__enter__.return_value.post.side_effect = httpx.ReadTimeout("timed out")
    res_to = provider.generate(req)
    assert res_to.status == "failed"
    assert "timed out" in res_to.error_message.lower() or "timeout" in res_to.error_message.lower()


def test_hf_list_content_parts_supported(monkeypatch):
    provider = _make_hf_provider()
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.headers = {}
    mock_resp.json.return_value = {
        "choices": [{
            "index": 0,
            "finish_reason": "stop",
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "A line chart showing rising monthly sales."}],
            },
        }],
        "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
    }
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.return_value = mock_resp
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: mock_client)

    buf = io.BytesIO()
    Image.new("RGB", (60, 60), color=(10, 20, 30)).save(buf, format="PNG")
    req = GenerationRequest(
        project_id="p1",
        image_id="i1",
        image_bytes=buf.getvalue(),
        image_format="png",
        caption="Figure 1",
    )
    res = provider.generate(req)
    assert res.status == "success"
    assert res.draft_text == "A line chart showing rising monthly sales."


def test_revise_failure_preserves_prior_draft_and_retry_uses_it(tmp_path, monkeypatch):
    app, client, repo, pid, img_id = _seed_project_and_image(tmp_path, monkeypatch)

    # Seed initial successful v1 draft
    repo.create_alt_text_version(
        version_id="v1_ok",
        image_id=img_id,
        version_number=1,
        text="A bar chart comparing Q1 and Q2 revenue.",
        provider="huggingface",
        model="test/model",
        language="en-GB",
        status="success",
    )
    repo.update_image_status(img_id, "drafted")

    captured_prior_drafts = []
    mode = ["fail_empty"]

    def fake_generate(req: GenerationRequest):
        captured_prior_drafts.append(req.prior_draft)
        from src.ai.models import GenerationResult, TokenUsage
        if mode[0] == "fail_empty":
            return GenerationResult(
                draft_text="",
                provider="huggingface",
                model="test/model",
                language=req.language,
                status="failed",
                error_message="Alt-text response validation failed: Empty or blank response from AI provider.",
            )
        return GenerationResult(
            draft_text="A concise bar chart comparing Q1 and Q2 revenue growth.",
            provider="huggingface",
            model="test/model",
            language=req.language,
            status="success",
            token_usage=TokenUsage(input_tokens=10, output_tokens=12, total_tokens=22),
        )

    monkeypatch.setattr(app.state.generator.provider, "generate", fake_generate)

    # 1. Failed revision (HTTP 200 with status="failed")
    r_fail = client.post(
        f"/api/projects/{pid}/images/{img_id}/generate",
        json={"language": "en-GB", "revision_instruction": "Make it more concise"},
    )
    assert r_fail.status_code == 200
    assert r_fail.json()["status"] == "failed"

    # Provenance failed version v2 is recorded, but /versions latest_version MUST remain v1_ok!
    vers = client.get(f"/api/projects/{pid}/images/{img_id}/versions").json()
    assert len(vers["versions"]) == 2
    assert vers["latest_version"]["id"] == "v1_ok"
    assert vers["latest_version"]["text"] == "A bar chart comparing Q1 and Q2 revenue."

    # 2. Retry after failure: backend MUST still pass v1_ok as prior_draft!
    mode[0] = "succeed"
    r_ok = client.post(
        f"/api/projects/{pid}/images/{img_id}/generate",
        json={"language": "en-GB", "revision_instruction": "Make it more concise"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["status"] == "success"
    assert captured_prior_drafts == [
        "A bar chart comparing Q1 and Q2 revenue.",
        "A bar chart comparing Q1 and Q2 revenue.",
    ]

    vers_after = client.get(f"/api/projects/{pid}/images/{img_id}/versions").json()
    assert len(vers_after["versions"]) == 3
    assert vers_after["latest_version"]["status"] == "success"
    assert vers_after["latest_version"]["text"] == "A concise bar chart comparing Q1 and Q2 revenue growth."
