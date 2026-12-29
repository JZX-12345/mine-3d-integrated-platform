"""V1 专题接口。目录名是唯一注册键，只有请求具体专题时才加载适配器。"""
from __future__ import annotations

import json
import logging
import os
from datetime import date
from importlib import import_module
from pathlib import Path
from typing import Annotated, Literal


from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

ROOT = Path(__file__).parent
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
logger = logging.getLogger(__name__)


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Topic(Contract):
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,47}$")
    name: Text
    owner: Text
    unit: Text
    mode: Literal["file", "provider"]


class Point(Contract):
    id: Text
    pos: list[float] = Field(min_length=3, max_length=3)
    value: float | None
    abnormal: bool | None = None


class Snapshot(Contract):
    schema_version: Literal["1"]
    topic_id: str
    unit: Text
    coordinates: Literal["mine_local_enh_m"]
    demo: bool
    epoch: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    source: Text
    algorithm: Text
    points: list[Point] = Field(max_length=5000)

    @field_validator("epoch")
    @classmethod
    def valid_date(cls, value: str) -> str:
        date.fromisoformat(value)
        return value

    @field_validator("points")
    @classmethod
    def valid_points(cls, points: list[Point]) -> list[Point]:
        if len({p.id for p in points}) != len(points):
            raise ValueError("点号重复")
        if any(p.value is None and p.abnormal is not None for p in points):
            raise ValueError("缺测点不能判定异常状态")
        return points


def read_topic(folder: Path) -> Topic:
    topic = Topic.model_validate_json((folder / "manifest.json").read_bytes())
    if topic.id != folder.name:
        raise ValueError("专题 ID 必须与目录名一致")
    return topic


def discover() -> dict[str, Topic]:
    topics = {}
    for path in sorted(ROOT.glob("*/manifest.json")):
        try:
            topic = read_topic(path.parent)
            topics[topic.id] = topic
        except (OSError, ValueError) as exc:
            logger.error("跳过无效专题 %s (%s)", path.parent.name, type(exc).__name__)
    return topics


def load_snapshot(topic: Topic) -> Snapshot:
    if topic.mode == "file":
        default = ROOT / topic.id / "snapshot.json"
        path = Path(os.getenv(f"MINE_TOPIC_{topic.id.upper()}_FILE", str(default)))
        raw = json.loads(path.read_bytes())
    else:
        provider = import_module(f"{__package__}.{topic.id}.provider")
        raw = provider.load()
    result = Snapshot.model_validate(raw)
    if (result.topic_id, result.unit) != (topic.id, topic.unit):
        raise ValueError("成果的专题 ID 或单位与清单不一致")
    return result

def module_router(topic: Topic):
    """可选的组内接口，路由前缀由平台统一指定。"""
    if not (ROOT / topic.id / "api.py").is_file():
        return None
    from fastapi import APIRouter

    router = import_module(f"{__package__}.{topic.id}.api").router
    if not isinstance(router, APIRouter):
        raise TypeError("api.router 必须是 APIRouter")
    return router
