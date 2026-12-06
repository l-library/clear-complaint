"""手填病例经真实路由、数据库、账号导出和硬删除的验收。"""

import io
import json
from datetime import datetime
from pathlib import Path
from typing import cast
from zipfile import ZipFile

from fastapi.testclient import TestClient
from httpx import Response

from app.core.config import get_settings

CASES = "/api/archive/cases"
FIELDS = {
    "visit_date": "2024-02-29",
    "institution": "合成机构",
    "department": "合成科室",
    "chief_complaint": "合成主诉",
    "medical_history": "合成病史",
    "examinations": "合成检查及结果",
    "original_diagnosis": "合成诊断",
    "original_management": "合成医嘱",
}


def _data(response: Response) -> dict[str, object]:
    assert response.status_code == 200, response.text
    return cast(dict[str, object], response.json()["data"])


def _register(client: TestClient, phone: str) -> dict[str, str]:
    data = _data(
        client.post(
            "/api/auth/register",
            json={
                "phone": phone,
                "password": "passw0rd",
                "consent_version": get_settings().privacy_version,
                "accept_privacy": True,
                "accept_sensitive": True,
            },
        )
    )
    token = cast(dict[str, str], data["tokens"])["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _export(client: TestClient, headers: dict[str, str]) -> list[dict[str, object]]:
    data = _data(client.get("/api/export", headers=headers))
    response = client.get("/api/export/" + cast(str, data["url"]).rsplit("/", 1)[-1])
    assert response.status_code == 200
    with ZipFile(io.BytesIO(response.content)) as archive:
        return cast(list[dict[str, object]], json.loads(archive.read("data.json"))["cases"])


def test_case_crud_pagination_and_owner_isolation(db_client: TestClient) -> None:
    owner = _register(db_client, "13800000051")
    other = _register(db_client, "13800000052")
    assert db_client.get(CASES).status_code == 401
    created = _data(db_client.post(CASES, headers=owner, json=FIELDS))
    assert {key: created[key] for key in FIELDS} == FIELDS
    assert created["created_at"] == created["updated_at"]
    datetime.strptime(cast(str, created["created_at"]), "%Y-%m-%d %H:%M:%S")
    item = f"{CASES}/{created['id']}"
    assert _data(db_client.get(item, headers=owner)) == created

    unknown = _data(db_client.post(CASES, headers=owner, json={"original_management": "合成"}))
    assert all(unknown[key] is None for key in ("visit_date", "institution", "department"))
    assert _data(db_client.get(CASES, headers=owner, params={"page": 2, "size": 1})) == {
        "records": [created],
        "total": 2,
        "page": 2,
        "size": 1,
    }
    assert _data(db_client.get(CASES, headers=other))["records"] == []
    assert db_client.get(item, headers=other).status_code == 404
    assert db_client.put(item, headers=other, json=FIELDS).status_code == 404
    assert db_client.delete(item, headers=other).status_code == 404

    updated = _data(db_client.put(item, headers=owner, json={"medical_history": "合成修改"}))
    assert updated["visit_date"] is None and updated["chief_complaint"] is None
    assert updated["medical_history"] == "合成修改"
    assert updated["created_at"] == created["created_at"]
    assert _data(db_client.get(item, headers=owner)) == updated
    assert db_client.delete(item, headers=owner).json()["data"] is None
    assert db_client.get(item, headers=owner).status_code == 404
    assert _data(db_client.get(CASES, headers=owner))["records"] == [unknown]


def test_case_field_and_unicode_limits(db_client: TestClient) -> None:
    owner = _register(db_client, "13800000053")
    for invalid in (
        {"institution": "合成机构", "chief_complaint": " \n\u3000"},
        {"chief_complaint": "合成", "visit_date": "2025-02-29"},
        {"chief_complaint": "合成", "visit_date": "20240229"},
        {"chief_complaint": "合成", "original_text": "不接受额外字段"},
        {"chief_complaint": "合成\x00"},
    ):
        assert db_client.post(CASES, headers=owner, json=invalid).status_code == 400
    boundary = {"institution": "合成", "chief_complaint": "🧪" * 4998}
    created = _data(db_client.post(CASES, headers=owner, json=boundary))
    assert created["chief_complaint"] == boundary["chief_complaint"]
    oversized = {**boundary, "original_diagnosis": "字"}
    assert db_client.post(CASES, headers=owner, json=oversized).status_code == 400
    item = f"{CASES}/{created['id']}"
    updated = _data(db_client.put(item, headers=owner, json=boundary))
    assert updated["chief_complaint"] == boundary["chief_complaint"]
    assert db_client.put(item, headers=owner, json=oversized).status_code == 400
    blank = {"institution": "合成机构", "original_diagnosis": " \n\u3000"}
    assert db_client.put(item, headers=owner, json=blank).status_code == 400
    assert _data(db_client.get(item, headers=owner)) == updated


def test_case_rejects_invisible_clinical_text_and_lone_surrogates(db_client: TestClient) -> None:
    owner = _register(db_client, "13800000056")
    original = {"chief_complaint": "\u200b合成\ufeff 👩\u200d🔬"}
    created = _data(db_client.post(CASES, headers=owner, json=original))
    assert created["chief_complaint"] == original["chief_complaint"]
    item = f"{CASES}/{created['id']}"
    updated = _data(db_client.put(item, headers=owner, json=original))
    assert updated["chief_complaint"] == original["chief_complaint"]

    headers = {**owner, "Content-Type": "application/json"}
    for method, url in (("POST", CASES), ("PUT", item)):
        for blank in ("\u200b", "\ufeff", " \u3000\x1c\x85\u200d\u2060"):
            response = db_client.request(
                method,
                url,
                headers=owner,
                json={"institution": "合成机构", "chief_complaint": blank},
            )
            assert response.status_code == 400, response.text
            assert response.json()["message"] == "请至少填写一项病例内容"
        for field in FIELDS.keys() - {"visit_date"}:
            for surrogate in ("\ud800", "\udc00"):
                payload = {**original, field: f"合成不回显{surrogate}"}
                # The actual request is ASCII JSON with an escaped lone surrogate.
                response = db_client.request(
                    method, url, headers=headers, content=json.dumps(payload).encode("ascii")
                )
                assert response.status_code == 400, response.text
                assert response.json() == {
                    "code": 400,
                    "message": "病例文本包含不支持的字符",
                    "data": None,
                }
        assert _data(db_client.get(item, headers=owner)) == updated
        assert _data(db_client.get(CASES, headers=owner))["records"] == [updated]


def test_case_export_clear_and_account_delete(db_client: TestClient, export_dir: Path) -> None:
    owner = _register(db_client, "13800000054")
    other = _register(db_client, "13800000055")
    created = _data(db_client.post(CASES, headers=owner, json=FIELDS))
    other_case = _data(db_client.post(CASES, headers=other, json={"examinations": "合成"}))
    assert _export(db_client, owner) == [created]
    assert set(created) == {*FIELDS, "id", "created_at", "updated_at"}
    assert _export(db_client, other) == [other_case]

    clear = _data(db_client.request("DELETE", "/api/data", headers=owner, json={"confirm": "删除"}))
    assert cast(dict[str, int], clear["cleared"])["cases"] == 1
    assert _data(db_client.get(CASES, headers=owner))["records"] == []
    assert _export(db_client, owner) == []
    _data(db_client.post(CASES, headers=owner, json=FIELDS))
    deleted = db_client.request("DELETE", "/api/account", headers=owner, json={"confirm": "删除"})
    assert deleted.status_code == 200, deleted.text
    assert db_client.get(CASES, headers=owner).status_code == 401
    assert _data(db_client.get(CASES, headers=other))["records"] == [other_case]
    # test_data_clear_coverage verifies the database has no remaining case rows for an erased user.
