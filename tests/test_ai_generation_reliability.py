import io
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


def _make_req() -> GenerationRequest:
    buf = io.BytesIO()
    Image.new("RGB", (60, 60), color=(20, 100, 180)).save(buf, format="PNG")
    return GenerationRequest(
        project_id="proj-1",
        image_id="img-1",
        image_bytes=buf.getvalue(),
        image_format="png",
        caption="Figure 1: Quarterly trend.",
    )


def _make_provider(max_retries: int = 2, token: str = "hf_test_secret_12345"):
    cfg = AIConfig(
        hf_token=token,
        hf_model="zai-org/GLM-5.3-Flash",
        hf_provider="novita",
        max_retries=max_retries,
        request_timeout_seconds=5.0,
    )
    return HuggingFaceInferenceProvider(cfg)


def test_first_attempt_success(monkeypatch):
    provider = _make_provider(max_retries=2)
    ok_resp = MagicMock(status_code=200, headers={"x-request-id": "req-1"})
    ok_resp.json.return_value = {
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"content": "A line graph showing upward revenue."}}],
        "usage": {"prompt_tokens": 50, "completion_tokens": 12, "total_tokens": 62},
    }
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.return_value = ok_resp
    monkeypatch.setattr(httpx, "Client", lambda **kw: mock_client)

    res = provider.generate(_make_req())
    assert res.status == "success"
    assert res.draft_text == "A line graph showing upward revenue."
    assert mock_client.__enter__.return_value.post.call_count == 1


def test_transient_empty_http_200_retries_and_succeeds(monkeypatch):
    provider = _make_provider(max_retries=2)
    monkeypatch.setattr("src.ai.providers.time.sleep", lambda _s: None)

    empty_resp = MagicMock(status_code=200, headers={})
    empty_resp.json.return_value = {
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"content": "   "}}],
        "usage": {},
    }
    ok_resp = MagicMock(status_code=200, headers={})
    ok_resp.json.return_value = {
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"content": "A bar chart comparing regional sales."}}],
        "usage": {"prompt_tokens": 30, "completion_tokens": 10, "total_tokens": 40},
    }

    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.side_effect = [empty_resp, ok_resp]
    monkeypatch.setattr(httpx, "Client", lambda **kw: mock_client)

    res = provider.generate(_make_req())
    assert res.status == "success"
    assert res.draft_text == "A bar chart comparing regional sales."
    assert mock_client.__enter__.return_value.post.call_count == 2


def test_http_429_respects_retry_after_and_recovers(monkeypatch):
    provider = _make_provider(max_retries=2)
    sleeps = []
    monkeypatch.setattr("src.ai.providers.time.sleep", lambda s: sleeps.append(s))

    rate_resp = MagicMock(status_code=429, headers={"Retry-After": "3"}, text="rate limited")
    ok_resp = MagicMock(status_code=200, headers={})
    ok_resp.json.return_value = {
        "choices": [{"index": 0, "finish_reason": "stop", "message": {"content": "Recovered after rate limit."}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 6, "total_tokens": 16},
    }

    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.side_effect = [rate_resp, ok_resp]
    monkeypatch.setattr(httpx, "Client", lambda **kw: mock_client)

    res = provider.generate(_make_req())
    assert res.status == "success"
    assert sleeps and sleeps[0] >= 3.0


@pytest.mark.parametrize("status_code", [500, 503])
def test_http_5xx_retries_and_exhausts_cleanly(monkeypatch, status_code):
    provider = _make_provider(max_retries=2)
    monkeypatch.setattr("src.ai.providers.time.sleep", lambda _s: None)

    err_resp = MagicMock(status_code=status_code, headers={}, text="server error")
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.return_value = err_resp
    monkeypatch.setattr(httpx, "Client", lambda **kw: mock_client)

    res = provider.generate(_make_req())
    assert res.status == "failed"
    assert res.error_category == "provider_server_error"
    assert mock_client.__enter__.return_value.post.call_count == 3


def test_network_timeout_exhausts_retries_with_timeout_category(monkeypatch):
    provider = _make_provider(max_retries=1)
    monkeypatch.setattr("src.ai.providers.time.sleep", lambda _s: None)

    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.side_effect = httpx.ReadTimeout("timeout")
    monkeypatch.setattr(httpx, "Client", lambda **kw: mock_client)

    res = provider.generate(_make_req())
    assert res.status == "failed"
    assert res.error_category == "timeout"
    assert mock_client.__enter__.return_value.post.call_count == 2


def test_invalid_credentials_does_not_retry(monkeypatch):
    provider = _make_provider(max_retries=2)
    unauth_resp = MagicMock(status_code=401, headers={}, text="Unauthorized")
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.return_value = unauth_resp
    monkeypatch.setattr(httpx, "Client", lambda **kw: mock_client)

    res = provider.generate(_make_req())
    assert res.status == "failed"
    assert res.error_category == "invalid_credentials"
    assert mock_client.__enter__.return_value.post.call_count == 1


def test_malformed_response_does_not_retry(monkeypatch):
    provider = _make_provider(max_retries=2)
    bad_resp = MagicMock(status_code=200, headers={})
    bad_resp.json.return_value = ["unexpected-list"]
    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.return_value = bad_resp
    monkeypatch.setattr(httpx, "Client", lambda **kw: mock_client)

    res = provider.generate(_make_req())
    assert res.status == "failed"
    assert res.error_category == "malformed_response"
    assert mock_client.__enter__.return_value.post.call_count == 1


def test_regenerate_failure_preserves_existing_successful_draft(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setenv("SESSION_SECRET_KEY", "test-secret-key-at-least-32-bytes-long")
    app = create_app(db_path=str(tmp_path / "gen_rel.db"), storage_dir=str(tmp_path / "storage"))
    client = TestClient(app)
    repo = app.state.repo
    filestore = app.state.filestore

    pid = str(uuid.uuid4())
    img_id = str(uuid.uuid4())
    buf = io.BytesIO()
    Image.new("RGB", (80, 80), color=(40, 120, 200)).save(buf, format="PNG")
    img_key, chk, _ = filestore.save_image(pid, img_id, buf.getvalue(), "png")
    repo.create_project(pid, "Gen Rel", "doc.pdf", f"{pid}/source/doc.pdf", "chk")
    repo.create_image_asset(
        image_id=img_id,
        project_id=pid,
        page_number=1,
        xref=1,
        placement_index=1,
        bbox={"x0": 0, "y0": 0, "x1": 100, "y1": 100},
        original_caption="Figure 1",
        caption_position="below",
        needs_caption_review=False,
        review_reasons=[],
        suggested_filename="fig1.png",
        file_storage_key=img_key,
        file_checksum=chk,
        image_format="png",
        processing_status="ready_for_review",
    )
    repo.create_alt_text_version(
        version_id="v1_good",
        image_id=img_id,
        version_number=1,
        text="A valid existing alt-text draft.",
        provider="novita",
        model="zai-org/GLM-5.3-Flash",
        language="en-GB",
        status="success",
    )
    repo.update_image_status(img_id, "drafted")

    from src.ai.models import GenerationResult
    monkeypatch.setattr(
        app.state.generator.provider,
        "generate",
        lambda _req: GenerationResult(
            draft_text="",
            provider="novita",
            model="zai-org/GLM-5.3-Flash",
            language="en-GB",
            status="failed",
            error_message="Alt-text response validation failed: Empty or blank response from AI provider.",
            error_category="empty_response",
        ),
    )

    res = client.post(f"/api/projects/{pid}/images/{img_id}/generate", json={"language": "en-GB"})
    assert res.status_code == 200
    assert res.json()["status"] == "failed"
    assert res.json()["result"]["error_category"] == "empty_response"

    vers = client.get(f"/api/projects/{pid}/images/{img_id}/versions").json()
    assert vers["latest_version"]["id"] == "v1_good"
    assert vers["latest_version"]["text"] == "A valid existing alt-text draft."
