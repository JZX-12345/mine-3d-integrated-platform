"""模拟矿井后端接口测试。

测试只使用临时目录和注入的导出器；DeepSeek 请求全部走 httpx.MockTransport，
不会调用真实网络、真实 QGIS，也不会覆盖 backend/output 中的文件。
"""

from __future__ import annotations

import copy
import json
import logging
import math
import re
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import quote

import pytest
import httpx
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import backend.main as mine
from backend.main import (
    DEEPSEEK_API_URL,
    DEFAULT_DEEPSEEK_MODEL,
    DeepSeekClient,
    create_app,
)


MAP_KINDS = {"M01", "M02", "M03"}
REPORT_KINDS = {"report", "report_map"}
ALL_EXPORT_KINDS = MAP_KINDS | REPORT_KINDS
_AUTO = object()


class RecordingExporter:
    """符合 export_files 签名的最小假导出器，同时记录收到的全部参数。"""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self,
        scene: dict[str, Any],
        kind: str,
        route: str,
        targets: list[str],
        answer: str,
        output_dir: Path,
    ) -> list[dict[str, str]]:
        index = len(self.calls) + 1
        name = f"{kind}_{index}_测试成果.txt"
        record = {
            "scene": copy.deepcopy(scene),
            "kind": kind,
            "route": route,
            "targets": list(targets),
            "answer": answer,
            "output_dir": Path(output_dir),
            "name": name,
        }
        self.calls.append(record)
        if self.fail:
            raise RuntimeError("内部路径 C:\\secret\\mine")
        output = Path(output_dir) / name
        output.write_text(answer, encoding="utf-8")
        return [{"name": name, "url": "/api/files/" + quote(name)}]


class FakeDeepSeek:
    """模拟 DeepSeek 客户端：意图请求返回 JSON，正文请求回显统计摘要。"""

    enabled = True

    def __init__(
        self,
        intent: dict[str, Any] | str,
        *,
        echo_report: bool = False,
        report_suffix: str = "",
        fail: bool = False,
    ) -> None:
        self.intent = intent
        self.echo_report = echo_report
        self.report_suffix = report_suffix
        self.fail = fail
        self.calls: list[dict[str, Any]] = []

    @staticmethod
    def _source_from_messages(messages: list[dict[str, str]]) -> str:
        content = messages[-1]["content"]
        start = "事实材料如下：\n\n"
        end = "\n\n请仅依据以上事实材料撰写报告正文。"
        return content.split(start, 1)[1].rsplit(end, 1)[0]

    async def chat(
        self,
        messages: list[dict[str, str]],
        json_mode: bool = False,
        max_tokens: int | None = None,
    ) -> str:
        self.calls.append(
            {"json_mode": json_mode, "messages": messages, "max_tokens": max_tokens}
        )
        if self.fail:
            raise RuntimeError("DeepSeek 不可用")
        if json_mode:
            if isinstance(self.intent, str):
                return self.intent
            return json.dumps(self.intent, ensure_ascii=False)
        if self.echo_report:
            return "模型整理：" + self._source_from_messages(messages) + self.report_suffix
        return ""


def deepseek_completion(content: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "mock-deepseek",
            "object": "chat.completion",
            "model": DEFAULT_DEEPSEEK_MODEL,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "stop",
                }
            ],
        },
    )


class MockDeepSeekTransport:
    """httpx.MockTransport 的处理器，记录请求并按顺序返回桩响应或抛出桩异常。"""

    def __init__(self, replies: list[httpx.Response | Exception]) -> None:
        self.replies = list(replies)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if not self.replies:
            raise AssertionError("测试出现了未安排的 DeepSeek 请求")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def payloads(self) -> list[dict[str, Any]]:
        return [json.loads(request.content.decode("utf-8")) for request in self.requests]


@contextmanager
def mine_client(
    workdir: Path,
    *,
    exporter: Any = _AUTO,
    deepseek: Any = None,
    web_dist: Path | None = None,
):
    workdir.mkdir(parents=True, exist_ok=True)
    active_exporter = RecordingExporter() if exporter is _AUTO else exporter
    app = create_app(
        db_path=workdir / "mine.db",
        output_dir=workdir / "output",
        web_dist=web_dist if web_dist is not None else workdir / "没有前端构建",
        exporter=active_exporter,
        deepseek=deepseek if deepseek is not None else DeepSeekClient(),
    )
    with TestClient(app) as client:
        yield SimpleNamespace(
            client=client,
            app=app,
            exporter=active_exporter,
            workdir=workdir,
        )


def post_query(
    client: TestClient,
    text: str = "",
    *,
    route: str = "R1",
    target: str | None = None,
    question: str | None = None,
):
    payload: dict[str, Any] = {"text": text, "route": route}
    if target is not None:
        payload["target"] = target
    if question is not None:
        payload["question"] = question
    return client.post("/api/query", json=payload)


def ok_json(response) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    return response.json()


def horizontal_length(points: list[list[float]]) -> float:
    total = 0.0
    for first, second in zip(points, points[1:]):
        total += math.hypot(second[0] - first[0], second[1] - first[1])
    return total


def point_at_chainage(points: list[list[float]], s: float) -> list[float]:
    remaining = s
    for first, second in zip(points, points[1:]):
        length = math.hypot(second[0] - first[0], second[1] - first[1])
        if length > 0 and remaining <= length + 1e-9:
            t = min(1.0, max(0.0, remaining / length))
            return [
                first[0] + (second[0] - first[0]) * t,
                first[1] + (second[1] - first[1]) * t,
                first[2] + (second[2] - first[2]) * t,
            ]
        remaining -= length
    return list(points[-1])


def assert_query_shape(data: dict[str, Any]) -> None:
    assert set(data) == {"answer", "targets", "files", "mode"}
    assert isinstance(data["answer"], str) and data["answer"]
    assert isinstance(data["targets"], list)
    assert all(isinstance(item, str) for item in data["targets"])
    assert isinstance(data["files"], list)
    assert all(set(item) == {"name", "url"} for item in data["files"])
    assert isinstance(data["mode"], str) and data["mode"]
    assert re.search(r"[\u4e00-\u9fff]", data["answer"])
    assert re.search(r"[\u4e00-\u9fff]", data["mode"])


def test_scene_contract_geometry_and_seed_consistency(tmp_path: Path) -> None:
    with mine_client(tmp_path / "scene") as env:
        data = ok_json(env.client.get("/api/scene"))

    assert set(data) == {"demo", "epoch", "portal", "routes", "sections", "temps"}
    assert data["demo"] is True
    assert data["epoch"] == "2026-12-01"
    assert data["portal"] == [0, 0, 0]

    routes = {route["id"]: route for route in data["routes"]}
    assert set(routes) == {"R1", "R2"}
    assert routes["R1"]["name"] == "主巷"
    assert routes["R2"]["name"] == "支巷"
    main_points = routes["R1"]["points"]
    branch_points = routes["R2"]["points"]

    # 主巷：从井口原点朝 +Y 进入，约 90 米，先向一侧弯曲再回转，沿线持续下降。
    assert main_points[0] == [0.0, 0.0, 0.0]
    assert main_points[1][1] > main_points[0][1]
    assert main_points[2][0] == main_points[0][0]
    assert 89.5 <= horizontal_length(main_points) <= 90.5
    assert max(point[0] for point in main_points) - min(point[0] for point in main_points) > 5
    assert main_points[-1][2] < main_points[0][2] - 3
    assert all(second[2] < first[2] for first, second in zip(main_points, main_points[1:]))

    # 支巷从主巷 48 米处分叉，自身约 24 米且下降。
    assert branch_points[0] == main_points[8]
    assert 23.5 <= horizontal_length(branch_points) <= 24.5
    assert branch_points[-1][2] < branch_points[0][2]
    assert branch_points[-1][1] > branch_points[0][1]

    # 断面：编号唯一、路线存在、里程在路线范围内、坐标按里程落在三维中线上。
    ids = [section["id"] for section in data["sections"]]
    assert len(ids) == len(set(ids)) == 11
    assert ["S01", "S02", "S03", "S04", "S05", "S06", "S07"] == [
        section["id"] for section in data["sections"] if section["route"] == "R1"
    ]
    assert ["S08", "S09", "S10", "S11"] == [
        section["id"] for section in data["sections"] if section["route"] == "R2"
    ]
    for section in data["sections"]:
        route_points = routes[section["route"]]["points"]
        assert 0 <= section["s"] <= horizontal_length(route_points) + 1e-6
        expected = point_at_chainage(route_points, section["s"])
        assert section["pos"] == pytest.approx(expected, abs=0.003)
        assert section["width"] > 0 and section["height"] > 0

    # 主支巷极值不同，便于验证查询只在当前路线范围内计算。
    main_sections = [section for section in data["sections"] if section["route"] == "R1"]
    branch_sections = [section for section in data["sections"] if section["route"] == "R2"]
    assert min(main_sections, key=lambda item: item["width"])["id"] == "S05"
    assert min(main_sections, key=lambda item: item["height"])["id"] == "S04"
    assert min(branch_sections, key=lambda item: item["width"])["id"] == "S09"
    assert min(branch_sections, key=lambda item: item["height"])["id"] == "S10"


def test_temperature_points_are_near_portal_with_varied_heights(tmp_path: Path) -> None:
    with mine_client(tmp_path / "temps") as env:
        scene = ok_json(env.client.get("/api/scene"))

    temps = scene["temps"]
    assert len(temps) == 7
    assert len({temp["id"] for temp in temps}) == len(temps)
    assert len({temp["pos"][2] for temp in temps}) >= 5
    assert any(temp["abnormal"] for temp in temps)
    assert any(not temp["abnormal"] for temp in temps)
    px, py, pz = scene["portal"]
    for temp in temps:
        x, y, z = temp["pos"]
        assert math.hypot(x - px, y - py) < 6
        assert abs(z - pz) < 5
        assert temp["temp"] > 0
        assert isinstance(temp["abnormal"], bool)
        assert temp["name"]

    highest = max(temps, key=lambda item: item["temp"])
    assert highest["id"] == "T04"
    assert highest["temp"] == 36.8
    assert [temp["id"] for temp in temps if temp["abnormal"]] == [
        "T01",
        "T03",
        "T04",
        "T07",
    ]


@pytest.mark.parametrize(
    ("question", "expected_targets", "answer_parts", "target"),
    [
        ("Q01", ["portal"], ["井口", "0.00", "北"], None),
        ("Q02", ["R1"], ["主巷", "90.00 米", "水平"], None),
        ("Q03", ["R1"], ["-4.50 米", "下降", "终点"], None),
        ("Q04", ["S05"], ["3.20 米", "S05", "62.00 米"], None),
        ("Q05", ["S04"], ["2.80 米", "S04", "48.00 米"], None),
        ("Q06", ["S01"], ["S01", "4.20 米", "3.60 米"], "S01"),
        ("Q07", ["T04"], ["36.80 ℃", "T04", "拱顶北侧"], None),
        ("Q08", ["T01", "T03", "T04", "T07"], ["4 个", "热异常", "T07"], None),
    ],
)
def test_eight_fixed_questions_return_facts_without_files(
    tmp_path: Path,
    question: str,
    expected_targets: list[str],
    answer_parts: list[str],
    target: str | None,
) -> None:
    with mine_client(tmp_path / "fixed") as env:
        response = post_query(
            env.client,
            mine.QUESTION_TEXT[question],
            target=target,
            question=question,
        )
        data = ok_json(response)
        assert_query_shape(data)
        assert data["files"] == []
        assert data["mode"] == "规则问答"
        assert data["targets"] == expected_targets
        for part in answer_parts:
            assert part in data["answer"]
        assert env.exporter.calls == []


def test_explicit_question_is_normalised_and_wins_over_text(tmp_path: Path) -> None:
    with mine_client(tmp_path / "explicit") as env:
        data = ok_json(
            post_query(env.client, "井口在哪里？", question="q04", target="S01")
        )
        assert data["targets"] == ["S05"]
        assert "3.20 米" in data["answer"]
        assert data["files"] == []


@pytest.mark.parametrize(
    ("text", "expected_targets", "answer_parts", "target"),
    [
        ("麻烦告诉我井口的位置", ["portal"], ["井口", "北"], None),
        ("帮我看看井口", ["portal"], ["井口", "地面拱门"], None),
        ("主巷全长多少米", ["R1"], ["主巷", "90.00 米"], None),
        ("起终点落差是多少", ["R1"], ["-4.50 米", "低 4.50 米"], None),
        ("起终点差多少", ["R1"], ["-4.50 米", "下降"], None),
        ("哪个已测断面宽度最小", ["S05"], ["S05", "3.20 米"], None),
        ("哪个断面净高最小", ["S04"], ["S04", "2.80 米"], None),
        ("这个断面有多宽多高", ["S02"], ["S02", "3.80 米", "3.40 米"], "S02"),
        ("这个断面有多大", ["S02"], ["S02", "3.80 米", "3.40 米"], "S02"),
        ("拱门周边哪个测温点最热", ["T04"], ["T04", "36.80 ℃"], None),
        ("热异常点有几个", ["T01", "T03", "T04", "T07"], ["4 个", "T07"], None),
        (
            "把全部热异常点高亮出来",
            ["T01", "T03", "T04", "T07"],
            ["4 个", "T01"],
            None,
        ),
    ],
)
def test_chinese_free_text_matches_fixed_intents(
    tmp_path: Path,
    text: str,
    expected_targets: list[str],
    answer_parts: list[str],
    target: str | None,
) -> None:
    with mine_client(tmp_path / "free") as env:
        data = ok_json(post_query(env.client, text, target=target))
        assert_query_shape(data)
        assert data["targets"] == expected_targets
        assert data["files"] == []
        for part in answer_parts:
            assert part in data["answer"]
        assert env.exporter.calls == []


def test_route_scope_and_branch_values(tmp_path: Path) -> None:
    with mine_client(tmp_path / "routes") as env:
        length = ok_json(post_query(env.client, "这条巷道有多长？", route="R2"))
        assert length["targets"] == ["R2"]
        assert "24.00 米" in length["answer"]

        length_followup = ok_json(post_query(env.client, "支巷一共有多少米", route="R2"))
        assert length_followup["targets"] == ["R2"]
        assert "24.00 米" in length_followup["answer"]

        delta = ok_json(post_query(env.client, "起终点高差多少？", route="R2"))
        assert delta["targets"] == ["R2"]
        assert "-0.96 米" in delta["answer"]
        assert "低 0.96 米" in delta["answer"]

        narrowest = ok_json(
            post_query(env.client, "哪个已测断面最窄？", route="R2")
        )
        assert narrowest["targets"] == ["S09"]
        assert "3.00 米" in narrowest["answer"]

        lowest = ok_json(
            post_query(env.client, "哪个已测断面净高最小？", route="R2")
        )
        assert lowest["targets"] == ["S10"]
        assert "2.60 米" in lowest["answer"]
        assert env.exporter.calls == []


def test_context_resolves_section_and_location_without_files(tmp_path: Path) -> None:
    with mine_client(tmp_path / "context") as env:
        first = ok_json(post_query(env.client, "哪个已测断面最窄？"))
        assert first["targets"] == ["S05"]

        # 上一问返回 S05，接着说“这个断面”应沿用 S05，而不是重新猜一个编号。
        second = ok_json(post_query(env.client, "这个断面有多宽、多高？"))
        assert second["targets"] == ["S05"]
        assert second["mode"] == "上下文定位"
        assert "3.20 米" in second["answer"] and "3.00 米" in second["answer"]
        assert second["files"] == []

        third = ok_json(post_query(env.client, "帮我在三维里找一下"))
        assert third["targets"] == ["S05"]
        assert third["mode"] == "上下文定位"
        assert "沿用上次查询结果" in third["answer"]
        assert third["files"] == []

        # 显式 target 是新的上下文选择，优先于更早的查询结果。
        fourth = ok_json(post_query(env.client, "这个断面有多宽、多高？", target="S02"))
        assert fourth["targets"] == ["S02"]
        assert fourth["mode"] == "规则问答"
        assert "3.80 米" in fourth["answer"] and "3.40 米" in fourth["answer"]

        fifth = ok_json(post_query(env.client, "定位一下"))
        assert fifth["targets"] == ["S02"]
        assert env.exporter.calls == []


def test_context_location_without_previous_result_asks_for_object(tmp_path: Path) -> None:
    with mine_client(tmp_path / "no-context") as env:
        data = ok_json(post_query(env.client, "帮我在三维里找一下"))
        assert data["targets"] == []
        assert data["files"] == []
        assert data["mode"] == "待补充对象"
        assert "没有可沿用" in data["answer"]
        assert env.exporter.calls == []


def test_context_only_location_keeps_factual_answer_for_followup_report(
    tmp_path: Path,
) -> None:
    with mine_client(tmp_path / "context-report") as env:
        ok_json(post_query(env.client, "哪个已测断面最窄？"))
        ok_json(post_query(env.client, "这个断面有多宽、多高？"))
        located = ok_json(post_query(env.client, "帮我在三维里找一下"))
        assert located["targets"] == ["S05"]

        report = ok_json(post_query(env.client, "根据以上结果写一份简报"))
        assert_query_shape(report)
        assert report["targets"] == ["S05"]
        assert report["mode"] == "上下文报告"
        assert len(report["files"]) == 1
        assert len(env.exporter.calls) == 1
        call = env.exporter.calls[0]
        assert call["kind"] == "report"
        assert call["targets"] == ["S05"]
        assert "S05" in call["answer"]
        assert "3.20 米" in call["answer"]
        assert "已沿用上次查询结果" not in call["answer"]
        assert call["answer"].startswith("S05 断面位于")
        assert "已生成报告" in report["answer"]


@pytest.mark.parametrize(
    "text",
    [
        "查看主巷平面图，最窄断面在哪？",
        "打开热异常分布图，最高温点是谁？",
        "显示主巷报告中的最窄断面",
        "不要生成报告，只告诉我哪个断面最窄",
        "只回答，不要导出地图：主巷有多长？",
        "我想看看主巷已有平面图，最窄断面在哪？",
        "打开主巷平面图看看",
    ],
)
def test_browsing_or_negated_export_language_creates_no_files(
    tmp_path: Path, text: str
) -> None:
    with mine_client(tmp_path / "no-export") as env:
        data = ok_json(post_query(env.client, text))
        assert_query_shape(data)
        assert data["files"] == []
        assert env.exporter.calls == []


def test_explicit_map_export_calls_exporter_and_serves_file(tmp_path: Path) -> None:
    exporter = RecordingExporter()
    workdir = tmp_path / "export-map"
    with mine_client(workdir, exporter=exporter) as env:
        scene = ok_json(env.client.get("/api/scene"))
        data = ok_json(
            post_query(env.client, "帮我画一张主巷最窄断面的位置图，导出 PDF")
        )
        assert_query_shape(data)
        assert data["targets"] == ["S05"]
        assert data["mode"] == "规则制图"
        assert len(data["files"]) == 1
        file_item = data["files"][0]
        assert file_item["name"] == "M02_1_测试成果.txt"
        assert file_item["url"] == "/api/files/" + quote(file_item["name"])
        assert "已生成地图" in data["answer"]

        assert len(exporter.calls) == 1
        call = exporter.calls[0]
        assert call["kind"] == "M02"
        assert call["route"] == "R1"
        assert call["targets"] == ["S05"]
        assert call["scene"] == scene
        assert call["answer"] == data["answer"].split("\n\n已生成地图。", 1)[0]
        assert "S05" in call["answer"] and "3.20 米" in call["answer"]
        assert call["output_dir"] == (workdir / "output").resolve()

        downloaded = env.client.get(file_item["url"])
        assert downloaded.status_code == 200
        assert downloaded.content.decode("utf-8") == call["answer"]


def test_contextual_map_then_report_reuses_previous_targets(tmp_path: Path) -> None:
    exporter = RecordingExporter()
    with mine_client(tmp_path / "context-export", exporter=exporter) as env:
        ok_json(post_query(env.client, "哪个已测断面最窄？"))

        map_data = ok_json(
            post_query(env.client, "把它标在巷道平面图上，导出 PDF")
        )
        assert map_data["targets"] == ["S05"]
        assert map_data["mode"] == "上下文制图"
        assert len(map_data["files"]) == 1
        assert exporter.calls[0]["kind"] == "M02"
        assert exporter.calls[0]["targets"] == ["S05"]

        report_data = ok_json(post_query(env.client, "根据以上结果写一份简报"))
        assert report_data["targets"] == ["S05"]
        assert report_data["mode"] == "上下文报告"
        assert len(report_data["files"]) == 1
        assert exporter.calls[1]["kind"] == "report"
        assert exporter.calls[1]["targets"] == ["S05"]
        assert "3.20 米" in exporter.calls[1]["answer"]
        assert "已生成报告" in report_data["answer"]


def test_standalone_report_map_builds_clearance_overview(tmp_path: Path) -> None:
    exporter = RecordingExporter()
    with mine_client(tmp_path / "report-map", exporter=exporter) as env:
        data = ok_json(post_query(env.client, "出一份带位置图的净空分析报告"))
        assert_query_shape(data)
        assert data["targets"] == ["S05", "S04"]
        assert data["mode"] == "规则图文报告"
        assert len(data["files"]) == 1
        call = exporter.calls[0]
        assert call["kind"] == "report_map"
        assert call["route"] == "R1"
        assert call["targets"] == ["S05", "S04"]
        for text in ("S05", "S04", "3.20 米", "2.80 米"):
            assert text in call["answer"]
        assert "图文报告" in data["answer"]


def test_m01_and_m03_choose_requested_templates(tmp_path: Path) -> None:
    with mine_client(tmp_path / "m01") as env:
        data = ok_json(post_query(env.client, "导出井上下综合平面图"))
        assert data["mode"] == "规则制图"
        assert len(data["files"]) == 1
        assert env.exporter.calls[0]["kind"] == "M01"
        assert {"R1", "S05", "S04"}.issubset(set(env.exporter.calls[0]["targets"]))

    with mine_client(tmp_path / "m03") as env:
        data = ok_json(post_query(env.client, "生成拱门周边热异常分布图"))
        assert data["mode"] == "规则制图"
        assert len(data["files"]) == 1
        call = env.exporter.calls[0]
        assert call["kind"] == "M03"
        assert call["targets"] == ["T01", "T03", "T04", "T07"]
        assert "36.80 ℃" in call["answer"]

        # 页面默认会带上当前选中的测温点；泛化的热异常分布图不能被它缩成单点。
        second = ok_json(
            post_query(env.client, "生成拱门周边热异常分布图", target="T02")
        )
        assert second["targets"] == ["T01", "T03", "T04", "T07"]
        assert env.exporter.calls[1]["targets"] == ["T01", "T03", "T04", "T07"]

    with mine_client(tmp_path / "m03-explicit-target") as env:
        data = ok_json(
            post_query(env.client, "把T02标在热异常分布图上", target="T04")
        )
        assert data["targets"] == ["T02"]
        assert env.exporter.calls[0]["kind"] == "M03"
        assert env.exporter.calls[0]["targets"] == ["T02"]
        assert "28.40 ℃" in env.exporter.calls[0]["answer"]

    with mine_client(tmp_path / "m02-target") as env:
        data = ok_json(post_query(env.client, "把S02标在巷道断面位置图上"))
        assert data["targets"] == ["S02"]
        assert env.exporter.calls[0]["kind"] == "M02"
        assert env.exporter.calls[0]["targets"] == ["S02"]
        assert "3.80 米" in env.exporter.calls[0]["answer"]


def test_standalone_report_uses_factual_answer_as_body(tmp_path: Path) -> None:
    with mine_client(tmp_path / "report") as env:
        data = ok_json(post_query(env.client, "请写一份主巷简报"))
        assert_query_shape(data)
        assert data["mode"] == "规则报告"
        assert len(data["files"]) == 1
        body = env.exporter.calls[0]["answer"]
        assert env.exporter.calls[0]["kind"] == "report"
        # 文档标题、日期、范围和统计表由导出模块统一排版；这里传入实测正文。
        assert body.startswith("主巷（R1）已测水平长度")
        for text in ("主巷", "90.00 米", "-4.50 米", "S05", "T04"):
            assert text in body
        assert "已生成报告" in data["answer"]


def test_exporter_failure_is_generic_chinese_500_without_path(tmp_path: Path) -> None:
    exporter = RecordingExporter(fail=True)
    with mine_client(tmp_path / "exporter-fail", exporter=exporter) as env:
        response = post_query(env.client, "导出主巷最窄断面的位置图")
        assert response.status_code == 500
        payload = response.json()
        assert "制图或报告生成失败" in payload["detail"]
        assert "secret" not in response.text
        assert "C:\\" not in response.text
        assert len(exporter.calls) == 1


def test_missing_exporter_module_returns_chinese_503(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_import = mine.importlib.import_module

    def blocked_import(name: str, *args: Any, **kwargs: Any):
        if name.endswith(".exports"):
            raise ImportError("导出模块不可用")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(mine.importlib, "import_module", blocked_import)
    with mine_client(tmp_path / "no-exporter", exporter=None) as env:
        response = post_query(env.client, "导出主巷最窄断面的位置图")
        assert response.status_code == 503
        assert "制图与报告模块暂不可用" in response.json()["detail"]


def test_request_validation_and_semantic_errors_are_chinese_422(tmp_path: Path) -> None:
    with mine_client(tmp_path / "validation") as env:
        response = post_query(env.client, "井口在哪里？", question="Q09")
        assert response.status_code == 422
        assert "Q01 至 Q08" in response.json()["detail"]

        bad_route = post_query(env.client, "这条巷道有多长？", route="R9")
        assert bad_route.status_code == 422
        assert "不存在" in bad_route.json()["detail"]

        bad_target = post_query(env.client, "这个断面有多宽？", target="S99")
        assert bad_target.status_code == 422
        assert "S99" in bad_target.json()["detail"]

        missing_text = env.client.post("/api/query", json={"route": "R1"})
        assert missing_text.status_code == 422
        assert "缺少必填字段 text" in missing_text.json()["detail"]

        missing_route = env.client.post(
            "/api/query", json={"text": "这条巷道有多长？"}
        )
        assert missing_route.status_code == 422
        assert "route" in missing_route.json()["detail"]

        non_string_text = env.client.post(
            "/api/query", json={"text": 123, "route": "R1"}
        )
        assert non_string_text.status_code == 422
        assert "应为字符串" in non_string_text.json()["detail"]

        assert env.exporter.calls == []


def test_optional_deepseek_intent_handles_phrase_rules_do_not_match(tmp_path: Path) -> None:
    phrase = "巷子里哪一处顶板离底板最近？"
    fake = FakeDeepSeek(
        {"action": "query", "question": "Q05", "target": "", "kind": ""}
    )
    with mine_client(tmp_path / "model-intent", deepseek=fake) as env:
        data = ok_json(post_query(env.client, phrase))
        assert_query_shape(data)
        assert data["mode"] == "DeepSeek模型"
        assert data["targets"] == ["S04"]
        assert "2.80 米" in data["answer"]
        assert data["files"] == []
        assert len(fake.calls) == 1
        assert fake.calls[0]["json_mode"] is True
        assert env.exporter.calls == []

    # 不配置模型时同一句话不会报错，只是回到明确的支持范围说明。
    with mine_client(tmp_path / "model-off") as env:
        data = ok_json(post_query(env.client, phrase))
        assert data["mode"] == "未匹配"
        assert data["targets"] == []
        assert data["files"] == []
        assert "支持" in data["answer"]
        assert env.exporter.calls == []


def test_optional_deepseek_writes_safe_report_body(tmp_path: Path) -> None:
    fake = FakeDeepSeek(
        {"action": "report", "question": "", "target": "", "kind": "report"},
        echo_report=True,
    )
    with mine_client(tmp_path / "model-report", deepseek=fake) as env:
        first = ok_json(post_query(env.client, "哪个已测断面最窄？"))
        assert first["targets"] == ["S05"]
        data = ok_json(post_query(env.client, "根据以上结果写一份简报"))
        assert_query_shape(data)
        assert data["mode"] == "DeepSeek模型报告"
        assert len(data["files"]) == 1
        assert len(env.exporter.calls) == 1
        body = env.exporter.calls[0]["answer"]
        assert body.startswith("模型整理：")
        for label in ("观测日期", "分析范围", "报告主题", "路线统计"):
            assert label in body
        assert "S05" in body and "3.20 米" in body
        assert "东 " not in body and "北 " not in body and "高 3.45 米" not in body
        assert "已生成报告" in data["answer"]
        assert [call["json_mode"] for call in fake.calls] == [True, False]


def test_deepseek_report_with_invented_number_falls_back_to_template(
    tmp_path: Path,
) -> None:
    fake = FakeDeepSeek(
        {"action": "report", "question": "", "target": "", "kind": "report"},
        echo_report=True,
        report_suffix="\n预计增加 99.99 米。",
    )
    with mine_client(tmp_path / "model-unsafe", deepseek=fake) as env:
        ok_json(post_query(env.client, "哪个已测断面最窄？"))
        data = ok_json(post_query(env.client, "根据以上结果写一份简报"))
        assert len(data["files"]) == 1
        body = env.exporter.calls[0]["answer"]
        assert "99.99" not in body
        assert "99.99" not in data["answer"]
        assert not body.startswith("模型整理：")
        assert body.startswith("主巷（R1）已测断面中")
        assert "S05" in body and "3.20 米" in body


def test_deepseek_failure_does_not_break_queries_or_exports(tmp_path: Path) -> None:
    fake = FakeDeepSeek({"action": "unknown"}, fail=True)
    exporter = RecordingExporter()
    with mine_client(tmp_path / "model-fail", exporter=exporter, deepseek=fake) as env:
        fallback = ok_json(post_query(env.client, "巷子里哪一处顶板离底板最近？"))
        assert fallback["mode"] == "未匹配"
        assert fallback["targets"] == []
        assert fallback["files"] == []

        exported = ok_json(post_query(env.client, "帮我画一张主巷最窄断面的位置图"))
        assert exported["mode"] == "规则制图"
        assert exported["targets"] == ["S05"]
        assert len(exported["files"]) == 1
        assert exporter.calls[0]["kind"] == "M02"
        # 第二句话已明确是 M02 位置图，规则足够确定，无需再请求模型。
        assert len(fake.calls) == 1


def test_no_deepseek_key_keeps_rules_offline_and_marks_modes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_MODEL", raising=False)
    client = DeepSeekClient.from_env()
    assert client.enabled is False
    assert client.model == "deepseek-flash" == DEFAULT_DEEPSEEK_MODEL

    def forbidden_async_client(*args: Any, **kwargs: Any):
        raise AssertionError("没有密钥时不应创建联网客户端")

    monkeypatch.setattr(httpx, "AsyncClient", forbidden_async_client)
    with mine_client(tmp_path / "offline-no-key", deepseek=client) as env:
        unmatched = ok_json(post_query(env.client, "巷子里哪一处顶板离底板最近？"))
        assert unmatched["mode"] == "未匹配"
        assert unmatched["targets"] == []
        assert unmatched["files"] == []

        exported = ok_json(post_query(env.client, "帮我画一张主巷最窄断面的位置图"))
        assert exported["mode"] == "规则制图"
        assert exported["targets"] == ["S05"]
        assert len(exported["files"]) == 1
        assert env.exporter.calls[0]["kind"] == "M02"


def test_deepseek_env_configuration_uses_flash_id_and_hides_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-env-secret")
    monkeypatch.delenv("DEEPSEEK_MODEL", raising=False)
    configured = DeepSeekClient.from_env()
    assert configured.enabled is True
    assert configured.model == "deepseek-flash" == DEFAULT_DEEPSEEK_MODEL
    assert "sk-env-secret" not in repr(configured)

    monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-flash-custom")
    assert DeepSeekClient.from_env().model == "deepseek-flash-custom"

    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_MODEL", raising=False)
    disabled = DeepSeekClient.from_env()
    assert disabled.enabled is False
    assert disabled.model == "deepseek-flash"


def test_deepseek_json_intent_request_shape_uses_mock_transport(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    phrase = "巷子里哪一处顶板离底板最近？"
    key = "sk-intent-secret-never-log"
    handler = MockDeepSeekTransport(
        [
            deepseek_completion(
                json.dumps(
                    {"action": "query", "question": "Q05", "target": "", "kind": ""},
                    ensure_ascii=False,
                )
            )
        ]
    )
    client = DeepSeekClient(
        api_key=key,
        transport=httpx.MockTransport(handler),
    )
    caplog.set_level(logging.DEBUG)
    with mine_client(tmp_path / "mock-intent", deepseek=client) as env:
        data = ok_json(post_query(env.client, phrase))
        assert data["mode"] == "DeepSeek模型"
        assert data["targets"] == ["S04"]
        assert "2.80 米" in data["answer"]
        assert data["files"] == []
        assert env.exporter.calls == []

    assert len(handler.requests) == 1
    request = handler.requests[0]
    assert request.method == "POST"
    assert str(request.url) == "https://api.deepseek.com/chat/completions"
    assert str(request.url) == DEEPSEEK_API_URL
    assert request.headers["authorization"] == f"Bearer {key}"
    payload = handler.payloads()[0]
    assert payload["model"] == "deepseek-flash"
    assert payload["stream"] is False
    assert payload["temperature"] == 0.0
    assert payload["max_tokens"] == 180
    assert payload["response_format"] == {"type": "json_object"}
    assert payload["thinking"] == {"type": "disabled"}
    assert set(payload) == {
        "model",
        "messages",
        "stream",
        "temperature",
        "max_tokens",
        "response_format",
        "thinking",
    }
    assert [message["role"] for message in payload["messages"]] == ["system", "user"]
    assert "JSON" in payload["messages"][0]["content"]
    assert phrase in payload["messages"][1]["content"]
    assert key not in request.content.decode("utf-8")
    assert key not in caplog.text


def test_deepseek_report_request_is_sanitized_and_uses_json_intent(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    key = "sk-report-secret-never-log"
    narrative = (
        "根据本期统计摘要，主巷已测水平长度为 90.00 米，起终点高差为 -4.50 米；"
        "最小净宽为 3.20 米，涉及 S05，最小净高为 2.80 米，涉及 S04。"
        "拱门周边共有 4 个热异常点，最高温度为 36.80 ℃，对应 T04。"
        "以上结论仅适用于本期已测范围。"
    )
    handler = MockDeepSeekTransport(
        [
            deepseek_completion(
                json.dumps(
                    {"action": "report", "question": "", "target": "", "kind": "report"},
                    ensure_ascii=False,
                )
            ),
            deepseek_completion(narrative),
        ]
    )
    client = DeepSeekClient(
        api_key=key,
        transport=httpx.MockTransport(handler),
    )
    caplog.set_level(logging.DEBUG)
    with mine_client(tmp_path / "mock-report", deepseek=client) as env:
        first = ok_json(post_query(env.client, "拱门周边哪个测温点温度最高？"))
        assert first["targets"] == ["T04"]
        # Q07 的规则答案自带测温坐标；这一步不应触发任何模型请求。
        assert handler.requests == []

        data = ok_json(post_query(env.client, "根据以上结果写一份简报"))
        assert data["mode"] == "DeepSeek模型报告"
        assert data["targets"] == ["T04"]
        assert len(data["files"]) == 1
        assert len(env.exporter.calls) == 1
        call = env.exporter.calls[0]
        assert call["kind"] == "report"
        assert call["targets"] == ["T04"]
        assert call["answer"] == narrative
        assert "东 0.40 米" not in call["answer"]
        assert "已生成报告" in data["answer"]

    assert len(handler.requests) == 2
    intent_payload, report_payload = handler.payloads()
    assert intent_payload["response_format"] == {"type": "json_object"}
    assert intent_payload["thinking"] == {"type": "disabled"}
    assert "response_format" not in report_payload
    assert report_payload["model"] == "deepseek-flash"
    assert report_payload["thinking"] == {"type": "disabled"}
    assert set(report_payload) == {
        "model",
        "messages",
        "stream",
        "temperature",
        "max_tokens",
        "thinking",
    }
    assert [message["role"] for message in report_payload["messages"]] == [
        "system",
        "user",
    ]
    report_user = report_payload["messages"][-1]["content"]
    # 报告模型只拿到统计摘要：不含测温坐标、整库断面编号或场景对象。
    for forbidden in ("东 0.40 米", "北 3.20 米", "高 3.45 米", '"pos"', "S01", "T01"):
        assert forbidden not in report_user
    assert "T04" in report_user
    assert "拱顶北侧" in report_user
    assert "36.80" in report_user
    assert "东 0.40 米" not in json.dumps(intent_payload["messages"], ensure_ascii=False)
    for request in handler.requests:
        assert key not in request.content.decode("utf-8")
    assert key not in caplog.text


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(401, json={"error": {"message": "invalid credential"}}),
        httpx.Response(500, json={"error": {"message": "upstream failed"}}),
        httpx.Response(
            200,
            content=b"not-json",
            headers={"content-type": "application/json"},
        ),
        httpx.ConnectTimeout("mock network timeout"),
    ],
    ids=["http-401", "http-500", "invalid-json", "connect-timeout"],
)
def test_deepseek_errors_fall_back_to_offline_rules(
    tmp_path: Path,
    reply: httpx.Response | Exception,
    caplog: pytest.LogCaptureFixture,
) -> None:
    key = "sk-error-secret-never-log"
    handler = MockDeepSeekTransport([reply])
    client = DeepSeekClient(api_key=key, transport=httpx.MockTransport(handler))
    caplog.set_level(logging.DEBUG)
    with mine_client(tmp_path / "mock-error", deepseek=client) as env:
        data = ok_json(post_query(env.client, "巷子里哪一处顶板离底板最近？"))
        assert data["mode"] == "未匹配"
        assert data["targets"] == []
        assert data["files"] == []
        assert "DeepSeek" not in data["mode"]

    assert len(handler.requests) == 1
    assert key not in handler.requests[0].content.decode("utf-8")
    assert key not in caplog.text
    assert "DeepSeek" in caplog.text  # 失败日志只记录错误类型，便于排查且不泄露密钥。


def test_deepseek_http_error_still_allows_rule_map_fallback(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    key = "sk-fallback-secret-never-log"
    handler = MockDeepSeekTransport(
        [httpx.Response(503, json={"error": {"message": "temporarily unavailable"}})]
    )
    client = DeepSeekClient(api_key=key, transport=httpx.MockTransport(handler))
    caplog.set_level(logging.DEBUG)
    with mine_client(tmp_path / "mock-export-fallback", deepseek=client) as env:
        data = ok_json(post_query(env.client, "帮我画一张图"))
        assert data["mode"] == "规则制图"
        assert data["files"] and len(data["files"]) == 1
        assert env.exporter.calls[0]["kind"] == "M01"
        assert "R1" in env.exporter.calls[0]["targets"]

    assert len(handler.requests) == 1
    assert key not in handler.requests[0].content.decode("utf-8")
    assert key not in caplog.text


def test_sqlite_reopen_is_idempotent(tmp_path: Path) -> None:
    workdir = tmp_path / "reopen"
    with mine_client(workdir) as env:
        first_scene = ok_json(env.client.get("/api/scene"))
    assert (workdir / "mine.db").is_file()

    with mine_client(workdir) as env:
        second_scene = ok_json(env.client.get("/api/scene"))
    assert second_scene == first_scene
    assert len(second_scene["routes"]) == 2
    assert len(second_scene["sections"]) == 11
    assert len(second_scene["temps"]) == 7


def test_web_dist_is_mounted_at_root_and_api_stays_available(tmp_path: Path) -> None:
    workdir = tmp_path / "static"
    dist = workdir / "dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text(
        "<!doctype html><html lang=\"zh-CN\"><body>模拟矿井前端占位页</body></html>",
        encoding="utf-8",
    )
    with mine_client(workdir, web_dist=dist) as env:
        page = env.client.get("/")
        assert page.status_code == 200
        assert "模拟矿井前端占位页" in page.text
        assert env.client.get("/api/scene").status_code == 200
        assert env.client.get("/没有这个页面.html").status_code == 404


def test_missing_web_dist_has_chinese_placeholder(tmp_path: Path) -> None:
    with mine_client(tmp_path / "no-web") as env:
        page = env.client.get("/")
        assert page.status_code == 503
        assert "前端尚未构建" in page.json()["message"]
