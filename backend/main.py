"""模拟矿井首版后端。

数据全部写入 SQLite（默认 backend/mine.db），坐标采用局部米制：
X 向东、Y 向北、Z 向上。主巷由井口向 +Y 进入，水平里程按中线在
水平面的投影累计。只有用户明确要求制图、导出或撰写报告时，才会调用
backend.exports.export_files 生成文件。

可选网络模型：设置后端环境变量 DEEPSEEK_API_KEY 后，规则无法识别的
自由问句可交给 DeepSeek 官方 API 判断意图，报告正文也可由模型起草；
模型名由 DEEPSEEK_MODEL 配置，默认 deepseek-flash。未配置密钥或调用
失败时自动回退到离线规则与固定模板，不发起任何联网请求。
"""

from __future__ import annotations

import importlib
import json
import logging
import math
import os
import re
import sqlite3
import threading
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from urllib.parse import quote, unquote, urlparse

import httpx
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from starlette.concurrency import run_in_threadpool

logger = logging.getLogger("mine_platform")

BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_DIR = BACKEND_DIR.parent
DEFAULT_DB_NAME = "mine.db"
DEFAULT_OUTPUT_NAME = "output"
DEFAULT_WEB_DIST = PROJECT_DIR / "web" / "dist"

DEMO = True
EPOCH = "2026-12-01"
SEED_VERSION = "1"

QUESTION_IDS: tuple[str, ...] = tuple(f"Q{i:02d}" for i in range(1, 9))
QUESTION_TEXT: dict[str, str] = {
    "Q01": "井口在哪里？",
    "Q02": "这条巷道有多长？",
    "Q03": "巷道起终点高差多少？",
    "Q04": "哪个已测断面最窄？",
    "Q05": "哪个已测断面净高最小？",
    "Q06": "这个断面有多宽、多高？",
    "Q07": "拱门周边哪个测温点温度最高？",
    "Q08": "有几个热异常点？",
}
MAP_KINDS: frozenset[str] = frozenset({"M01", "M02", "M03"})
REPORT_KINDS: frozenset[str] = frozenset({"report", "report_map"})
EXPORT_KINDS: frozenset[str] = MAP_KINDS | REPORT_KINDS

MODE_RULE = "规则问答"
MODE_MODEL = "DeepSeek模型"
MODE_CONTEXT = "上下文定位"
MODE_NEED_TARGET = "待补充对象"
MODE_UNKNOWN_OBJECT = "未找到对象"
MODE_UNMATCHED = "未匹配"


# ---------------------------------------------------------------------------
# 演示数据：主巷约 90 米、弯曲下降；支巷从主巷 48 米处分出
# ---------------------------------------------------------------------------

# 每段水平长度均为 6 米；航向角从 +Y 起顺时针为正。
MAIN_HEADINGS = (0, 0, 6, 18, 30, 38, 32, 20, 6, -8, -20, -26, -26, -16, 0)
# 支巷从主巷 48 米处出发，每段水平长度 4 米，总水平长度 24 米。
BRANCH_HEADINGS = (78, 90, 98, 105, 96, 72)

# id, route, s(水平里程), width(净宽), height(净高)
SECTION_SEED: tuple[tuple[str, str, float, float, float], ...] = (
    ("S01", "R1", 10.0, 4.2, 3.6),
    ("S02", "R1", 22.0, 3.8, 3.4),
    ("S03", "R1", 35.0, 3.5, 3.1),
    ("S04", "R1", 48.0, 4.0, 2.8),
    ("S05", "R1", 62.0, 3.2, 3.0),
    ("S06", "R1", 77.0, 3.9, 3.3),
    ("S07", "R1", 88.0, 4.4, 3.2),
    ("S08", "R2", 5.0, 3.6, 3.2),
    ("S09", "R2", 11.0, 3.0, 3.4),
    ("S10", "R2", 17.0, 3.4, 2.6),
    ("S11", "R2", 22.0, 3.8, 3.0),
)

# 井口地面拱门近旁的测温点，温度与高程均不同，其中 4 个标记为热异常。
# id, 部位, 温度(℃), 是否异常, pos
TEMP_SEED: tuple[tuple[str, str, float, bool, tuple[float, float, float]], ...] = (
    ("T01", "拱顶", 33.0, True, (-1.2, 1.4, 3.35)),
    ("T02", "左拱肩", 28.4, False, (-2.1, 0.9, 2.65)),
    ("T03", "右拱肩", 30.6, True, (2.0, 1.1, 2.65)),
    ("T04", "拱顶北侧", 36.8, True, (0.4, 3.2, 3.45)),
    ("T05", "左墙脚", 26.2, False, (-2.35, 1.0, 0.55)),
    ("T06", "右墙脚外地坪", 24.9, False, (2.8, 2.2, 0.08)),
    ("T07", "右墙脚", 31.3, True, (2.35, 2.8, 0.7)),
)


def _round_coord(value: float) -> float:
    rounded = round(float(value), 3)
    return 0.0 if rounded == 0 else rounded


def _build_main_points() -> list[list[float]]:
    points: list[list[float]] = [[0.0, 0.0, 0.0]]
    for index, heading in enumerate(MAIN_HEADINGS):
        s = (index + 1) * 6.0
        angle = math.radians(heading)
        previous = points[-1]
        z = -0.05 * s - 0.6 * math.sin(math.pi * s / 90.0)
        points.append(
            [
                _round_coord(previous[0] + 6.0 * math.sin(angle)),
                _round_coord(previous[1] + 6.0 * math.cos(angle)),
                _round_coord(z),
            ]
        )
    return points


def _build_branch_points(start: list[float]) -> list[list[float]]:
    points: list[list[float]] = [list(start)]
    start_z = start[2]
    for index, heading in enumerate(BRANCH_HEADINGS):
        s = (index + 1) * 4.0
        angle = math.radians(heading)
        previous = points[-1]
        z = start_z - 0.04 * s - 0.08 * math.sin(math.pi * s / 24.0)
        points.append(
            [
                _round_coord(previous[0] + 4.0 * math.sin(angle)),
                _round_coord(previous[1] + 4.0 * math.cos(angle)),
                _round_coord(z),
            ]
        )
    return points


def _horizontal_length(points: list[list[float]]) -> float:
    total = 0.0
    for first, second in zip(points, points[1:]):
        total += math.hypot(second[0] - first[0], second[1] - first[1])
    return total


def _point_at_chainage(points: list[list[float]], s: float) -> list[float]:
    """按水平里程在三维中线上内插。"""

    if not points:
        return [0.0, 0.0, 0.0]
    if s <= 0:
        return list(points[0])
    consumed = 0.0
    for index, (start, end) in enumerate(zip(points, points[1:])):
        dx = end[0] - start[0]
        dy = end[1] - start[1]
        dz = end[2] - start[2]
        length = math.hypot(dx, dy)
        is_last = index == len(points) - 2
        if length > 1e-12 and (s <= consumed + length + 1e-9 or is_last):
            t = min(1.0, max(0.0, (s - consumed) / length))
            return [
                _round_coord(start[0] + dx * t),
                _round_coord(start[1] + dy * t),
                _round_coord(start[2] + dz * t),
            ]
        consumed += length
    return list(points[-1])


def _sample_route_points() -> dict[str, list[list[float]]]:
    main_points = _build_main_points()
    # 主巷 48 米处正好是第 8 个点（每隔 6 米一个点）。
    branch_start = main_points[8]
    return {"R1": main_points, "R2": _build_branch_points(branch_start)}


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS routes (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    sort_index INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS route_points (
    route_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    x REAL NOT NULL,
    y REAL NOT NULL,
    z REAL NOT NULL,
    PRIMARY KEY (route_id, seq),
    FOREIGN KEY (route_id) REFERENCES routes(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS sections (
    id TEXT PRIMARY KEY,
    route_id TEXT NOT NULL,
    s REAL NOT NULL,
    width REAL NOT NULL,
    height REAL NOT NULL,
    pos_x REAL NOT NULL,
    pos_y REAL NOT NULL,
    pos_z REAL NOT NULL,
    sort_index INTEGER NOT NULL,
    FOREIGN KEY (route_id) REFERENCES routes(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS temperatures (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    temp REAL NOT NULL,
    abnormal INTEGER NOT NULL,
    pos_x REAL NOT NULL,
    pos_y REAL NOT NULL,
    pos_z REAL NOT NULL,
    sort_index INTEGER NOT NULL
);
"""


class MineDatabase:
    """SQLite 演示库，首次访问时建表并写入可复现的占位数据。"""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._ready = False
        self._lock = threading.Lock()

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(str(self.path), timeout=10.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def ensure_ready(self) -> None:
        if self._ready:
            return
        with self._lock:
            if self._ready:
                return
            with self._connection() as connection:
                connection.executescript(SCHEMA_SQL)
                version_row = connection.execute(
                    "SELECT value FROM meta WHERE key = 'seed_version'"
                ).fetchone()
                if version_row is not None and version_row["value"] == SEED_VERSION:
                    self._ready = True
                    return
                # 旧演示版本升级或空库：只重置本模块自己的表。
                with connection:
                    connection.execute("DELETE FROM sections")
                    connection.execute("DELETE FROM temperatures")
                    connection.execute("DELETE FROM route_points")
                    connection.execute("DELETE FROM routes")
                    self._seed(connection)
                self._ready = True

    def _seed(self, connection: sqlite3.Connection) -> None:
        points_by_route = _sample_route_points()
        routes = (("R1", "主巷", 1), ("R2", "支巷", 2))
        connection.execute("DELETE FROM meta WHERE key IN ('epoch', 'portal', 'demo', 'seed_version')")
        for key, value in (
            ("epoch", EPOCH),
            ("portal", json.dumps([0, 0, 0], ensure_ascii=False)),
            ("demo", "true" if DEMO else "false"),
            ("seed_version", SEED_VERSION),
        ):
            connection.execute("INSERT INTO meta(key, value) VALUES (?, ?)", (key, value))

        for route_id, name, sort_index in routes:
            connection.execute(
                "INSERT INTO routes(id, name, sort_index) VALUES (?, ?, ?)",
                (route_id, name, sort_index),
            )
            for seq, point in enumerate(points_by_route[route_id]):
                connection.execute(
                    "INSERT INTO route_points(route_id, seq, x, y, z) VALUES (?, ?, ?, ?, ?)",
                    (route_id, seq, point[0], point[1], point[2]),
                )

        for sort_index, (section_id, route_id, s, width, height) in enumerate(SECTION_SEED, start=1):
            pos = _point_at_chainage(points_by_route[route_id], s)
            connection.execute(
                """
                INSERT INTO sections(
                    id, route_id, s, width, height, pos_x, pos_y, pos_z, sort_index
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (section_id, route_id, s, width, height, pos[0], pos[1], pos[2], sort_index),
            )

        for sort_index, (temp_id, name, temp, abnormal, pos) in enumerate(TEMP_SEED, start=1):
            connection.execute(
                """
                INSERT INTO temperatures(
                    id, name, temp, abnormal, pos_x, pos_y, pos_z, sort_index
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (temp_id, name, temp, int(abnormal), pos[0], pos[1], pos[2], sort_index),
            )

    def scene(self) -> dict[str, Any]:
        self.ensure_ready()
        with self._connection() as connection:
            meta = {
                row["key"]: row["value"]
                for row in connection.execute("SELECT key, value FROM meta").fetchall()
            }
            routes: list[dict[str, Any]] = []
            for row in connection.execute(
                "SELECT id, name FROM routes ORDER BY sort_index, id"
            ).fetchall():
                points = [
                    [float(point["x"]), float(point["y"]), float(point["z"])]
                    for point in connection.execute(
                        "SELECT x, y, z FROM route_points WHERE route_id = ? ORDER BY seq",
                        (row["id"],),
                    ).fetchall()
                ]
                routes.append({"id": row["id"], "name": row["name"], "points": points})

            sections = [
                {
                    "id": row["id"],
                    "route": row["route_id"],
                    "s": float(row["s"]),
                    "width": float(row["width"]),
                    "height": float(row["height"]),
                    "pos": [float(row["pos_x"]), float(row["pos_y"]), float(row["pos_z"])],
                }
                for row in connection.execute(
                    "SELECT * FROM sections ORDER BY sort_index, id"
                ).fetchall()
            ]
            temps = [
                {
                    "id": row["id"],
                    "name": row["name"],
                    "temp": float(row["temp"]),
                    "abnormal": bool(row["abnormal"]),
                    "pos": [float(row["pos_x"]), float(row["pos_y"]), float(row["pos_z"])],
                }
                for row in connection.execute(
                    "SELECT * FROM temperatures ORDER BY sort_index, id"
                ).fetchall()
            ]

        return {
            "demo": meta.get("demo", "true") == "true",
            "epoch": meta.get("epoch", EPOCH),
            "portal": json.loads(meta.get("portal", "[0, 0, 0]")),
            "routes": routes,
            "sections": sections,
            "temps": temps,
        }


# ---------------------------------------------------------------------------
# 请求模型
# ---------------------------------------------------------------------------


class QueryRequest(BaseModel):
    text: str = Field(..., max_length=4000, description="中文问题、定位要求或制图/报告要求")
    route: str = Field(..., min_length=1, max_length=16, description="当前路线编号，如 R1")
    target: str | None = Field(default=None, max_length=32, description="当前选中对象编号，如 S01、T04")
    question: Literal["Q01", "Q02", "Q03", "Q04", "Q05", "Q06", "Q07", "Q08"] | None = Field(
        default=None, description="固定问题编号；省略时按中文自由匹配"
    )

    @field_validator("text", mode="before")
    @classmethod
    def _normalise_text(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip()
        return value

    @field_validator("route", "question", mode="before")
    @classmethod
    def _upper_fields(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().upper()
        return value

    @field_validator("target", mode="before")
    @classmethod
    def _normalise_target(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return None
            if stripped.lower() in {"portal", "井口", "入口", "拱门", "地面拱门"}:
                return "portal"
            return stripped.upper()
        return value


# ---------------------------------------------------------------------------
# 查询上下文、回答对象
# ---------------------------------------------------------------------------


@dataclass
class QueryContext:
    route: str
    question: str | None
    targets: list[str]
    text: str
    answer: str
    topic: str


class ContextStore:
    """单机演示用的轻量会话上下文，按当前路线记住最近一次有效结果。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_route: dict[str, QueryContext] = {}

    def remember(self, context: QueryContext) -> None:
        with self._lock:
            self._by_route[context.route] = replace(context, targets=list(context.targets))

    def get(self, route: str) -> QueryContext | None:
        with self._lock:
            context = self._by_route.get(route)
            if context is None:
                return None
            return replace(context, targets=list(context.targets))


@dataclass
class QAResult:
    answer: str
    targets: list[str]
    question: str | None = None
    mode: str = MODE_RULE
    complete: bool = True
    topic: str = "综合观测"
    persist: bool = True


# ---------------------------------------------------------------------------
# 场景读取辅助
# ---------------------------------------------------------------------------


def _dedupe(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))


def _route_by_id(scene: dict[str, Any], route_id: str) -> dict[str, Any] | None:
    return next((route for route in scene["routes"] if route["id"] == route_id), None)


def _section_by_id(scene: dict[str, Any], section_id: str | None) -> dict[str, Any] | None:
    if not section_id:
        return None
    return next((section for section in scene["sections"] if section["id"] == section_id), None)


def _temp_by_id(scene: dict[str, Any], temp_id: str | None) -> dict[str, Any] | None:
    if not temp_id:
        return None
    return next((temp for temp in scene["temps"] if temp["id"] == temp_id), None)


def _scene_ids(scene: dict[str, Any]) -> set[str]:
    ids = {"portal"}
    ids.update(route["id"] for route in scene["routes"])
    ids.update(section["id"] for section in scene["sections"])
    ids.update(temp["id"] for temp in scene["temps"])
    return ids


def _target_kind(scene: dict[str, Any], target_id: str | None) -> str | None:
    if not target_id:
        return None
    if target_id == "portal":
        return "portal"
    if any(route["id"] == target_id for route in scene["routes"]):
        return "route"
    if any(section["id"] == target_id for section in scene["sections"]):
        return "section"
    if any(temp["id"] == target_id for temp in scene["temps"]):
        return "temp"
    return None


def _sections_of(scene: dict[str, Any], route_id: str) -> list[dict[str, Any]]:
    return sorted(
        (section for section in scene["sections"] if section["route"] == route_id),
        key=lambda section: (section["s"], section["id"]),
    )


def _format_number(value: float, digits: int = 2) -> str:
    return f"{value:.{digits}f}"


def _join_answers(*answers: str) -> str:
    return " ".join(answer.strip() for answer in answers if answer.strip())


# ---------------------------------------------------------------------------
# 八个固定问题及扩展的定位说明
# ---------------------------------------------------------------------------


def _answer_q01(scene: dict[str, Any]) -> QAResult:
    x, y, z = scene["portal"]
    return QAResult(
        answer=(
            f"井口位于地面拱门处，局部坐标为（东 {_format_number(x)} 米、"
            f"北 {_format_number(y)} 米、高 {_format_number(z)} 米）。"
            "从井口沿北向进入主巷。"
        ),
        targets=["portal"],
        question="Q01",
        topic="井口定位",
    )


def _answer_q02(scene: dict[str, Any], route_id: str) -> QAResult:
    route = _route_by_id(scene, route_id)
    if route is None or len(route["points"]) < 2:
        return QAResult("暂无有效中线数据。", [], "Q02", complete=False, topic="巷道概况")
    length = _horizontal_length(route["points"])
    return QAResult(
        answer=(
            f"{route['name']}（{route['id']}）已测水平长度为 {_format_number(length)} 米"
            "（按巷道中线各相邻点的水平投影累计）。"
        ),
        targets=[route_id],
        question="Q02",
        topic="巷道概况",
    )


def _answer_q03(scene: dict[str, Any], route_id: str) -> QAResult:
    route = _route_by_id(scene, route_id)
    if route is None or len(route["points"]) < 2:
        return QAResult("暂无有效起终点高程数据。", [], "Q03", complete=False, topic="巷道概况")
    start_z = route["points"][0][2]
    end_z = route["points"][-1][2]
    delta = end_z - start_z
    if delta < -1e-9:
        trend = f"终点比起始点低 {_format_number(abs(delta))} 米，路线整体下降"
    elif delta > 1e-9:
        trend = f"终点比起始点高 {_format_number(delta)} 米，路线整体上升"
    else:
        trend = "起终点高程相同"
    return QAResult(
        answer=(
            f"{route['name']}（{route['id']}）终点高程减起点高程为 {_format_number(delta)} 米；"
            f"起点高程 {_format_number(start_z)} 米，终点高程 {_format_number(end_z)} 米，{trend}。"
        ),
        targets=[route_id],
        question="Q03",
        topic="巷道概况",
    )


def _extreme_sections(
    scene: dict[str, Any],
    route_id: str,
    question: str,
    field: str,
    label: str,
) -> QAResult:
    route = _route_by_id(scene, route_id)
    route_name = route["name"] if route else route_id
    sections = _sections_of(scene, route_id)
    valid = [
        section
        for section in sections
        if section.get(field) is not None and float(section[field]) > 0
    ]
    if not sections:
        return QAResult("暂无已测断面数据。", [], question, complete=False, topic="净空分析")
    if not valid:
        return QAResult(f"暂无有效{label}数据。", [], question, complete=False, topic="净空分析")
    extreme = min(float(section[field]) for section in valid)
    tied = [
        section
        for section in valid
        if math.isclose(float(section[field]), extreme, rel_tol=1e-9, abs_tol=1e-9)
    ]
    details = "、".join(
        f"{section['id']}（里程 {_format_number(section['s'])} 米）" for section in tied
    )
    return QAResult(
        answer=(
            f"{route_name}（{route_id}）已测断面中，最小{label}为 {_format_number(extreme)} 米，"
            f"共 {len(tied)} 个并列断面：{details}。"
        ),
        targets=[section["id"] for section in tied],
        question=question,
        topic="净空分析",
    )


def _answer_q06(
    scene: dict[str, Any],
    route_id: str,
    target_id: str | None,
    context: QueryContext | None,
) -> QAResult:
    section = _section_by_id(scene, target_id) if target_id else None
    used_context = False
    if target_id and section is None:
        return QAResult(
            answer=f"所选对象 {target_id} 不是已测断面，请指定一个断面编号（例如 S01）。",
            targets=[],
            question="Q06",
            mode=MODE_NEED_TARGET,
            complete=False,
            topic="净空分析",
        )
    if section is None:
        candidates: list[str] = []
        if context is not None:
            candidates = [
                item_id for item_id in context.targets if _section_by_id(scene, item_id) is not None
            ]
        if len(candidates) == 1:
            section = _section_by_id(scene, candidates[0])
            used_context = True
        elif len(candidates) > 1:
            listed = "、".join(candidates)
            return QAResult(
                answer=f"上次结果包含多个断面（{listed}），请指定要查询的断面编号。",
                targets=[],
                question="Q06",
                mode=MODE_NEED_TARGET,
                complete=False,
                topic="净空分析",
            )
        else:
            return QAResult(
                answer="请先选择或指定一个断面编号（例如 S01），我再查询它的净宽和净高。",
                targets=[],
                question="Q06",
                mode=MODE_NEED_TARGET,
                complete=False,
                topic="净空分析",
            )

    if section is None:  # pragma: no cover - 防御性分支，正常路径不会到达
        return QAResult("暂无该断面数据。", [], "Q06", complete=False, topic="净空分析")
    width = section.get("width")
    height = section.get("height")
    route = _route_by_id(scene, section["route"])
    route_name = route["name"] if route else section["route"]
    if width is None and height is None:
        return QAResult(
            answer=f"{section['id']} 断面暂无净宽和净高数据。",
            targets=[],
            question="Q06",
            complete=False,
            topic="净空分析",
        )
    width_text = f"{_format_number(float(width))} 米" if width is not None else "暂无数据"
    height_text = f"{_format_number(float(height))} 米" if height is not None else "暂无数据"
    return QAResult(
        answer=(
            f"{section['id']} 断面位于{route_name}（{section['route']}）"
            f"里程 {_format_number(float(section['s']))} 米处，净宽 {width_text}，净高 {height_text}。"
        ),
        targets=[section["id"]],
        question="Q06",
        mode=MODE_CONTEXT if used_context else MODE_RULE,
        topic="净空分析",
    )


def _answer_q07(scene: dict[str, Any]) -> QAResult:
    temps = scene["temps"]
    if not temps:
        return QAResult("暂无测温数据。", [], "Q07", complete=False, topic="热异常监测")
    highest = max(float(temp["temp"]) for temp in temps)
    tied = [
        temp
        for temp in temps
        if math.isclose(float(temp["temp"]), highest, rel_tol=1e-9, abs_tol=1e-9)
    ]
    details = "、".join(
        (
            f"{temp['id']}（{temp['name']}，东 {_format_number(temp['pos'][0])} 米、"
            f"北 {_format_number(temp['pos'][1])} 米、高 {_format_number(temp['pos'][2])} 米）"
        )
        for temp in tied
    )
    return QAResult(
        answer=(
            f"拱门周边测温点中最高温度为 {_format_number(highest)} ℃，"
            f"共 {len(tied)} 个并列测点：{details}。"
        ),
        targets=[temp["id"] for temp in tied],
        question="Q07",
        topic="热异常监测",
    )


def _answer_q08(scene: dict[str, Any]) -> QAResult:
    temps = scene["temps"]
    if not temps:
        return QAResult("暂无测温数据。", [], "Q08", complete=False, topic="热异常监测")
    unique: dict[str, dict[str, Any]] = {}
    for temp in temps:
        unique.setdefault(temp["id"], temp)
    abnormal = [temp for temp in unique.values() if bool(temp["abnormal"])]
    if not abnormal:
        return QAResult(
            answer="拱门周边共有 0 个热异常点（按点号去重统计）。",
            targets=[],
            question="Q08",
            topic="热异常监测",
        )
    listed = "、".join(temp["id"] for temp in abnormal)
    return QAResult(
        answer=(
            f"拱门周边共有 {len(abnormal)} 个热异常点（按点号去重统计）：{listed}。"
        ),
        targets=[temp["id"] for temp in abnormal],
        question="Q08",
        topic="热异常监测",
    )


def _compute_question(
    scene: dict[str, Any],
    route_id: str,
    question: str,
    target_id: str | None = None,
    context: QueryContext | None = None,
) -> QAResult:
    if question == "Q01":
        return _answer_q01(scene)
    if question == "Q02":
        return _answer_q02(scene, route_id)
    if question == "Q03":
        return _answer_q03(scene, route_id)
    if question == "Q04":
        return _extreme_sections(scene, route_id, "Q04", "width", "净宽")
    if question == "Q05":
        return _extreme_sections(scene, route_id, "Q05", "height", "净高")
    if question == "Q06":
        return _answer_q06(scene, route_id, target_id, context)
    if question == "Q07":
        return _answer_q07(scene)
    if question == "Q08":
        return _answer_q08(scene)
    return QAResult(
        "暂不支持这个问题，请选择 Q01 至 Q08。",
        [],
        None,
        MODE_UNMATCHED,
        False,
    )


def _clearance_overview(scene: dict[str, Any], route_id: str) -> QAResult:
    narrowest = _compute_question(scene, route_id, "Q04")
    lowest = _compute_question(scene, route_id, "Q05")
    return QAResult(
        answer=_join_answers(narrowest.answer, lowest.answer),
        targets=_dedupe(narrowest.targets + lowest.targets),
        question=None,
        complete=narrowest.complete or lowest.complete,
        topic="净空分析",
    )


def _heat_overview(scene: dict[str, Any]) -> QAResult:
    highest = _compute_question(scene, "R1", "Q07")
    abnormal = _compute_question(scene, "R1", "Q08")
    return QAResult(
        answer=_join_answers(abnormal.answer, highest.answer),
        targets=_dedupe(abnormal.targets + highest.targets),
        question=None,
        complete=highest.complete or abnormal.complete,
        topic="热异常监测",
    )


def _route_overview(scene: dict[str, Any], route_id: str) -> QAResult:
    results = [
        _compute_question(scene, route_id, "Q02"),
        _compute_question(scene, route_id, "Q03"),
        _compute_question(scene, route_id, "Q04"),
        _compute_question(scene, route_id, "Q05"),
        _compute_question(scene, route_id, "Q07"),
        _compute_question(scene, route_id, "Q08"),
    ]
    targets = [route_id]
    for result in results:
        targets.extend(result.targets)
    return QAResult(
        answer=_join_answers(*(result.answer for result in results)),
        targets=_dedupe(targets),
        question=None,
        complete=any(result.complete for result in results),
        topic="综合观测",
    )


def _temp_point_result(scene: dict[str, Any], temp_id: str) -> QAResult:
    temp = _temp_by_id(scene, temp_id)
    if temp is None:
        return QAResult(
            f"当前场景中没有编号 {temp_id} 的测温点。",
            [],
            None,
            MODE_UNKNOWN_OBJECT,
            False,
            "热异常监测",
        )
    status = "异常" if temp["abnormal"] else "正常"
    return QAResult(
        answer=(
            f"{temp['id']}（{temp['name']}）坐标为（东 {_format_number(temp['pos'][0])} 米、"
            f"北 {_format_number(temp['pos'][1])} 米、高 {_format_number(temp['pos'][2])} 米），"
            f"温度为 {_format_number(temp['temp'])} ℃，状态为{status}。"
        ),
        targets=[temp["id"]],
        question=None,
        topic="热异常监测",
    )


def _route_point_result(scene: dict[str, Any], route_id: str) -> QAResult:
    if _route_by_id(scene, route_id) is None:
        return QAResult(
            f"当前场景中没有路线 {route_id}。",
            [],
            None,
            MODE_UNKNOWN_OBJECT,
            False,
            "巷道概况",
        )
    length = _answer_q02(scene, route_id)
    delta = _answer_q03(scene, route_id)
    return QAResult(
        answer=_join_answers(length.answer, delta.answer),
        targets=[route_id],
        question=None,
        complete=length.complete or delta.complete,
        topic="巷道概况",
    )


def _locate_result(scene: dict[str, Any], route_id: str, target_id: str) -> QAResult:
    kind = _target_kind(scene, target_id)
    if kind == "portal":
        return _answer_q01(scene)
    if kind == "route":
        return _route_point_result(scene, target_id)
    if kind == "section":
        return _answer_q06(scene, route_id, target_id, None)
    if kind == "temp":
        return _temp_point_result(scene, target_id)
    return QAResult(
        f"当前场景中没有编号 {target_id} 的对象。",
        [],
        None,
        MODE_UNKNOWN_OBJECT,
        False,
    )


def _from_context(context: QueryContext) -> QAResult:
    return QAResult(
        answer=context.answer,
        targets=list(context.targets),
        question=context.question,
        mode=MODE_CONTEXT,
        topic=context.topic,
    )


def _describe_targets(scene: dict[str, Any], targets: list[str]) -> str:
    descriptions: list[str] = []
    for target_id in targets:
        kind = _target_kind(scene, target_id)
        if kind == "portal":
            descriptions.append("地面井口")
        elif kind == "route":
            route = _route_by_id(scene, target_id)
            descriptions.append(f"{target_id} {route['name']}" if route else target_id)
        elif kind == "section":
            section = _section_by_id(scene, target_id)
            assert section is not None
            route = _route_by_id(scene, section["route"])
            route_name = route["name"] if route else section["route"]
            descriptions.append(
                f"{target_id} 断面（{route_name}，里程 {_format_number(section['s'])} 米）"
            )
        elif kind == "temp":
            temp = _temp_by_id(scene, target_id)
            assert temp is not None
            descriptions.append(
                f"{target_id} 测温点（{temp['name']}，{_format_number(temp['temp'])} ℃）"
            )
        else:
            descriptions.append(target_id)
    return "、".join(descriptions)


def _context_only_result(scene: dict[str, Any], context: QueryContext | None) -> QAResult:
    if context is None:
        return QAResult(
            "当前没有可沿用的上次查询结果，请先查询或指定一个对象编号（例如 S05、T04）。",
            [],
            None,
            MODE_NEED_TARGET,
            False,
        )
    if not context.targets:
        return QAResult(
            "上次查询结果没有可定位的对象，请指定断面、测温点或路线编号。",
            [],
            context.question,
            MODE_NEED_TARGET,
            False,
            context.topic,
        )
    return QAResult(
        answer=f"已沿用上次查询结果，在三维场景中定位：{_describe_targets(scene, context.targets)}。",
        targets=list(context.targets),
        question=context.question,
        mode=MODE_CONTEXT,
        topic=context.topic,
        persist=False,
    )


def _missing_object_result(target_id: str) -> QAResult:
    return QAResult(
        answer=f"当前场景中没有编号 {target_id} 的对象，请核对断面、测温点或路线编号。",
        targets=[],
        question=None,
        mode=MODE_UNKNOWN_OBJECT,
        complete=False,
    )


def _unmatched_result() -> QAResult:
    return QAResult(
        answer=(
            "暂未识别您的查询意图。当前支持井口位置、巷道水平长度、起终点高差、"
            "最窄或净高最小的断面、断面净宽净高、最高温测点和热异常点数量等查询，"
            "也支持明确要求生成位置图、专题图或报告。请换一种说法，或直接选择 Q01 至 Q08。"
        ),
        targets=[],
        question=None,
        mode=MODE_UNMATCHED,
        complete=False,
    )


# ---------------------------------------------------------------------------
# 中文自由匹配与上下文指代
# ---------------------------------------------------------------------------

_QUESTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "Q07",
        re.compile(
            r"(?:最高温|最高温度|温度最高|温度最高的是|哪个.{0,10}(?:测温|测)?点.{0,6}(?:温度|最热|最高)|"
            r"哪个.{0,8}测温点.{0,6}最高|最热(?:的)?(?:测温|测)?点?|测温点.{0,8}(?:最热|最高)|"
            r"(?:拱顶|拱肩|墙脚|测点).{0,10}(?:温度最高|最热))"
        ),
    ),
    (
        "Q08",
        re.compile(
            r"(?:几|多少|数量|个数|计数|统计|哪些).{0,12}(?:热异常|异常点|异常温)|"
            r"(?:热异常|异常点|异常温).{0,14}(?:几|多少|数量|个数|计数|统计|哪些)|"
            r"(?:测温点|测点).{0,8}(?:异常|超温)|"
            r"(?:全部|所有|全都).{0,8}(?:热异常|异常点|异常温)|"
            r"(?:标出|高亮|显示|列出).{0,8}(?:全部|所有)?(?:热异常|异常点|异常温)"
        ),
    ),
    (
        "Q04",
        re.compile(
            r"(?:最窄|最小净宽|净宽最小|宽度最小|宽最小|断面.{0,8}(?:最窄|窄)|"
            r"(?:最窄|窄).{0,8}断面)"
        ),
    ),
    (
        "Q05",
        re.compile(
            r"(?:净高最小|最小净高|高度最小|高最小|净空高度最小|最低断面|"
            r"断面.{0,10}(?:最低|最矮|净高最小|高度最小)|(?:最矮|最低).{0,10}断面)"
        ),
    ),
    (
        "Q06",
        re.compile(
            r"(?:断面|S\d{2}).{0,16}(?:多宽|多高|多大|宽多少|高多少|净宽|净高|尺寸|轮廓|宽.{0,5}高)|"
            r"(?:多宽|多高|宽多少|高多少|净宽|净高).{0,12}(?:断面|尺寸|多少|多大)|"
            r"(?:有多宽|有多高|多宽|多高|宽多少|高多少)"
        ),
    ),
    (
        "Q03",
        re.compile(
            r"(?:高差|落差|高程差|下降(?:了)?多少|低(?:了)?多少|下坡多少|"
            r"起点.{0,14}终点.{0,14}(?:高|低|差)|终点.{0,14}起点|坡降|"
            r"起终点.{0,6}(?:高差|落差|差))"
        ),
    ),
    (
        "Q02",
        re.compile(
            r"(?:多长|长度|全长|总长|水平长度|水平长|长多少|有多少米长|"
            r"延伸.{0,8}米|全线.{0,8}米|全长.{0,8}米|"
            r"(?:巷道|主巷|支巷|路线|全长|总长).{0,8}多少米)"
        ),
    ),
    (
        "Q01",
        re.compile(
            r"(?:井口|入口|拱门).{0,12}(?:在哪|哪里|哪儿|位置|坐标|怎么走|怎么进|多远|点号|什么地方)|"
            r"(?:在哪|哪里|哪儿|位置|坐标|怎么走|找|定位).{0,8}(?:井口|入口|拱门)|"
            r"(?:看看|查看|显示|找|定位|标出|高亮).{0,6}(?:井口|入口)"
        ),
    ),
)


def _detect_question(text: str) -> str | None:
    for question_id, pattern in _QUESTION_PATTERNS:
        if pattern.search(text):
            return question_id
    return None


_TARGET_ID_RE = re.compile(r"(?<![A-Za-z0-9])([ST]\d{2})(?![A-Za-z0-9])", re.IGNORECASE)


def _mentioned_target_ids(text: str, scene: dict[str, Any]) -> tuple[list[str], str | None]:
    """返回文本中出现的有效对象编号，以及第一个不存在的对象编号。"""

    known = _scene_ids(scene)
    valid: list[str] = []
    missing: str | None = None
    for match in _TARGET_ID_RE.finditer(text):
        candidate = match.group(1).upper()
        if candidate in known:
            if candidate not in valid:
                valid.append(candidate)
        elif missing is None:
            missing = candidate
    return valid, missing


_CONTEXT_REF_RE = re.compile(
    r"(?:它|它们|这个|那个|(?<!应)该|上述|以上|刚才|刚刚|上次|上一个|前一个|前面的|"
    r"上一次|上一次的|上面的|上述的|上文的|前述|上面|上文|"
    r"这条|那条|这些|那些|此断面|此测点|此结果|结果|这里|那里)"
)
_STRONG_CONTEXT_REF_RE = re.compile(
    r"(?:上述|以上|刚才|刚刚|上次|上一次|上一个|前一个|前面的|上面的|上述的|上文的|前述|前面)"
)
_CONTEXT_ACTION_RE = re.compile(
    r"(?:定位|找一下|找出来|找找|高亮|镜头|跳转|转到|带我去|带我过去|指给我|"
    r"在哪|哪里|哪儿|看一下|看下|展开|三维里|场景里|图中|显示.{0,6}(?:位置|在哪))"
)


def _looks_like_context_action(text: str) -> bool:
    return bool(_CONTEXT_ACTION_RE.search(text) or _CONTEXT_REF_RE.search(text))


# ---------------------------------------------------------------------------
# 导出意图：先剔除否定分句，再按“明确动作 + 成果物”判断
# ---------------------------------------------------------------------------

_CLAUSE_SPLIT_RE = re.compile(r"[，,。；;！!？?\n]+")
_NEGATED_EXPORT_RE = re.compile(
    r"(?:不要|不用|无需|不需要|不必|别|勿|禁止|暂不|先不|没有(?:让|要)?|没让|不)"
    r"[^，,。；;！!？?\n]{0,16}"
    r"(?:生成|导出|制作|绘制|制图|出图|画图|画一张|画出来|写一份|写个|撰写|输出|打印|下载|保存|"
    r"地图|平面图|位置图|分布图|专题图|附图|配图|插图|带图|图片|图|报告|简报|文档|PDF|Word|文件)"
)
_ONLY_TEXT_RE = re.compile(
    r"(?:只|仅|只需要|只需|只要)(?:回答|告诉|查询|查一下|查|看|显示|输出文字|用文字|给文字|提供文字|文字)"
)

# 明确要求生成成果物的说法。刻意不把“查看、打开、看看、显示”等浏览行为算进去。
_EXPORT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:生成|导出|制作|绘制|输出|打印|下载|保存|画|写|做|出|来|要|给我|发我)"
        r"[^，,。；;！!？?]{0,12}(?:M01|M02|M03)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:生成|导出|制作|绘制|撰写|编写|整理|汇总|形成|起草|编排|输出|打印|下载|保存)"
        r"[^，,。；;！!？?]{0,20}"
        r"(?:地图|平面图|位置图|分布图|专题图|示意图|图件|图纸|报告|简报|文档|PDF|PNG|Word|docx|pdf|png|文件|图)"
    ),
    re.compile(
        r"(?:画|写|做|出|给|发|来|要)"
        r"[^，,。；;！!？?看显查阅打讲说读介听聊评解谈改]{0,12}"
        r"(?:一|个|份|张|幅|套|篇)?"
        r"[^，,。；;！!？?看显查阅打讲说读介听聊评解谈改]{0,10}"
        r"(?:地图|平面图|位置图|分布图|专题图|示意图|图纸|报告|简报|文档|PDF|PNG|Word|docx|pdf|png|图)"
    ),
    re.compile(r"(?:制图|出图|画出来|画一下|画一张|画一幅|画个|画出)"),
    re.compile(
        r"(?:来|要|给我|发我)(?:一(?:个|份|张|幅|套|篇)?|个|份|张|幅|套|篇)?"
        r"(?:地图|平面图|位置图|分布图|专题图|示意图|图纸|报告|简报|文档|PDF|PNG|Word|docx|pdf|png|图)"
    ),
    re.compile(
        r"(?:标在|标到|标注在|标出|画在|放到|放在)"
        r"[^，,。；;！!？?]{0,18}"
        r"(?:图|地图|平面图|位置图|分布图|专题图|报告|简报)"
    ),
    re.compile(
        r"(?:我要|我想要|需要|想要)"
        r"[^，,。；;！!？?看显查阅打讲说读介听聊评解谈改]{0,8}"
        r"(?:一(?:个|份|张|幅|套|篇)?|个|份|张|幅|套|篇)?"
        r"[^，,。；;！!？?看显查阅打讲说读介听聊评解谈改]{0,10}"
        r"(?:地图|平面图|位置图|分布图|专题图|示意图|图纸|报告|简报|文档|PDF|PNG|Word|docx|pdf|png|图)"
    ),
)
_REPORT_CONTENT_RE = re.compile(r"(?:报告|简报|文档)")
_MAP_CONTENT_RE = re.compile(
    r"(?:地图|平面图|位置图|分布图|专题图|示意图|图件|图纸|附图|配图|插图|带图|含图|图文|图)"
)
_M01_RE = re.compile(r"(?:M01|井上下|综合平面|综合图|总平面|全区平面)", re.IGNORECASE)
_M02_RE = re.compile(r"(?:M02|断面位置|断面.{0,8}位置图|位置图.{0,8}断面)", re.IGNORECASE)
_M03_RE = re.compile(
    r"(?:M03|热异常.{0,10}(?:分布|专题|位置|图)|温度.{0,8}(?:分布图|专题图)|"
    r"测温点?.{0,8}(?:分布图|专题图)|热像.{0,8}(?:分布图|专题图|图))",
    re.IGNORECASE,
)


def _positive_clauses(text: str) -> list[str]:
    clauses = [clause.strip() for clause in _CLAUSE_SPLIT_RE.split(text) if clause.strip()]
    return [
        clause
        for clause in clauses
        if not _NEGATED_EXPORT_RE.search(clause) and not _ONLY_TEXT_RE.search(clause)
    ]


def _positive_export_text(text: str) -> str:
    return "，".join(_positive_clauses(text))


def _export_requested(text: str) -> bool:
    for clause in _positive_clauses(text):
        if any(pattern.search(clause) for pattern in _EXPORT_PATTERNS):
            return True
    return False


def _strong_map_kind(text: str) -> str | None:
    if _M01_RE.search(text):
        return "M01"
    if _M02_RE.search(text):
        return "M02"
    if _M03_RE.search(text):
        return "M03"
    return None


def _classify_map_kind(
    text: str,
    base_question: str | None,
    context: QueryContext | None,
    target_id: str | None,
    scene: dict[str, Any],
) -> str:
    strong = _strong_map_kind(text)
    if strong:
        return strong
    question = base_question or (context.question if context is not None else None)
    if question in {"Q04", "Q05", "Q06"}:
        return "M02"
    if question in {"Q07", "Q08"}:
        return "M03"
    if question in {"Q01", "Q02", "Q03"}:
        return "M01"
    target_kind = _target_kind(scene, target_id)
    if target_kind == "section":
        return "M02"
    if target_kind == "temp":
        return "M03"
    if target_kind in {"route", "portal"}:
        return "M01"
    if re.search(r"(?:热|测温|温度)", text):
        return "M03"
    if re.search(r"(?:断面|净宽|净高|最窄|最矮|净空)", text):
        return "M02"
    if re.search(r"(?:平面|路线|巷道|长度|高差|井口|入口|拱门|综合)", text):
        return "M01"
    return "M01"


def _detect_export_kind(
    text: str,
    base_question: str | None,
    context: QueryContext | None,
    target_id: str | None,
    scene: dict[str, Any],
) -> str | None:
    positive = _positive_export_text(text)
    if not positive or not _export_requested(text):
        return None
    if _REPORT_CONTENT_RE.search(positive):
        return "report_map" if _MAP_CONTENT_RE.search(positive) else "report"
    return _classify_map_kind(positive, base_question, context, target_id, scene)


def _resolve_export_base(
    scene: dict[str, Any],
    route_id: str,
    kind: str,
    text: str,
    target_id: str | None,
    context: QueryContext | None,
) -> tuple[QAResult, bool]:
    """在没有单独问题编号时，为制图或报告确定事实依据。"""

    positive = _positive_export_text(text) or text
    anaphoric = bool(_CONTEXT_REF_RE.search(positive))
    target_kind = _target_kind(scene, target_id)
    context_sections: list[str] = []
    context_temps: list[str] = []
    if context is not None:
        context_sections = [
            item_id for item_id in context.targets if _section_by_id(scene, item_id) is not None
        ]
        context_temps = [
            item_id for item_id in context.targets if _temp_by_id(scene, item_id) is not None
        ]

    if kind == "M01":
        if anaphoric and context is not None:
            return _from_context(context), True
        return _route_overview(scene, route_id), False

    if kind == "M02":
        if (
            context is not None
            and context_sections
            and _STRONG_CONTEXT_REF_RE.search(positive)
        ):
            return _from_context(context), True
        if target_kind == "section" and target_id:
            return _answer_q06(scene, route_id, target_id, None), False
        if target_kind == "temp" and target_id:
            mentioned_now, _ = _mentioned_target_ids(positive, scene)
            strong_ref = bool(_STRONG_CONTEXT_REF_RE.search(positive))
            if target_id in mentioned_now or (anaphoric and not strong_ref):
                return _temp_point_result(scene, target_id), False
        if target_kind == "route" and target_id:
            return _route_overview(scene, target_id), False
        if target_kind == "portal":
            return _answer_q01(scene), False
        if (
            context is not None
            and context_sections
            and (anaphoric or target_id is None or target_kind == "temp")
        ):
            return _from_context(context), True
        if re.search(r"(?:最窄|最小净宽|净宽最小|宽度最小|宽最小)", positive):
            return _compute_question(scene, route_id, "Q04"), False
        if re.search(r"(?:净高最小|最小净高|高度最小|最低断面|最矮|净空高度最小)", positive):
            return _compute_question(scene, route_id, "Q05"), False
        if context is not None and context_sections:
            return _from_context(context), True
        if target_id and target_kind != "temp":
            return _locate_result(scene, route_id, target_id), False
        return _clearance_overview(scene, route_id), False

    if kind == "M03":
        mentioned_now, _ = _mentioned_target_ids(positive, scene)
        strong_ref = bool(_STRONG_CONTEXT_REF_RE.search(positive))
        thermal_highlight = bool(re.search(r"(?:全部|所有|异常点|最高|最热|峰值)", positive))
        if (
            target_kind == "temp"
            and target_id
            and target_id in mentioned_now
            and not thermal_highlight
        ):
            return _temp_point_result(scene, target_id), False
        if strong_ref and context is not None and context_temps:
            return _from_context(context), True
        if (
            target_kind == "temp"
            and target_id
            and anaphoric
            and not strong_ref
            and not thermal_highlight
        ):
            return _temp_point_result(scene, target_id), False
        if re.search(r"(?:最高|最热|峰值)", positive):
            return _compute_question(scene, route_id, "Q07"), False
        if anaphoric and context is not None and context_temps:
            return _from_context(context), True
        if target_kind == "section" and target_id:
            # 断面对象不属于热异常图，仍以测温事实为准更稳妥。
            return _heat_overview(scene), False
        return _heat_overview(scene), False

    # report / report_map
    heat_topic = bool(re.search(r"(?:热异常|温度|测温|热像)", positive))
    clearance_topic = bool(re.search(r"(?:净空|净宽|净高|断面|最窄|最矮)", positive))
    if anaphoric and context is not None:
        context_question = context.question or ""
        if heat_topic and context_question in {"Q07", "Q08"}:
            return _from_context(context), True
        if clearance_topic and context_question in {"Q04", "Q05", "Q06"}:
            return _from_context(context), True
        if not heat_topic and not clearance_topic:
            return _from_context(context), True
    if clearance_topic:
        return _clearance_overview(scene, route_id), False
    if heat_topic:
        return _heat_overview(scene), False
    if target_kind == "section" and target_id:
        return _answer_q06(scene, route_id, target_id, None), False
    if target_kind == "temp" and target_id:
        return _temp_point_result(scene, target_id), False
    if target_kind == "route" and target_id:
        return _route_overview(scene, target_id), False
    if target_kind == "portal":
        return _answer_q01(scene), False
    if re.search(r"(?:主巷|支巷|巷道|路线|全线|综合)", positive):
        return _route_overview(scene, route_id), False
    if context is not None and (anaphoric or kind == "report"):
        return _from_context(context), True
    if kind == "report_map" and re.search(r"(?:位置图|地图|平面图)", positive):
        return _clearance_overview(scene, route_id), False
    return _route_overview(scene, route_id), False


# ---------------------------------------------------------------------------
# 可选网络 DeepSeek 官方 API：意图识别与报告正文
# ---------------------------------------------------------------------------

DEEPSEEK_API_URL = "https://api.deepseek.com/chat/completions"
DEFAULT_DEEPSEEK_MODEL = "deepseek-flash"


class DeepSeekClient:
    """DeepSeek 官方 API 客户端；未配置后端密钥时禁用，不发任何网络请求。"""

    def __init__(
        self,
        api_key: str = "",
        model: str = DEFAULT_DEEPSEEK_MODEL,
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._api_key = (api_key or "").strip()
        self.model = (model or DEFAULT_DEEPSEEK_MODEL).strip() or DEFAULT_DEEPSEEK_MODEL
        try:
            self.timeout = max(1.0, float(timeout))
        except (TypeError, ValueError):
            self.timeout = 30.0
        self.enabled = bool(self._api_key)
        # 仅测试注入 httpx.MockTransport；生产环境固定直连官方地址。
        self._transport = transport

    @classmethod
    def from_env(cls) -> "DeepSeekClient":
        api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
        model = os.getenv("DEEPSEEK_MODEL", "").strip() or DEFAULT_DEEPSEEK_MODEL
        timeout_raw = os.getenv("DEEPSEEK_TIMEOUT", "30")
        try:
            timeout = float(timeout_raw)
        except ValueError:
            timeout = 30.0
        return cls(api_key=api_key, model=model, timeout=timeout)

    async def chat(
        self,
        messages: list[dict[str, str]],
        json_mode: bool = False,
        max_tokens: int | None = None,
    ) -> str | None:
        if not self.enabled:
            return None
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "temperature": 0.0 if json_mode else 0.2,
            "thinking": {"type": "disabled"},
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        if max_tokens is not None:
            payload["max_tokens"] = int(max_tokens)
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Accept": "application/json",
        }
        try:
            timeout = httpx.Timeout(self.timeout, connect=min(5.0, self.timeout))
            client_options: dict[str, Any] = {"timeout": timeout}
            if self._transport is not None:
                client_options["transport"] = self._transport
            async with httpx.AsyncClient(**client_options) as client:
                response = await client.post(
                    DEEPSEEK_API_URL,
                    json=payload,
                    headers=headers,
                )
                response.raise_for_status()
                data = response.json()
            choices = data.get("choices") if isinstance(data, dict) else None
            if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                message = choices[0].get("message")
                content = message.get("content") if isinstance(message, dict) else None
                if isinstance(content, str):
                    stripped = content.strip()
                    return stripped or None
            return None
        except Exception as exc:  # 官方 API 不可用时静默回退离线规则；不记录请求头或密钥。
            logger.warning(
                "DeepSeek 官方 API 调用失败，已回退离线规则：%s", type(exc).__name__
            )
            return None


def _parse_json_object(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    candidates = [text]
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        candidates.append(text[start : end + 1])
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _intent_messages(
    text: str,
    route_id: str,
    target_id: str | None,
    context: QueryContext | None,
    scene: dict[str, Any],
) -> list[dict[str, str]]:
    section_ids = "、".join(section["id"] for section in scene["sections"])
    temp_ids = "、".join(temp["id"] for temp in scene["temps"])
    route_ids = "、".join(route["id"] for route in scene["routes"])
    context_line = "无"
    if context is not None:
        context_line = (
            f"上次问题 {context.question or '综合查询'}；上次对象 "
            f"{'、'.join(context.targets) or '无'}；上次主题：{context.topic}"
        )
    system = (
        "你是中文模拟矿井数据问答的意图分类器。只输出一个 json 对象（JSON 格式），"
        "不要输出解释或代码块。"
        "可用问题：Q01 井口在哪里；Q02 当前巷道水平长度；Q03 起终点高差；"
        "Q04 当前巷道最窄已测断面；Q05 当前巷道净高最小的已测断面；"
        "Q06 指定断面的净宽净高；Q07 拱门周边最高温测温点；Q08 热异常点数量。"
        "可用动作：query 表示仅回答问题，locate 表示仅定位已有对象且不生成文件，"
        "map 表示明确要求生成地图，report 表示明确要求文字简报，"
        "report_map 表示明确要求带地图的报告，unknown 表示无法判断。"
        "可用制图模板：M01 井上下综合平面图、M02 巷道断面位置图、M03 地表热异常分布图。"
        "只能选择场景已有编号，不得编造对象、数值或坐标。"
        '输出格式：{"action":"query|locate|map|report|report_map|unknown",'
        '"question":"Q01至Q08或空字符串","target":"已有对象编号或空字符串",'
        '"kind":"M01|M02|M03|report|report_map或空字符串"}。'
    )
    user = (
        f"当前路线：{route_id}\n"
        f"可选路线：{route_ids}\n"
        f"可选断面：{section_ids}\n"
        f"可选测温点：{temp_ids}\n"
        f"当前选中对象：{target_id or '无'}\n"
        f"上次查询上下文：{context_line}\n"
        f"用户输入：{text}"
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


async def _ask_deepseek_intent(
    client: DeepSeekClient,
    text: str,
    route_id: str,
    target_id: str | None,
    context: QueryContext | None,
    scene: dict[str, Any],
) -> tuple[dict[str, Any] | None, bool]:
    """返回（规范化意图，是否真正采用了模型输出）。"""

    if not client.enabled:
        return None, False
    try:
        raw = await client.chat(
            _intent_messages(text, route_id, target_id, context, scene),
            json_mode=True,
            max_tokens=180,
        )
    except Exception as exc:
        logger.warning("DeepSeek 意图识别失败，已回退离线规则：%s", type(exc).__name__)
        return None, False
    parsed = _parse_json_object(raw)
    if not parsed:
        return None, False
    known = _scene_ids(scene)
    result: dict[str, Any] = {}
    question = str(parsed.get("question") or "").strip().upper()
    if question in QUESTION_IDS:
        result["question"] = question
    target = str(parsed.get("target") or "").strip()
    if target:
        if target.lower() in {"portal", "井口", "入口", "拱门", "地面拱门"}:
            target = "portal"
        else:
            target = target.upper()
        if target in known:
            result["target"] = target
    action = str(parsed.get("action") or "").strip().lower()
    kind_raw = str(parsed.get("kind") or "").strip()
    kind_upper = kind_raw.upper()
    kind_lower = kind_raw.lower()
    if kind_upper in MAP_KINDS:
        result["kind"] = kind_upper
    elif kind_lower in REPORT_KINDS:
        result["kind"] = kind_lower
    if action in {"map", "report", "report_map"}:
        result["action"] = action
    if action == "locate":
        result["locate"] = True
    return (result, True) if result else (None, False)


def _clean_model_text(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    text = raw.strip()
    text = re.sub(r"^```(?:markdown|text|md)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    text = text.replace("**", "").replace("__", "")
    # 报告排版由包内的导出模块负责，模型只写正文段落，去掉误解的 Markdown 标题记号。
    text = "\n".join(re.sub(r"^\s{0,3}#{1,6}\s*", "", line) for line in text.splitlines())
    return text.strip()


_NUMBER_TOKEN_RE = re.compile(r"\d+(?:\.\d+)?")


def _canonical_number(token: str) -> str:
    try:
        value = Decimal(token).normalize()
        return format(value, "f")
    except (InvalidOperation, ValueError):
        return token.lstrip("0") or "0"


def _numbers_in(text: str) -> set[str]:
    return {_canonical_number(token) for token in _NUMBER_TOKEN_RE.findall(text)}


def _report_candidate_is_safe(candidate: str, source: str) -> bool:
    if not candidate or len(candidate) < 30 or len(candidate) > 4000:
        return False
    if len(re.findall(r"[\u4e00-\u9fff]", candidate)) < 15:
        return False
    # 模型只能复用程序提供的事实数字，不能自行追加数值。
    return _numbers_in(candidate).issubset(_numbers_in(source))


async def _try_deepseek_report_body(
    client: DeepSeekClient,
    source_body: str,
) -> tuple[str | None, bool]:
    if not client.enabled:
        return None, False
    messages = [
        {
            "role": "system",
            "content": (
                "你是模拟矿井平台的中文报告正文撰写助手。只能使用用户提供的事实材料，"
                "不得补写、猜测或编造任何数字、编号、日期、坐标和结论。"
                "请写一至三段通顺的中文正文，适合作为模拟矿井简报的主要发现；"
                "不要重复排版文档标题、封面或表格，不要使用 Markdown 标题和代码块，"
                "不要输出与报告无关的说明。"
            ),
        },
        {
            "role": "user",
            "content": f"事实材料如下：\n\n{source_body}\n\n请仅依据以上事实材料撰写报告正文。",
        },
    ]
    try:
        raw = await client.chat(messages, json_mode=False, max_tokens=900)
    except Exception as exc:
        logger.warning("DeepSeek 撰写报告失败，已回退固定模板：%s", type(exc).__name__)
        return None, False
    candidate = _clean_model_text(raw)
    if _report_candidate_is_safe(candidate, source_body):
        return candidate, True
    if raw:
        logger.info("DeepSeek 报告正文未通过真实性校验，已回退固定模板。")
    return None, False


# ---------------------------------------------------------------------------
# 报告模板与导出
# ---------------------------------------------------------------------------


def _build_report_source(
    scene: dict[str, Any],
    route_id: str,
    base: QAResult,
    epoch: str,
) -> str:
    """为联网模型生成最小必要统计摘要；不包含原始坐标、模型或整库记录。

    无模型或模型调用失败时，导出模块仍直接使用 base.answer 作为报告正文。
    """

    route = _route_by_id(scene, route_id)
    route_name = route["name"] if route else route_id
    sections = _sections_of(scene, route_id)
    unique_temps: dict[str, dict[str, Any]] = {}
    for temp in scene["temps"]:
        unique_temps.setdefault(temp["id"], temp)
    temps = list(unique_temps.values())

    lines = [
        f"观测日期：{epoch}",
        f"分析范围：{route_id} {route_name}",
        f"报告主题：{base.topic}",
    ]
    if route is not None and len(route["points"]) >= 2:
        length = _horizontal_length(route["points"])
        delta = route["points"][-1][2] - route["points"][0][2]
        lines.append(
            f"路线统计：已测水平长度 {_format_number(length)} 米，"
            f"起终点高差 {_format_number(delta)} 米，已测断面 {len(sections)} 个。"
        )

    valid_widths = [
        (section["id"], float(section["width"]))
        for section in sections
        if section.get("width") is not None and float(section["width"]) > 0
    ]
    valid_heights = [
        (section["id"], float(section["height"]))
        for section in sections
        if section.get("height") is not None and float(section["height"]) > 0
    ]
    if valid_widths:
        minimum = min(value for _, value in valid_widths)
        ids = "、".join(
            item_id
            for item_id, value in valid_widths
            if math.isclose(value, minimum, rel_tol=1e-9, abs_tol=1e-9)
        )
        lines.append(f"断面统计：最小净宽 {_format_number(minimum)} 米，对应 {ids}。")
    if valid_heights:
        minimum = min(value for _, value in valid_heights)
        ids = "、".join(
            item_id
            for item_id, value in valid_heights
            if math.isclose(value, minimum, rel_tol=1e-9, abs_tol=1e-9)
        )
        lines.append(f"断面统计：最小净高 {_format_number(minimum)} 米，对应 {ids}。")

    if temps:
        abnormal_ids = [temp["id"] for temp in temps if temp["abnormal"]]
        highest = max(float(temp["temp"]) for temp in temps)
        highest_ids = [
            temp["id"]
            for temp in temps
            if math.isclose(float(temp["temp"]), highest, rel_tol=1e-9, abs_tol=1e-9)
        ]
        lines.append(
            f"测温统计：测温点 {len(temps)} 个，热异常点 {len(abnormal_ids)} 个"
            f"（按点号去重）；最高温度 {_format_number(highest)} ℃，对应 {'、'.join(highest_ids)}。"
        )
    else:
        lines.append("测温统计：暂无测温数据。")

    # 只补充本次关注对象的统计值；测温点只给编号、部位、温度和状态，不给 pos。
    for target_id in _dedupe(list(base.targets)):
        section = _section_by_id(scene, target_id)
        if section is not None:
            lines.append(
                f"关注断面 {section['id']}：{_format_number(float(section['s']))} 米里程，"
                f"净宽 {_format_number(float(section['width']))} 米，"
                f"净高 {_format_number(float(section['height']))} 米。"
            )
            continue
        temp = _temp_by_id(scene, target_id)
        if temp is not None:
            status = "异常" if temp["abnormal"] else "正常"
            lines.append(
                f"关注测温点 {temp['id']}（{temp['name']}）：温度 "
                f"{_format_number(float(temp['temp']))} ℃，状态为{status}。"
            )
            continue
        if target_id == "portal":
            lines.append("关注对象：井口位于地面拱门处，从井口沿北向进入主巷。")

    lines.append("数据性质：模拟矿井首版占位数据。")
    return "\n".join(lines)


def _normalise_export_files(raw_files: Any, output_dir: Path) -> list[dict[str, str]]:
    if isinstance(raw_files, dict):
        raw_files = [raw_files]
    if not isinstance(raw_files, (list, tuple)):
        return []
    base_dir = output_dir.resolve()
    result: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in raw_files:
        if isinstance(item, str):
            item = {"url": item}
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        url = str(item.get("url") or "").strip()
        file_path = item.get("path")
        if not url and file_path:
            url = str(file_path)
        if not url:
            continue
        parsed = urlparse(url)
        raw_path: Path | None = None
        if parsed.scheme in {"http", "https"}:
            if parsed.path.startswith("/api/files/"):
                url = parsed.path + (("?" + parsed.query) if parsed.query else "")
            else:
                continue
        elif parsed.scheme == "file":
            raw_path = Path(unquote(parsed.path))
        elif re.match(r"^[A-Za-z]:[\\/]", url) or url.startswith("\\\\"):
            raw_path = Path(url)
        if raw_path is not None:
            try:
                relative = raw_path.resolve().relative_to(base_dir)
            except (ValueError, OSError):
                continue
            url = "/api/files/" + quote(relative.as_posix(), safe="/")
        elif url.startswith("/api/files/"):
            relative_text = unquote(url[len("/api/files/") :].split("?", 1)[0].split("#", 1)[0])
            if any(part == ".." for part in PurePosixPath(relative_text).parts):
                continue
        elif url.startswith("api/files/"):
            url = "/" + url
        elif url.startswith("//"):
            continue
        elif parsed.scheme and not re.match(r"^[A-Za-z]:", url):
            continue
        else:
            relative_text = unquote(url.lstrip("/").split("?", 1)[0].split("#", 1)[0])
            relative_text = relative_text.replace("\\", "/")
            if not relative_text or any(part == ".." for part in PurePosixPath(relative_text).parts):
                continue
            url = "/api/files/" + quote(relative_text, safe="/")
        if not name:
            name = unquote(PurePosixPath(urlparse(url).path).name) or "导出文件"
        key = (name, url)
        if key in seen:
            continue
        seen.add(key)
        result.append({"name": name, "url": url})
    return result


def _export_mode(kind: str, model_used: bool, contextual: bool) -> str:
    prefix = MODE_MODEL if model_used else ("上下文" if contextual else "规则")
    if kind == "report_map":
        return prefix + "图文报告"
    if kind == "report":
        return prefix + "报告"
    return prefix + "制图"


def _get_exporter(app: FastAPI) -> Any:
    exporter = getattr(app.state, "exporter", None)
    if exporter is not None:
        return exporter
    package = __package__ or "backend"
    try:
        module = importlib.import_module(f"{package}.exports")
        exporter = module.export_files
    except Exception as exc:
        logger.warning("制图与报告模块暂不可用：%s", type(exc).__name__)
        raise HTTPException(
            status_code=503,
            detail="制图与报告模块暂不可用，请稍后重试。",
        ) from exc
    app.state.exporter = exporter
    return exporter


# ---------------------------------------------------------------------------
# FastAPI 应用
# ---------------------------------------------------------------------------

api_router = APIRouter(prefix="/api")


def _ensure_ready(application: FastAPI) -> MineDatabase:
    database: MineDatabase = application.state.db
    database.ensure_ready()
    return database


@api_router.get("/scene", summary="获取演示场景")
def get_scene(request: Request) -> dict[str, Any]:
    database = _ensure_ready(request.app)
    return database.scene()


def _pick_target_from_mentions(
    mentioned: list[str],
    request_target: str | None,
    export_kind: str | None,
    scene: dict[str, Any],
) -> str | None:
    if mentioned:
        if export_kind == "M03":
            temp_ids = [item_id for item_id in mentioned if _temp_by_id(scene, item_id) is not None]
            if temp_ids:
                return temp_ids[0]
        if export_kind == "M02":
            section_ids = [
                item_id for item_id in mentioned if _section_by_id(scene, item_id) is not None
            ]
            if section_ids:
                return section_ids[0]
        return mentioned[0]
    return request_target


def _remember_context(
    application: FastAPI,
    route_id: str,
    text: str,
    result: QAResult,
) -> None:
    if not result.complete:
        return
    if not result.persist:
        return
    remembered_text = text or QUESTION_TEXT.get(result.question or "", "综合查询")
    application.state.context_store.remember(
        QueryContext(
            route=route_id,
            question=result.question,
            targets=list(result.targets),
            text=remembered_text,
            answer=result.answer,
            topic=result.topic,
        )
    )


@api_router.post("/query", summary="中文提问、定位、按需制图与报告")
async def query_scene(payload: QueryRequest, request: Request) -> dict[str, Any]:
    application = request.app
    database = _ensure_ready(application)
    scene = database.scene()
    route_id = payload.route
    route = _route_by_id(scene, route_id)
    if route is None:
        allowed_routes = "、".join(item["id"] for item in scene["routes"]) or "无"
        raise HTTPException(
            status_code=422,
            detail=f"路线 {route_id} 不存在，请选择当前场景中的路线（{allowed_routes}）。",
        )
    known_ids = _scene_ids(scene)
    if payload.target is not None and payload.target not in known_ids:
        raise HTTPException(
            status_code=422,
            detail=f"对象 {payload.target} 不存在，请从当前场景的对象编号中选择。",
        )

    text = payload.text.strip()
    context: QueryContext | None = application.state.context_store.get(route_id)
    mentioned_ids, missing_mention = _mentioned_target_ids(text, scene)
    request_target = payload.target
    rule_question = payload.question or _detect_question(text)

    # 先用请求里可见的信息判断是否明确要求导出，初步选择目标。
    initial_target = _pick_target_from_mentions(
        mentioned_ids, request_target, None, scene
    )
    initial_export = (
        _detect_export_kind(text, rule_question, context, initial_target, scene)
        if text and _export_requested(text)
        else None
    )

    # 可选网络 DeepSeek：仅在规则没有识别出问题，或制图模板不明确时辅助识别。
    model_client: DeepSeekClient = application.state.deepseek
    model_used = False
    model_locate = False
    model_question: str | None = None
    model_target: str | None = None
    model_kind: str | None = None
    needs_model = (
        model_client.enabled
        and bool(text)
        and payload.question is None
        and (
            rule_question is None
            or (initial_export in MAP_KINDS and _strong_map_kind(text) is None)
        )
    )
    if needs_model:
        intent, adopted = await _ask_deepseek_intent(
            model_client, text, route_id, initial_target, context, scene
        )
        if intent is not None and adopted:
            model_used = True
            if rule_question is None and intent.get("question") in QUESTION_IDS:
                model_question = str(intent["question"])
            if not mentioned_ids and request_target is None:
                candidate = intent.get("target")
                if isinstance(candidate, str) and candidate in known_ids:
                    model_target = candidate
            if (
                initial_export in MAP_KINDS
                and _strong_map_kind(text) is None
                and intent.get("kind") in MAP_KINDS
            ):
                model_kind = str(intent["kind"])
            if intent.get("locate"):
                model_locate = True

    base_question = payload.question or rule_question or model_question
    export_kind = initial_export
    if export_kind in MAP_KINDS and model_kind in MAP_KINDS:
        export_kind = model_kind

    preferred_mentions_target = _pick_target_from_mentions(
        mentioned_ids, request_target, export_kind, scene
    )
    target_id = preferred_mentions_target or model_target

    # 没有明确导出要求时，保持普通问答。浏览、打开、查看已有图不会生成文件。
    if export_kind is None:
        if base_question is not None:
            result = _compute_question(scene, route_id, base_question, target_id, context)
        elif target_id is not None:
            result = _locate_result(scene, route_id, target_id)
        elif missing_mention is not None:
            result = _missing_object_result(missing_mention)
        elif _looks_like_context_action(text) or model_locate:
            result = _context_only_result(scene, context)
        elif not text:
            result = _unmatched_result()
        else:
            result = _unmatched_result()

        mode = result.mode
        if model_used and result.complete and mode in {MODE_RULE, MODE_CONTEXT}:
            mode = MODE_MODEL
        if result.complete:
            _remember_context(application, route_id, text, result)
        return {
            "answer": result.answer,
            "targets": result.targets,
            "files": [],
            "mode": mode,
        }

    # 明确要求制图/报告：先确定要表达的事实，再调用制图与报告模块。
    if base_question is not None:
        result = _compute_question(scene, route_id, base_question, target_id, context)
        contextual = result.mode == MODE_CONTEXT
    else:
        result, contextual = _resolve_export_base(
            scene, route_id, export_kind, text, target_id, context
        )

    if not result.complete:
        return {
            "answer": result.answer,
            "targets": result.targets,
            "files": [],
            "mode": result.mode,
        }

    exporter = _get_exporter(application)
    output_dir: Path = application.state.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    export_model_used = model_used
    if export_kind in REPORT_KINDS:
        source_material = _build_report_source(
            scene, route_id, result, str(scene.get("epoch") or EPOCH)
        )
        # 报告文件由导出模块统一套用版式、标题、日期和统计表；这里只提供
        # “主要发现”正文。无模型时采用确定性的实测答复，不编造内容。
        body = result.answer
        candidate, used_model_for_body = await _try_deepseek_report_body(
            model_client, source_material
        )
        if candidate is not None:
            body = candidate
            export_model_used = export_model_used or used_model_for_body
    else:
        body = result.answer

    try:
        raw_files = await run_in_threadpool(
            exporter,
            scene,
            export_kind,
            route_id,
            list(result.targets),
            body,
            output_dir,
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("制图或报告生成失败：%s", type(exc).__name__)
        raise HTTPException(
            status_code=500,
            detail="制图或报告生成失败，请稍后重试。",
        ) from exc

    files = _normalise_export_files(raw_files, output_dir)
    if not files:
        logger.warning("制图或报告模块未返回可下载文件。")
        raise HTTPException(
            status_code=500,
            detail="未生成可下载文件，请稍后重试。",
        )

    note = {
        "report_map": "已生成图文报告。",
        "report": "已生成报告。",
    }.get(export_kind, "已生成地图。")
    final_answer = f"{body}\n\n{note}请通过下方链接下载文件。"
    _remember_context(application, route_id, text, result)
    return {
        "answer": final_answer,
        "targets": result.targets,
        "files": files,
        "mode": _export_mode(export_kind, export_model_used, contextual),
    }


async def _local_validation_error_handler(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    messages: list[str] = []
    for error in exc.errors():
        error_type = str(error.get("type") or "")
        location = [
            str(item)
            for item in error.get("loc", ())
            if str(item) not in {"body", "query", "path"}
        ]
        field = ".".join(location)
        if error_type == "json_invalid":
            message = "请求正文不是有效的 JSON"
        elif error_type == "missing":
            message = f"缺少必填字段 {field}" if field else "缺少必填字段"
        elif error_type == "literal_error":
            message = f"字段 {field} 只能取 Q01 至 Q08"
        elif error_type == "string_type":
            message = f"字段 {field} 应为字符串"
        elif error_type == "string_too_long":
            message = f"字段 {field} 超过长度限制"
        elif error_type == "string_too_short":
            message = f"字段 {field} 不能为空"
        else:
            message = f"字段 {field} 格式不正确" if field else "请求参数格式不正确"
        if message not in messages:
            messages.append(message)
    detail = "请求参数不正确：" + "；".join(messages) if messages else "请求参数不正确。"
    return JSONResponse(status_code=422, content={"detail": detail})


def create_app(
    db_path: Path | str | None = None,
    output_dir: Path | str | None = None,
    web_dist: Path | str | None = None,
    exporter: Any = None,
    deepseek: Any = None,
    context_store: ContextStore | None = None,
) -> FastAPI:
    """创建应用实例；参数全部可注入，便于测试和多实例隔离。"""

    database_path = Path(
        db_path
        if db_path is not None
        else os.getenv("MINE_DB_PATH", str(BACKEND_DIR / DEFAULT_DB_NAME))
    )
    output_path = Path(
        output_dir
        if output_dir is not None
        else os.getenv("MINE_OUTPUT_DIR", str(BACKEND_DIR / DEFAULT_OUTPUT_NAME))
    ).resolve()
    output_path.mkdir(parents=True, exist_ok=True)
    dist_path = Path(
        web_dist
        if web_dist is not None
        else os.getenv("MINE_WEB_DIST", str(DEFAULT_WEB_DIST))
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        application.state.db.ensure_ready()
        yield

    application = FastAPI(
        title="模拟矿井空间信息平台",
        description="模拟矿井首版演示接口：三维场景、中文问答、按需制图与报告。",
        version="0.1.0",
        lifespan=lifespan,
    )
    application.state.db = MineDatabase(database_path)
    application.state.output_dir = output_path
    application.state.exporter = exporter
    application.state.context_store = context_store or ContextStore()
    application.state.deepseek = deepseek if deepseek is not None else DeepSeekClient.from_env()

    application.add_exception_handler(RequestValidationError, _local_validation_error_handler)
    application.include_router(api_router)
    application.mount(
        "/api/files",
        StaticFiles(directory=str(output_path)),
        name="files",
    )

    if dist_path.is_dir():
        application.mount(
            "/",
            StaticFiles(directory=str(dist_path), html=True),
            name="web",
        )
    else:
        @application.get("/", include_in_schema=False)
        def frontend_not_built() -> JSONResponse:
            return JSONResponse(
                status_code=503,
                content={"message": "前端尚未构建，请先生成 web/dist 目录。"},
            )

    return application


app = create_app()
