"""合成输入仅存在于临时目录，正式平台不注册测试专题。"""
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from backend import exports, topics
from backend.main import create_app
from backend.qa import DeepSeekClient


@pytest.fixture
def sample(tmp_path, monkeypatch):
    monkeypatch.setattr(topics, "ROOT", tmp_path)
    monkeypatch.delenv("MINE_TOPIC_CHECK_FILE", raising=False)
    monkeypatch.setattr(exports, "_find_soffice", lambda: None)
    monkeypatch.delenv("MINE_QGIS_PYTHON", raising=False)
    folder = tmp_path / "check"
    folder.mkdir()
    manifest = dict(id="check", name="接口测试", unit="m", owner="测试组", mode="file")
    (folder / "manifest.json").write_text(json.dumps(manifest), encoding="utf8")
    raw = dict(schema_version="1", topic_id="check", unit="m", coordinates="mine_local_enh_m",
               epoch="2026-01-01", demo=True, source="测试", algorithm="test-v1", points=[
                   dict(id="A", pos=[1, 2, 3], value=4, abnormal=True),
                   dict(id="B", pos=[3, 4, 5], value=4, abnormal=False),
                   dict(id="C", pos=[5, 6, 7], value=None),
               ])
    path = folder / "snapshot.json"
    path.write_text(json.dumps(raw), encoding="utf8")
    output = tmp_path / "out"
    client = TestClient(create_app(output, tmp_path / "dist", DeepSeekClient()))
    response = client.get("/api/topics/check")
    assert response.status_code == 200
    selection = dict(topic_id="check", revision=response.json()["revision"])
    return SimpleNamespace(client=client, raw=raw, folder=folder, manifest=manifest,
                           output=output, path=path, selection=selection)


def test_empty(tmp_path):
    client = TestClient(create_app(tmp_path, tmp_path / "dist", topics={}))
    assert client.get("/api/topics").json() == []
    for route in ("scene", "topics/unknown"):
        assert client.get("/api/" + route).status_code == 404
    assert client.post("/api/query", json={"text": "test"}).status_code == 422


def test_query(sample):
    client = sample.client
    assert client.get("/api/topics").json() == [sample.manifest]
    for text, expected in [("最大值", "A、B"), ("平均值", "4 m"), ("异常", "未判定 1"),
                           ("C", "缺测"), ("数据概览", "有效 2")]:
        result = client.post("/api/query", json=dict(sample.selection, text=text))
        assert expected in result.json()["answer"]
    assert not list(sample.output.rglob("*.*"))


def test_model_only_receives_question(sample):
    requests = []

    def chat(request):
        body = json.loads(request.content)
        requests.append(body)
        assert body["messages"][1]["content"] == "询问峰顶"
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"intent":"maximum"}'}}]})

    ai = DeepSeekClient("test", transport=httpx.MockTransport(chat))
    client = TestClient(create_app(sample.output, deepseek=ai))
    payload = dict(sample.selection, text="询问峰顶")
    client.post("/api/query", json=payload)
    assert not requests
    response = client.post("/api/query", json=dict(payload, use_ai=True))
    assert "A、B" in response.json()["answer"]
    assert len(requests) == 1


@pytest.mark.parametrize("change", [
    {"unit": "kg"}, {"topic_id": "bad"}, {"epoch": "2026-02-30"}, {"coordinates": "EPSG:4326"},
    {"schema_version": "2"}, {"extra": True}, {"demo": "true"},
])
def test_invalid_snapshot(sample, change):
    sample.path.write_text(json.dumps(dict(sample.raw, **change)))
    response = sample.client.get("/api/topics/check")
    assert response.status_code == 503 and str(sample.folder) not in response.text


@pytest.mark.parametrize("point", [
    {"id": "B"}, {"value": float("nan")}, {"pos": [0, 1]}, {"value": None}, {"id": " "},
])
def test_invalid_point(sample, point):
    sample.raw["points"][0].update(point)
    with pytest.raises(ValueError):
        topics.Snapshot.model_validate(sample.raw)


def test_provider(sample, monkeypatch):
    item = topics.Topic(**dict(sample.manifest, mode="provider"))
    monkeypatch.setattr(topics, "import_module", lambda name: SimpleNamespace(load=lambda: sample.raw))
    assert topics.load_snapshot(item).topic_id == "check"


def test_changed_data(sample):
    sample.path.write_text(json.dumps(dict(sample.raw, points=[])))
    for endpoint, extra in [("query", {"text": "A"}), ("exports", {"kind": "map"})]:
        assert sample.client.post("/api/" + endpoint, json=dict(sample.selection, **extra)).status_code == 409


@pytest.mark.parametrize("kind,extensions", [
    ("map", [".png", ".pdf"]), ("report", [".docx"]), ("report_map", [".png", ".pdf", ".docx"]),
])
def test_export(sample, kind, extensions):
    response = sample.client.post("/api/exports", json=dict(sample.selection, kind=kind))
    assert response.status_code == 200
    files = response.json()["files"]
    assert [Path(f["name"]).suffix for f in files] == extensions
    for item in files:
        raw = sample.client.get(item["url"]).content
        assert raw.startswith({".docx": b"PK", ".png": b"\x89PNG", ".pdf": b"%PDF"}[Path(item["name"]).suffix])


def test_all_pr_manifests(monkeypatch):
    for path in topics.ROOT.glob("*/manifest.json"):
        topic = topics.read_topic(path.parent)
        topics.module_router(topic)
        monkeypatch.delenv(f"MINE_TOPIC_{topic.id.upper()}_FILE", raising=False)
        assert topics.load_snapshot(topic).demo, "PR 必须提供可离线运行的模拟样例"

def test_documented_example(monkeypatch, tmp_path):
    monkeypatch.setattr(topics, "ROOT", Path(__file__).resolve().parents[1] / "docs")
    monkeypatch.delenv("MINE_TOPIC_EXAMPLE_TOPIC_FILE", raising=False)
    client = TestClient(create_app(tmp_path))
    data = client.get("/api/topics/example_topic").json()
    payload = dict(topic_id="example_topic", revision=data["revision"], text="平均值")
    assert "2 m" in client.post("/api/query", json=payload).json()["answer"]


def test_module_router(sample, monkeypatch):
    from fastapi import APIRouter

    router = APIRouter()

    @router.get("/status")
    def status():
        return {"ready": True}

    (sample.folder / "api.py").touch()
    monkeypatch.setattr(topics, "import_module", lambda name: SimpleNamespace(router=router))
    client = TestClient(create_app(sample.output))
    assert client.get("/api/modules/check/status").json() == {"ready": True}
    assert client.get("/api/status").status_code == 404
