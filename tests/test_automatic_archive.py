"""Exercise the full upload queue with fictional sources and a fake AI provider."""

from contextlib import closing
import hashlib
from io import BytesIO
import json
from unittest.mock import patch

import ai_providers
import app as health
import archive_review
import archive_review_ai
import background_jobs as jobs


REPORT = """虚构青叶医院
体检报告
检查日期：2026-04-05
检查项目 实测值 参考范围 单位 标志
总胆固醇 7.11 2.9--5.86 mmol/L ↑
诊断：异常？
项目待识别 9.17"""
DETECTED = {
    "name": "总胆固醇", "value": "7.11", "unit": "mmol/L", "reference": "2.9--5.86",
    "flag": "↑", "evidence": "总胆固醇 7.11 2.9--5.86 mmol/L ↑",
}


def structured(data, schema, instructions, timeout=90):
    if "pages" in data:
        return {}
    return {"documents": [
        {"id": row["id"], "fields": dict.fromkeys(archive_review_ai.FIELDS, []) | {
            "hospital": ["虚构青叶医院"], "doc_date": ["检查日期:2026-04-05"], "diagnosis": ["诊断:异常?"],
         },
         "abnormal_status": "uncertain", "abnormal_items": [DETECTED],
         "unresolved_excerpts": ["项目待识别 9.17"]}
        for row in data["documents"]
    ]}


def setup(root):
    web = health.create_app(root, run_background=False)
    web.config["TESTING"] = True
    db_path = web.config["DB_PATH"]
    with closing(health.open_db(db_path)) as db, db:
        db.execute("INSERT INTO members VALUES(1,'虚构家人')")
        db.execute("INSERT INTO accounts(id,member_id,username,password_hash,admin) VALUES(1,1,'fixture','unused',1)")
    client = web.test_client()
    with client.session_transaction() as session:
        session.update(uid=1, version=0, csrf="fixture")
    configure(db_path, {"provider": "ollama", "model": "fictional-ollama"})
    return client, db_path


def configure(path, config):
    with closing(health.open_db(path)) as db, db:
        db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('ai_config',?)", (json.dumps(config),))


def fake_photo(data, name, corners=None):
    return dict(text=REPORT if data != b"blank" else "", ext="jpg", preview=b"preview",
                filename=name, original=data, sha=hashlib.sha256(data).hexdigest())


def work(path, model=structured):
    def dispatch(job):
        if job["kind"] == "upload":
            health.process_upload_job(path, job)
        elif job["kind"] == archive_review.JOB_KIND:
            with closing(health.open_db(path)) as db:
                config = health.load_ai_config(db)
            archive_review.process_batch(path, job, health.now, config=config)
        else:
            raise AssertionError(f"Unexpected job kind {job['kind']}")

    with patch("app.process_photo", side_effect=fake_photo), patch("archive_review_ai.codex_ai.structured", side_effect=model):
        assert jobs.run_once(path, dispatch)


def upload(client, data, *, ai=True, filename="synthetic.jpg"):
    response = client.post("/upload", data={
        "csrf": "fixture", "member": "1", "codex": str(int(ai)), "photos": (BytesIO(data), filename)
    }, headers={"Accept": "application/json"}, content_type="multipart/form-data")
    return response.json["next"]


def progress(client, path):
    return client.get(path, headers={"Accept": "application/json"}).json


def test_opted_in_upload_archives_after_source_verification(tmp_path):
    client, db_path = setup(tmp_path)
    url = upload(client, b"report")
    work(db_path)
    assert progress(client, url)["phase"] == "review"
    work(db_path)
    assert progress(client, url) == {"state": "done", "next": "/document/1"}
    with closing(health.open_db(db_path)) as db:
        doc = db.execute("SELECT confirmed_at,confirmed_by FROM documents").fetchone()
        clinical = db.execute("SELECT diagnosis,abnormal_findings FROM clinical_details").fetchone()
        result = json.loads(db.execute("SELECT result_json FROM archive_ai_checks").fetchone()[0])
    assert doc["confirmed_at"] and doc["confirmed_by"] is None
    assert clinical["diagnosis"] == "诊断:异常？"
    assert "总胆固醇 7.11 mmol/L ↑（参考值 2.9--5.86 mmol/L）" in clinical["abnormal_findings"]
    assert result["provider"] == "ollama" and result["model"] == "fictional-ollama"
    assert "reasoning_effort" not in result
    assert result["unresolved_excerpts"] == ["项目待识别 9.17"]
    assert "AI 已核" in client.get("/document/1").get_data(as_text=True)


def test_opt_out_remains_manual_and_unreadable_is_marked(tmp_path):
    client, db_path = setup(tmp_path)
    manual = upload(client, b"manual", ai=False)
    work(db_path)
    assert progress(client, manual) == {"state": "done", "next": "/document/1"}
    assert "确认并归档" in client.get("/document/1").get_data(as_text=True)
    url = upload(client, b"blank")
    work(db_path)
    work(db_path)
    assert progress(client, url)["state"] == "done"
    with closing(health.open_db(db_path)) as db:
        state = json.loads(db.execute("SELECT result_json FROM archive_ai_checks").fetchone()[0])
        assert state["unreadable"] and state["reviewed"] is False and state["unreadable_pages"] == [1]
        assert "model" not in state and "provider" not in state


def test_consent_revoked_during_queue_keeps_original_and_can_retry(tmp_path):
    client, db_path = setup(tmp_path)
    url = upload(client, b"report")
    work(db_path)
    configure(db_path, {"provider": "codex", "consent": False})
    work(db_path)
    assert progress(client, url)["state"] == "failed"
    with closing(health.open_db(db_path)) as db:
        assert db.execute("SELECT confirmed_at FROM documents").fetchone()[0] is None
        assert db.execute("SELECT original FROM photos").fetchone()[0] == b"report"
    configure(db_path, {"provider": "codex", "consent": True})
    assert client.post(url, data={"csrf": "fixture"}).status_code == 303
    work(db_path)
    assert progress(client, url)["state"] == "done"
    with closing(health.open_db(db_path)) as db:
        state = json.loads(db.execute("SELECT result_json FROM archive_ai_checks").fetchone()[0])
        assert state["provider"] == "codex" and state["model"] == ai_providers.MODEL
        assert state["reasoning_effort"] == "high"


def test_cloud_assignment_only_auto_archives_already_assigned(tmp_path):
    _, db_path = setup(tmp_path)
    with closing(health.open_db(db_path)) as db, db:
        for pending in (False, True):
            original = f"cloud-{pending}".encode()
            key = hashlib.sha256(original).hexdigest()
            job, _ = jobs.enqueue(db, "upload", key, {"member_id": 1, "uploader": 1,
                                   "use_ai": True, "cloud_source": True, "assignment_pending": pending})
            db.execute("INSERT INTO upload_items(job_id,position,filename,original) VALUES(?,0,'sample.jpg',?)", (job, original))
    work(db_path)
    work(db_path)
    with closing(health.open_db(db_path)) as db:
        assert db.execute("SELECT COUNT(*) FROM documents WHERE assignment_pending=1 AND confirmed_at IS NULL").fetchone()[0] == 1
        assert db.execute("""SELECT COUNT(*) FROM archive_ai_checks a JOIN documents d ON d.id=a.document_id
                             WHERE d.assignment_pending=0""").fetchone()[0] == 1
        assert db.execute("""SELECT COUNT(*) FROM archive_ai_checks a JOIN documents d ON d.id=a.document_id
                             WHERE d.assignment_pending=1""").fetchone()[0] == 0


def test_archive_prompt_examples_schema_and_grounding():
    from ai_providers.prompts import EXAMPLES, catalog
    for focus in (False, True):
        key = "archive_review_focused" if focus else "archive_review"
        data, expected = EXAMPLES[key][0]
        with patch("archive_review_ai.codex_ai.structured", return_value=expected) as structured:
            source = data["documents"][0]
            result = archive_review_ai.review_documents([{"id": source["id"], "kind": source["kind"],
                                                          "text": source["source"]}], focused=focus)
        assert ai_providers._valid(expected, structured.call_args.args[1])
        assert result[source["id"]]["abnormal_items"] == expected["documents"][0]["abnormal_items"]
        assert any(entry["id"] == key and entry["version"] == "0.5.0" for entry in catalog())


def test_pdf_with_several_visits_keeps_exact_original_page_links(tmp_path):
    client, db_path = setup(tmp_path)
    original = b"%PDF-1.4 fictional multi-date document"
    digest = hashlib.sha256(original).hexdigest()
    report_title = "虚构青叶医院\n检验报告\n姓名：虚构家人\n科室：检验科\n检查日期："
    visit_title = "门诊病历\n虚构青叶医院\n姓名：虚构家人\n科室：内科\n就诊日期："
    pages = [
        report_title + "2026-04-05\n报告编号：R01\n第1页 / 共2页\n总胆固醇 7.11 2.9--5.86 mmol/L ↑",
        "报告编号：R01\n第2页 / 共2页\n报告日期：2026-04-06\n复查日期：2026-06-01\n甘油三酯 1.87 <1.7 mmol/L ↑",
        report_title + "2026-04-12\n报告编号：R01\n第1页\n肌酐 92 44--80 μmol/L ↑",
        visit_title + "2026-04-25\n主诉：咳嗽\n诊断：异常？\n"
        + visit_title + "2026-04-30\n主诉：回访\n检查结果：咳嗽减轻",
    ]

    def render(raw, _, remaining):
        assert raw == original and remaining >= len(pages)
        for page, text in enumerate(pages, 1):
            image = f"fictional page {page}".encode()
            yield dict(text=text, ext="jpg", preview=image, filename=f"第{page}页.jpg", original=image,
                       pdf_sha=digest, pdf_page=page, sha=hashlib.sha256(image).hexdigest())

    def model(data, schema, instructions, timeout=90):
        if "pages" in data:
            # Even an AI suggestion to merge across dates cannot join these visits.
            return {"groups": [{"pages": [0, 1, 2], "kind": "checkup", "visit": 1, "review": False},
                               {"pages": [3, 4], "kind": "record", "visit": 2, "review": False}]}
        return structured(data, schema, instructions, timeout=timeout)

    with patch("app.render_pdf_pages", side_effect=render):
        url = upload(client, original, filename="synthetic.pdf")
        work(db_path, model=model)
        assert progress(client, url)["phase"] == "review"
        work(db_path, model=model)
        assert progress(client, url)["state"] == "done"
        again = upload(client, original, filename="synthetic.pdf")
        work(db_path, model=model)
        assert progress(client, again)["state"] == "done"

    with closing(health.open_db(db_path)) as db:
        documents = db.execute("SELECT * FROM documents ORDER BY doc_date").fetchall()
        assert [doc["doc_date"] for doc in documents] == ["2026-04-05", "2026-04-12", "2026-04-25", "2026-04-30"]
        assert len({doc["visit_key"] for doc in documents}) == 4
        assert db.execute("SELECT COUNT(*) FROM pdf_sources").fetchone()[0] == 1
        for doc, expected_pages in zip(documents, [[1, 2], [3], [4], [4]]):
            assert doc["confirmed_at"]
            assert [row[0] for row in db.execute("""SELECT pdf_page FROM photos WHERE document_id=?
                                  ORDER BY batch_position""", (doc["id"],))] == expected_pages
            proof = client.get(f"/document/{doc['id']}/source-pdf/{digest}")
            assert proof.status_code == 200 and proof.data == original


def test_pdf_without_visit_date_does_not_promote_report_date(tmp_path):
    client, db_path = setup(tmp_path)
    original = b"%PDF-1.4 fictional report with issue date only"
    digest = hashlib.sha256(original).hexdigest()
    as_reported = "报告日期:2026-04-06"
    text = "虚构青叶医院\n检查报告\n检查结果:无异常\n" + as_reported

    def render(raw, _, remaining):
        assert raw == original and remaining > 0
        yield dict(text=text, ext="jpg", preview=b"image", filename="第1页.jpg", original=b"image",
                   pdf_sha=digest, pdf_page=1, sha=hashlib.sha256(b"image").hexdigest())

    def model(data, schema, instructions, timeout=90):
        if "pages" in data:
            return {"groups": [{"pages": [0], "kind": "checkup", "visit": None, "review": False}]}
        return {"documents": [{"id": data["documents"][0]["id"],
                               "fields": {**dict.fromkeys(archive_review_ai.FIELDS, []), "doc_date": [as_reported]},
                               "abnormal_status": "none_visible", "abnormal_items": [], "unresolved_excerpts": []}]}

    with patch("app.render_pdf_pages", side_effect=render):
        url = upload(client, original, filename="synthetic-undated.pdf")
        work(db_path, model=model)
        with closing(health.open_db(db_path)) as db:
            assert db.execute("SELECT doc_date FROM documents").fetchone()[0] == ""
        work(db_path, model=model)
        assert progress(client, url)["state"] == "done"
    with closing(health.open_db(db_path)) as db:
        doc = db.execute("SELECT doc_date, confirmed_at, group_review FROM documents").fetchone()
        audit = json.loads(db.execute("SELECT result_json FROM archive_ai_checks").fetchone()[0])
        assert doc["confirmed_at"] and doc["doc_date"] == ""
        assert audit["doc_date"] == "2026-04-06"
        assert doc["group_review"] in audit["notes"]
