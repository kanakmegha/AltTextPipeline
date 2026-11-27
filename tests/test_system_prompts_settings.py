import io
import uuid

from PIL import Image
from starlette.testclient import TestClient

from src.ai.models import GenerationRequest, GenerationResult, TokenUsage
from src.ai.prompts import SYSTEM_INSTRUCTION
from src.web.app import create_app


def _setup_app(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.setenv("SESSION_SECRET_KEY", "test-secret-key-at-least-32-bytes-long")
    app = create_app(
        db_path=str(tmp_path / "sys_prompts.db"),
        storage_dir=str(tmp_path / "storage"),
    )
    return app, TestClient(app), app.state.repo, app.state.filestore


def test_settings_system_prompts_crud_activation_and_default_reset(tmp_path, monkeypatch):
    app, client, repo, _ = _setup_app(tmp_path, monkeypatch)

    # 1. Initially returns built-in default and empty custom list
    res0 = client.get("/api/settings/system-prompts")
    assert res0.status_code == 200
    d0 = res0.json()
    assert d0["default_prompt"] == SYSTEM_INSTRUCTION
    assert d0["prompts"] == []
    assert d0["active_prompt_id"] is None

    # 2. Validation rejects empty name or prompt_text
    assert client.post("/api/settings/system-prompts", json={"name": "", "prompt_text": "abc"}).status_code == 400
    assert client.post("/api/settings/system-prompts", json={"name": "Valid", "prompt_text": "  "}).status_code == 400

    # 3. Create first custom prompt and activate it
    res1 = client.post(
        "/api/settings/system-prompts",
        json={"name": "Concise STEM", "prompt_text": "Describe charts concisely with exact axis labels.", "activate": True},
    )
    assert res1.status_code == 200
    p1 = res1.json()["prompt"]
    assert p1["name"] == "Concise STEM"
    assert p1["is_active"] is True

    # 4. Create second custom prompt (inactive), then switch active to it
    res2 = client.post(
        "/api/settings/system-prompts",
        json={"name": "Narrative Humanities", "prompt_text": "Describe historical artwork in formal prose.", "activate": False},
    )
    assert res2.status_code == 200
    p2 = res2.json()["prompt"]
    assert p2["is_active"] is False

    act2 = client.post(f"/api/settings/system-prompts/{p2['id']}/activate")
    assert act2.status_code == 200
    assert act2.json()["active_prompt_id"] == p2["id"]

    listed = client.get("/api/settings/system-prompts").json()
    assert listed["active_prompt_id"] == p2["id"]
    by_id = {p["id"]: p for p in listed["prompts"]}
    assert by_id[p1["id"]]["is_active"] is False
    assert by_id[p2["id"]]["is_active"] is True

    # 5. Update prompt text
    upd = client.put(
        f"/api/settings/system-prompts/{p2['id']}",
        json={"name": "Narrative Humanities v2", "prompt_text": "Describe artwork with period context."},
    )
    assert upd.status_code == 200
    assert upd.json()["prompt"]["name"] == "Narrative Humanities v2"

    # 6. Revert active to built-in default
    act_def = client.post("/api/settings/system-prompts/default/activate")
    assert act_def.status_code == 200
    assert act_def.json()["active_prompt_id"] is None
    assert client.get("/api/settings/system-prompts").json()["active_prompt_id"] is None

    # 7. Delete custom prompt
    del_res = client.delete(f"/api/settings/system-prompts/{p1['id']}")
    assert del_res.status_code == 200
    remaining = client.get("/api/settings/system-prompts").json()["prompts"]
    assert [p["id"] for p in remaining] == [p2["id"]]


def test_active_custom_system_prompt_is_used_during_generation(tmp_path, monkeypatch):
    app, client, repo, filestore = _setup_app(tmp_path, monkeypatch)

    pid = str(uuid.uuid4())
    img_id = str(uuid.uuid4())
    buf = io.BytesIO()
    Image.new("RGB", (80, 80), color=(30, 120, 210)).save(buf, format="PNG")
    img_key, chk, _ = filestore.save_image(pid, img_id, buf.getvalue(), "png")
    repo.create_project(pid, "Custom Sys Prompt Proj", "doc.pdf", f"{pid}/source/doc.pdf", "chk")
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

    custom_sys = "CUSTOM SYSTEM PROMPT: Always describe data trends objectively."
    created = client.post(
        "/api/settings/system-prompts",
        json={"name": "Custom Trend Prompt", "prompt_text": custom_sys, "activate": True},
    ).json()["prompt"]

    captured_system_prompts = []

    def spy_generate(req: GenerationRequest):
        from src.ai.providers import PromptAssembler
        sys_msg, _, _ = PromptAssembler().assemble(
            user_prompt=req.user_prompt,
            language=req.language,
            caption=req.caption,
            system_prompt_override=req.system_prompt_override,
        )
        captured_system_prompts.append(sys_msg)
        return GenerationResult(
            draft_text="An objective chart showing upward trend.",
            provider="novita",
            model="test/model",
            language=req.language,
            status="success",
            token_usage=TokenUsage(input_tokens=10, output_tokens=8, total_tokens=18),
        )

    monkeypatch.setattr(app.state.generator.provider, "generate", spy_generate)

    gen_res = client.post(f"/api/projects/{pid}/images/{img_id}/generate", json={"language": "en-GB"})
    assert gen_res.status_code == 200
    body = gen_res.json()
    assert body["status"] == "success"
    assert body["version"]["prompt_version_id"] == created["id"]
    assert len(captured_system_prompts) == 1
    assert captured_system_prompts[0].startswith(custom_sys)
    assert "LANGUAGE SPECIFICATION:" in captured_system_prompts[0]


def test_settings_html_includes_system_prompts_section(tmp_path, monkeypatch):
    _, client, _, _ = _setup_app(tmp_path, monkeypatch)
    res = client.get("/settings")
    assert res.status_code == 200
    assert "AI System Prompts" in res.text
    assert "systemPromptsRoot" in res.text
