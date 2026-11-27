import io
import os
import uuid
import pytest
from PIL import Image
from starlette.testclient import TestClient

from src.ai.models import GenerationRequest, GenerationResult, TokenUsage
from src.db.postgres_connection import PostgresConnection
from src.db.postgres_migrations import apply_migrations as pg_apply_migrations
from src.db.postgres_repository import PostgresRepository
from src.export.service import check_export_eligibility, export_project_docx
from src.storage.base_storage import DeletionResult, StorageError
from src.web.app import create_app


def _make_png_bytes(color=(200, 100, 50)):
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color=color).save(buf, format="PNG")
    return buf.getvalue()


def _setup_app(tmp_path, monkeypatch, auth_enabled=False):
    monkeypatch.setenv("AUTH_ENABLED", "true" if auth_enabled else "false")
    monkeypatch.setenv("SESSION_SECRET_KEY", "test-secret-key-at-least-32-bytes-long")
    app = create_app(
        db_path=str(tmp_path / "img_del.db"),
        storage_dir=str(tmp_path / "storage"),
    )
    return app, TestClient(app), app.state.repo, app.state.filestore


def _seed_project_with_images(repo, filestore, owner_id=None):
    pid = f"proj_{uuid.uuid4().hex[:8]}"
    src_key, src_chk, _ = filestore.save_source_pdf(pid, b"%PDF-1.4 sample pdf", "sample.pdf")
    repo.create_project(
        project_id=pid,
        name="Image Deletion Test Project",
        source_filename="sample.pdf",
        source_storage_key=src_key,
        source_checksum=src_chk,
        owner_id=owner_id,
    )

    grp_shared = f"grp_{uuid.uuid4().hex[:8]}"
    repo.create_figure_group(
        group_id=grp_shared,
        project_id=pid,
        caption_text="Figure 1. Shared multi-panel caption.",
        caption_page_number=1,
        caption_position="below",
        figure_label="Figure 1",
        is_cross_page=False,
        review_status="confirmed",
    )

    grp_single = f"grp_{uuid.uuid4().hex[:8]}"
    repo.create_figure_group(
        group_id=grp_single,
        project_id=pid,
        caption_text="Figure 2. Single-image group caption.",
        caption_page_number=2,
        caption_position="below",
        figure_label="Figure 2",
        is_cross_page=False,
        review_status="confirmed",
    )

    img_a = f"img_{uuid.uuid4().hex[:8]}"
    key_a, chk_a, _ = filestore.save_image(pid, img_a, _make_png_bytes((220, 40, 40)), "png")
    repo.create_image_asset(
        image_id=img_a,
        project_id=pid,
        page_number=1,
        xref=10,
        placement_index=0,
        bbox={"x0": 0, "y0": 0, "x1": 100, "y1": 100},
        original_caption="Figure 1. Shared multi-panel caption.",
        caption_position="below",
        needs_caption_review=False,
        review_reasons=[],
        suggested_filename="fig1_a.png",
        file_storage_key=key_a,
        file_checksum=chk_a,
        image_format="png",
        processing_status="approved",
        group_id=grp_shared,
        association_type="group_matched",
        panel_label="A",
    )

    img_b = f"img_{uuid.uuid4().hex[:8]}"
    key_b, chk_b, _ = filestore.save_image(pid, img_b, _make_png_bytes((40, 180, 40)), "png")
    repo.create_image_asset(
        image_id=img_b,
        project_id=pid,
        page_number=1,
        xref=11,
        placement_index=1,
        bbox={"x0": 110, "y0": 0, "x1": 210, "y1": 100},
        original_caption="Figure 1. Shared multi-panel caption.",
        caption_position="below",
        needs_caption_review=False,
        review_reasons=[],
        suggested_filename="fig1_b.png",
        file_storage_key=key_b,
        file_checksum=chk_b,
        image_format="png",
        processing_status="approved",
        group_id=grp_shared,
        association_type="group_matched",
        panel_label="B",
    )

    img_c = f"img_{uuid.uuid4().hex[:8]}"
    key_c, chk_c, _ = filestore.save_image(pid, img_c, _make_png_bytes((40, 40, 220)), "png")
    repo.create_image_asset(
        image_id=img_c,
        project_id=pid,
        page_number=2,
        xref=12,
        placement_index=0,
        bbox={"x0": 0, "y0": 0, "x1": 100, "y1": 100},
        original_caption="Figure 2. Single-image group caption.",
        caption_position="below",
        needs_caption_review=False,
        review_reasons=[],
        suggested_filename="fig2.png",
        file_storage_key=key_c,
        file_checksum=chk_c,
        image_format="png",
        processing_status="approved",
        group_id=grp_single,
        association_type="group_matched",
    )

    # Add multiple versions & approvals for img_a, img_b, img_c
    v_a1 = f"ver_{uuid.uuid4().hex[:8]}"
    v_a2 = f"ver_{uuid.uuid4().hex[:8]}"
    repo.create_alt_text_version(version_id=v_a1, image_id=img_a, version_number=1, text="Old draft A", status="success")
    repo.create_alt_text_version(version_id=v_a2, image_id=img_a, version_number=2, text="Final alt text A", status="success")
    repo.create_approval(approval_id=f"app_{uuid.uuid4().hex[:8]}", image_id=img_a, alt_text_version_id=v_a2)

    v_b1 = f"ver_{uuid.uuid4().hex[:8]}"
    repo.create_alt_text_version(version_id=v_b1, image_id=img_b, version_number=1, text="Final alt text B", status="success")
    repo.create_approval(approval_id=f"app_{uuid.uuid4().hex[:8]}", image_id=img_b, alt_text_version_id=v_b1)

    v_c1 = f"ver_{uuid.uuid4().hex[:8]}"
    repo.create_alt_text_version(version_id=v_c1, image_id=img_c, version_number=1, text="Final alt text C", status="success")
    repo.create_approval(approval_id=f"app_{uuid.uuid4().hex[:8]}", image_id=img_c, alt_text_version_id=v_c1)

    return {
        "project_id": pid,
        "source_key": src_key,
        "grp_shared": grp_shared,
        "grp_single": grp_single,
        "img_a": img_a,
        "key_a": key_a,
        "img_b": img_b,
        "key_b": key_b,
        "img_c": img_c,
        "key_c": key_c,
    }


def test_permanent_deletion_shared_caption_and_word_export(tmp_path, monkeypatch):
    _, client, repo, filestore = _setup_app(tmp_path, monkeypatch)
    data = _seed_project_with_images(repo, filestore)
    pid = data["project_id"]

    # Delete Image A (which has 2 versions, 1 approval, exclusive blob, and shares grp_shared with Image B)
    res = client.delete(f"/api/projects/{pid}/images/{data['img_a']}")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "deleted"
    assert body["deleted_blob"] is True
    assert body["shared_blob_preserved"] is False
    assert body["orphaned_group_deleted"] is False

    # Image A and its versions/approval/blob are gone
    assert repo.get_image_asset(data["img_a"]) is None
    assert repo.list_image_versions(data["img_a"]) == []
    assert repo.get_approval_for_image(data["img_a"]) is None
    assert filestore.exists(pid, data["key_a"]) is False

    # Original PDF remains intact
    assert filestore.exists(pid, data["source_key"]) is True

    # Shared caption group and Image B remain completely untouched
    grp_shared = repo.get_figure_group(data["grp_shared"])
    assert grp_shared is not None
    assert grp_shared["caption_text"] == "Figure 1. Shared multi-panel caption."
    img_b = repo.get_image_asset(data["img_b"])
    assert img_b is not None
    assert img_b["group_id"] == data["grp_shared"]
    assert img_b["processing_status"] == "approved"
    assert repo.get_approval_for_image(data["img_b"]) is not None
    assert repo.list_image_versions(data["img_b"])[0]["text"] == "Final alt text B"
    assert filestore.exists(pid, data["key_b"]) is True

    # Deleting Image C cleans up its orphaned single-image group
    res_c = client.delete(f"/api/projects/{pid}/images/{data['img_c']}")
    assert res_c.status_code == 200
    assert res_c.json()["orphaned_group_deleted"] is True
    assert repo.get_figure_group(data["grp_single"]) is None

    # Already-deleted image returns 404 safely
    res_again = client.delete(f"/api/projects/{pid}/images/{data['img_a']}")
    assert res_again.status_code == 404

    # Word export eligibility and DOCX export exclude deleted images & their alt texts
    elig = check_export_eligibility(repo, pid)
    assert elig["can_export"] is True
    assert elig["total_images"] == 1
    export_rec = export_project_docx(repo, filestore, pid)
    assert export_rec["figure_count"] == 1
    docx_bytes = filestore.read_bytes(pid, export_rec["file_storage_key"])
    from docx import Document
    doc = Document(io.BytesIO(docx_bytes))
    full_text = "\n".join(p.text for p in doc.paragraphs)
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                full_text += "\n" + cell.text
    assert "Final alt text B" in full_text
    assert "Final alt text A" not in full_text
    assert "Old draft A" not in full_text
    assert "Final alt text C" not in full_text


def test_shared_blob_asset_is_preserved(tmp_path, monkeypatch):
    _, client, repo, filestore = _setup_app(tmp_path, monkeypatch)
    pid = f"proj_{uuid.uuid4().hex[:8]}"
    src_key, src_chk, _ = filestore.save_source_pdf(pid, b"%PDF-1.4", "shared.pdf")
    repo.create_project(
        project_id=pid, name="Shared Blob", source_filename="shared.pdf",
        source_storage_key=src_key, source_checksum=src_chk,
    )
    shared_key, shared_chk, _ = filestore.save_image(pid, "shared_img", _make_png_bytes(), "png")
    img1 = f"img_{uuid.uuid4().hex[:8]}"
    img2 = f"img_{uuid.uuid4().hex[:8]}"
    for idx, iid in enumerate((img1, img2)):
        repo.create_image_asset(
            image_id=iid, project_id=pid, page_number=1, xref=50, placement_index=idx,
            bbox={"x0": 0, "y0": 0, "x1": 50, "y1": 50}, original_caption="",
            caption_position=None, needs_caption_review=False, review_reasons=[],
            suggested_filename=f"shared_{idx}.png", file_storage_key=shared_key,
            file_checksum=shared_chk, image_format="png",
        )

    res = client.delete(f"/api/projects/{pid}/images/{img1}")
    assert res.status_code == 200
    assert res.json()["shared_blob_preserved"] is True
    assert res.json()["deleted_blob"] is False
    assert filestore.exists(pid, shared_key) is True
    assert repo.get_image_asset(img2) is not None


def test_unauthorized_image_deletion_rejected(tmp_path, monkeypatch):
    _, client, repo, filestore = _setup_app(tmp_path, monkeypatch, auth_enabled=True)
    # Create two users
    repo.create_user(user_id="user_owner", email="owner@example.com", password="Password123!")
    repo.create_user(user_id="user_other", email="other@example.com", password="Password123!")
    data = _seed_project_with_images(repo, filestore, owner_id="user_owner")

    # Unauthenticated request rejected
    unauth = client.delete(f"/api/projects/{data['project_id']}/images/{data['img_a']}")
    assert unauth.status_code == 401

    # Different authenticated user rejected
    csrf_resp = client.get("/api/auth/csrf-token")
    assert csrf_resp.status_code == 200
    pre_csrf = csrf_resp.json()["csrf_token"]
    login_res = client.post(
        "/api/auth/login",
        json={"email": "other@example.com", "password": "Password123!"},
        headers={"X-CSRF-Token": pre_csrf},
    )
    assert login_res.status_code == 200, login_res.text
    csrf_token = login_res.json()["csrf_token"]
    forbidden = client.delete(
        f"/api/projects/{data['project_id']}/images/{data['img_a']}",
        headers={"X-CSRF-Token": csrf_token},
    )
    assert forbidden.status_code == 403
    assert repo.get_image_asset(data["img_a"]) is not None


def test_durable_two_phase_cleanup_and_retry_on_storage_failure(tmp_path, monkeypatch):
    _, client, repo, filestore = _setup_app(tmp_path, monkeypatch)
    data = _seed_project_with_images(repo, filestore)
    pid = data["project_id"]

    orig_delete_object = filestore.delete_object

    def _failing_delete_object(project_id, relative_key):
        return DeletionResult(failed={relative_key: "Simulated Blob 503"})

    monkeypatch.setattr(filestore, "delete_object", _failing_delete_object)
    res = client.delete(f"/api/projects/{pid}/images/{data['img_a']}")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "deleted"
    assert body["cleanup_status"] == "pending_retry"
    op_id = body["cleanup_operation_id"]
    assert op_id

    # DB deletion committed cleanly (image, versions, approval removed; unrelated images intact)
    assert repo.get_image_asset(data["img_a"]) is None
    assert repo.list_image_versions(data["img_a"]) == []
    assert repo.get_approval_for_image(data["img_a"]) is None
    assert len(repo.list_project_images(pid)) == 2
    # Blob still exists until retry succeeds, and cleanup_operation is recorded as failed
    assert filestore.exists(pid, data["key_a"]) is True
    op = repo.get_cleanup_operation(op_id)
    assert op["status"] == "failed"
    assert op["cleanup_mode"] == "delete_image"

    # Retry succeeds via existing /api/cleanup/{operation_id}/retry endpoint without deleting other images
    monkeypatch.setattr(filestore, "delete_object", orig_delete_object)
    retry_res = client.post(f"/api/cleanup/{op_id}/retry")
    assert retry_res.status_code == 200
    assert retry_res.json()["operation"]["status"] == "completed"
    assert filestore.exists(pid, data["key_a"]) is False
    assert len(repo.list_project_images(pid)) == 2
    assert filestore.exists(pid, data["key_b"]) is True


def test_tombstone_source_checksum_scoping_and_grouping_fallback(tmp_path, monkeypatch):
    _, client, repo, filestore = _setup_app(tmp_path, monkeypatch)
    data = _seed_project_with_images(repo, filestore)
    pid = data["project_id"]

    res = client.delete(f"/api/projects/{pid}/images/{data['img_a']}")
    assert res.status_code == 200

    # Same source_checksum -> suppressed
    assert repo.create_image_assets_batch([{
        "image_id": f"img_{uuid.uuid4().hex[:8]}",
        "project_id": pid,
        "page_number": 1,
        "xref": 10,
        "placement_index": 0,
        "bbox": {"x0": 0, "y0": 0, "x1": 100, "y1": 100},
        "suggested_filename": "fig1_a.png",
        "file_storage_key": "images/recreated.png",
        "file_checksum": "chk",
        "image_format": "png",
    }]) == 0

    # New source PDF (different source_checksum) -> allowed!
    with repo.db.session() as conn:
        conn.execute("UPDATE projects SET source_checksum = 'new_pdf_checksum_v2' WHERE id = ?;", (pid,))

    assert (1, 10, 0) not in repo.list_image_asset_source_keys(pid)
    assert repo.create_image_assets_batch([{
        "image_id": f"img_{uuid.uuid4().hex[:8]}",
        "project_id": pid,
        "page_number": 1,
        "xref": 10,
        "placement_index": 0,
        "bbox": {"x0": 0, "y0": 0, "x1": 100, "y1": 100},
        "suggested_filename": "fig1_a_v2.png",
        "file_storage_key": "images/recreated_v2.png",
        "file_checksum": "chk2",
        "image_format": "png",
    }]) == 1

    # _finalize_document_grouping resolves image_id=None via fallback_source_map and skips deleted images
    from types import SimpleNamespace
    from src.worker.extraction_worker import _finalize_document_grouping

    class FakeEngine:
        def group_extracted_pages(self, images_by_page, text_blocks_by_page, page_dimensions):
            alive_img = SimpleNamespace(
                image_id=None,  # forces fallback_source_map lookup!
                page_number=1, xref=11, placement_index=1,
                group_id="raw_grp_alive", association_type="group_matched",
                association_confidence=0.95, panel_label="B",
                caption="Figure 1. Shared multi-panel caption.", caption_position="below",
                needs_caption_review=False, review_reasons=[],
            )
            grp = SimpleNamespace(
                group_id="raw_grp_alive", caption_text="Figure 1. Shared multi-panel caption.",
                caption_page_number=1, caption_position="below", figure_label="Figure 1",
                is_cross_page=False, review_status="confirmed", review_reasons=[],
            )
            return [alive_img], [grp]

    _finalize_document_grouping(repo, pid, FakeEngine(), [{"images_by_page": {}, "text_blocks_by_page": {}, "page_dimensions": {}}])
    assert repo.get_image_asset(data["img_b"])["group_id"] == data["grp_shared"]


def test_extraction_tombstone_prevents_reinsertion_and_keeps_job_alive(tmp_path, monkeypatch):
    _, client, repo, filestore = _setup_app(tmp_path, monkeypatch)
    data = _seed_project_with_images(repo, filestore)
    pid = data["project_id"]

    job_id = f"job_{uuid.uuid4().hex[:8]}"
    repo.create_job(job_id=job_id, project_id=pid, job_type="pdf_extraction")
    repo.update_job_status(job_id, "running")

    res = client.delete(f"/api/projects/{pid}/images/{data['img_a']}")
    assert res.status_code == 200

    # Extraction job is NOT cancelled
    job = repo.get_job(job_id)
    assert job["status"] == "running"

    # Worker source-key check includes tombstoned key
    source_keys = repo.list_image_asset_source_keys(pid)
    assert (1, 10, 0) in source_keys

    # Retrying batch insert or single insert with same (project_id, page_number, xref, placement_index) is blocked
    inserted = repo.create_image_assets_batch([{
        "image_id": f"img_{uuid.uuid4().hex[:8]}",
        "project_id": pid,
        "page_number": 1,
        "xref": 10,
        "placement_index": 0,
        "bbox": {"x0": 0, "y0": 0, "x1": 100, "y1": 100},
        "suggested_filename": "fig1_a.png",
        "file_storage_key": "images/recreated.png",
        "file_checksum": "chk",
        "image_format": "png",
    }])
    assert inserted == 0
    assert len(repo.list_project_images(pid)) == 2


def test_concurrent_generation_cannot_restore_deleted_image(tmp_path, monkeypatch):
    app, _, repo, filestore = _setup_app(tmp_path, monkeypatch)
    data = _seed_project_with_images(repo, filestore)
    pid = data["project_id"]
    img_a = data["img_a"]

    class DeletingProvider:
        provider_name = "mock"
        model_name = "mock-v1"

        def generate(self, request: GenerationRequest) -> GenerationResult:
            # Simulate user deleting img_a while AI request is in-flight
            repo.delete_image_permanently(pid, img_a, storage=filestore)
            return GenerationResult(
                draft_text="Newly generated alt text",
                provider="mock",
                model="mock-v1",
                language="en-GB",
                prompt_hash="hash",
                token_usage=TokenUsage(input_tokens=10, output_tokens=5),
                status="success",
            )

    app.state.generator.provider = DeletingProvider()
    with pytest.raises(ValueError, match="does not exist or was deleted"):
        app.state.generator.generate_for_image(project_id=pid, image_id=img_a)

    assert repo.get_image_asset(img_a) is None
    assert repo.list_image_versions(img_a) == []


def test_postgres_delete_image_permanently_and_tombstone():
    database_url = os.environ.get(
        "PG_TEST_DATABASE_URL",
        "host=/tmp user=postgres dbname=alttext_test",
    )
    conn = PostgresConnection(database_url=database_url)
    with conn.session() as c:
        with c.cursor() as cur:
            cur.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
            cur.execute("GRANT ALL ON SCHEMA public TO postgres;")
    pg_apply_migrations(conn)
    repo = PostgresRepository(conn)

    pid = f"pg_proj_{uuid.uuid4().hex[:8]}"
    repo.create_project(
        project_id=pid, name="PG Delete Test", source_filename="doc.pdf",
        source_storage_key="source/doc.pdf", source_checksum="srcchk",
    )
    gid = f"pg_grp_{uuid.uuid4().hex[:8]}"
    repo.create_figure_group(
        group_id=gid, project_id=pid, caption_text="Shared PG Caption",
        caption_page_number=1,
    )
    img1 = f"pg_img_{uuid.uuid4().hex[:8]}"
    img2 = f"pg_img_{uuid.uuid4().hex[:8]}"
    repo.create_image_asset(
        image_id=img1, project_id=pid, page_number=1, xref=1, placement_index=0,
        bbox={"x0": 0, "y0": 0, "x1": 10, "y1": 10}, original_caption="Shared PG Caption",
        caption_position="below", needs_caption_review=False, review_reasons=[],
        suggested_filename="a.png", file_storage_key="images/a.png", file_checksum="c1",
        image_format="png", group_id=gid,
    )
    repo.create_image_asset(
        image_id=img2, project_id=pid, page_number=1, xref=2, placement_index=0,
        bbox={"x0": 20, "y0": 0, "x1": 30, "y1": 10}, original_caption="Shared PG Caption",
        caption_position="below", needs_caption_review=False, review_reasons=[],
        suggested_filename="b.png", file_storage_key="images/b.png", file_checksum="c2",
        image_format="png", group_id=gid,
    )
    v1 = f"pg_ver_{uuid.uuid4().hex[:8]}"
    repo.create_alt_text_version(version_id=v1, image_id=img1, version_number=1, text="Alt 1")

    res = repo.delete_image_permanently(pid, img1)
    assert res["status"] == "deleted"
    assert res["orphaned_group_deleted"] is False
    assert repo.get_image_asset(img1) is None
    assert repo.get_figure_group(gid) is not None
    assert repo.get_image_asset(img2)["group_id"] == gid

    # Tombstone blocks batch re-insertion
    assert repo.create_image_assets_batch([{
        "image_id": f"pg_img_{uuid.uuid4().hex[:8]}",
        "project_id": pid, "page_number": 1, "xref": 1, "placement_index": 0,
        "bbox": {"x0": 0, "y0": 0, "x1": 10, "y1": 10},
        "suggested_filename": "a.png", "file_storage_key": "images/a.png",
        "file_checksum": "c1", "image_format": "png",
    }]) == 0

    # Concurrent version creation on deleted image raises ValueError
    with pytest.raises(ValueError, match="does not exist or was deleted"):
        repo.create_alt_text_version(version_id=f"pg_ver_{uuid.uuid4().hex[:8]}", image_id=img1, version_number=2, text="Should fail")
