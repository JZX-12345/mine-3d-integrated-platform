"""模拟矿井首版 · 动态地图与图文报告导出。

对外只暴露 :func:`export_files`。所有图件和报告均按本次传入的 ``scene``
即时生成，不缓存跨请求成果，也不读取其他业务文件。没有可用的 PyQGIS 时，
制图自动降级到 Matplotlib Agg；降级图面明确标注“模拟数据 · 简版制图”。

公开入口::

    export_files(scene, kind, route, targets, answer, output_dir) -> list[dict]

``kind`` 允许 ``M01`` / ``M02`` / ``M03`` / ``report`` / ``report_map``。
返回的每个字典只有 ``name`` 与 ``url`` 两个字段，``url`` 形如
``/api/files/文件名``，对应 FastAPI 文件下载路由。是否制图、是否写报告由
调用方根据用户是否明确提出制图/报告需求决定；本模块不会在普通查询时被调用。
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any


LOGGER = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
MAP_LAYOUTS_PATH = TEMPLATES_DIR / "map_layouts.json"
QGIS_WORKER_PATH = BASE_DIR / "qgis_worker.py"

MAP_KINDS = ("M01", "M02", "M03")
REPORT_KINDS = ("report", "report_map")
ALLOWED_KINDS = MAP_KINDS + REPORT_KINDS

_FONT_PREFERENCE = (
    "Microsoft YaHei",
    "微软雅黑",
    "Noto Sans CJK SC",
    "Source Han Sans SC",
    "Noto Sans SC",
    "SimHei",
    "WenQuanYi Micro Hei",
    "PingFang SC",
    "Droid Sans Fallback",
    "DejaVu Sans",
)

_QGIS_ENV_KEYS = (
    "MINE_QGIS_PYTHON",
    "QGIS_PYTHON",
    "QGIS_PYTHON_EXE",
    "MINE_QGIS_LAUNCHER",
)


# ---------------------------------------------------------------------------
# 通用数据整理
# ---------------------------------------------------------------------------


def _clean_text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    text = str(value).replace("\u00a0", " ")
    text = "".join(ch if (ord(ch) >= 32 and ord(ch) != 127) else " " for ch in text)
    text = re.sub(r"\s+", " ", text).strip()
    return text or default


def _clean_multiline(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(
        ch if (ch in "\n\t" or (ord(ch) >= 32 and ord(ch) != 127)) else " " for ch in text
    )
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _as_point(value: Any) -> tuple[float, float, float] | None:
    if isinstance(value, (str, bytes, Mapping)) or not isinstance(value, Sequence):
        return None
    if len(value) < 2:
        return None
    x = _finite(value[0])
    y = _finite(value[1])
    z = _finite(value[2]) if len(value) >= 3 else 0.0
    if x is None or y is None:
        return None
    if z is None:
        z = 0.0
    return (x, y, z)


def _as_list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple)) else []


def _fmt(value: float | None, digits: int = 2, blank: str = "—") -> str:
    if value is None or not math.isfinite(float(value)):
        return blank
    return f"{float(value):.{digits}f}"


def _fmt_compact(value: float, digits: int = 1) -> str:
    rounded = round(float(value), digits)
    if abs(rounded - round(rounded)) < 1e-9:
        return str(int(round(rounded)))
    return f"{rounded:.{digits}f}"


def _direction(delta: float | None) -> str:
    if delta is None:
        return "暂无数据"
    if delta < -0.005:
        return "下降"
    if delta > 0.005:
        return "上升"
    return "基本持平"


def _route_display(route: Mapping[str, Any] | None) -> str:
    if not route:
        return "全线"
    rid = _clean_text(route.get("id"))
    name = _clean_text(route.get("name"))
    if name and name != rid:
        return f"{name}（{rid}）" if rid else name
    return rid or "未命名巷道"


def _route_metrics(route: Mapping[str, Any]) -> dict[str, Any]:
    points = route.get("points") or []
    length = 0.0
    for first, second in zip(points, points[1:]):
        length += math.hypot(second[0] - first[0], second[1] - first[1])
    has_points = bool(points)
    start_z = points[0][2] if has_points else None
    end_z = points[-1][2] if has_points else None
    delta_h = (end_z - start_z) if has_points and start_z is not None and end_z is not None else None
    return {
        "id": route["id"],
        "name": route["name"],
        "points": points,
        "length": length if has_points else None,
        "start_z": start_z,
        "end_z": end_z,
        "delta_h": delta_h,
    }


def _point_at_chainage(points: Sequence[Sequence[float]], chainage: float | None) -> tuple[float, float, float] | None:
    """沿中线水平投影里程线性插值，返回三维点。"""
    if not points:
        return None
    if chainage is None or chainage <= 0:
        first = points[0]
        return (float(first[0]), float(first[1]), float(first[2]))
    accumulated = 0.0
    for first, second in zip(points, points[1:]):
        segment = math.hypot(second[0] - first[0], second[1] - first[1])
        if segment > 0 and accumulated + segment >= chainage - 1e-12:
            ratio = (chainage - accumulated) / segment
            return (
                float(first[0] + (second[0] - first[0]) * ratio),
                float(first[1] + (second[1] - first[1]) * ratio),
                float(first[2] + (second[2] - first[2]) * ratio),
            )
        accumulated += segment
    last = points[-1]
    return (float(last[0]), float(last[1]), float(last[2]))


def _normalize_scene(scene: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(scene, Mapping):
        raise TypeError("scene 必须是字典")

    routes: list[dict[str, Any]] = []
    route_by_id: dict[str, dict[str, Any]] = {}
    seen_routes: set[str] = set()
    for index, raw in enumerate(_as_list(scene.get("routes"))):
        if not isinstance(raw, Mapping):
            continue
        rid = _clean_text(raw.get("id")) or f"R{index + 1:02d}"
        if rid in seen_routes:
            continue
        seen_routes.add(rid)
        points = [point for point in (_as_point(item) for item in _as_list(raw.get("points"))) if point]
        route = {
            "id": rid,
            "name": _clean_text(raw.get("name")) or rid,
            "points": points,
        }
        routes.append(route)
        route_by_id[rid] = route

    sections: list[dict[str, Any]] = []
    seen_sections: set[str] = set()
    for index, raw in enumerate(_as_list(scene.get("sections"))):
        if not isinstance(raw, Mapping):
            continue
        sid = _clean_text(raw.get("id")) or f"S{index + 1:02d}"
        if sid in seen_sections:
            continue
        seen_sections.add(sid)
        route_id = _clean_text(raw.get("route"))
        chainage = _finite(raw.get("s"))
        pos = _as_point(raw.get("pos"))
        if pos is None and route_id in route_by_id and chainage is not None:
            pos = _point_at_chainage(route_by_id[route_id]["points"], chainage)
        sections.append(
            {
                "id": sid,
                "route": route_id,
                "s": chainage,
                "width": _finite(raw.get("width")),
                "height": _finite(raw.get("height")),
                "pos": pos,
            }
        )

    temps: list[dict[str, Any]] = []
    seen_temps: set[str] = set()
    for index, raw in enumerate(_as_list(scene.get("temps"))):
        if not isinstance(raw, Mapping):
            continue
        tid = _clean_text(raw.get("id")) or f"T{index + 1:02d}"
        if tid in seen_temps:
            continue
        seen_temps.add(tid)
        temps.append(
            {
                "id": tid,
                "name": _clean_text(raw.get("name")) or "未注明部位",
                "temp": _finite(raw.get("temp")),
                "abnormal": bool(raw.get("abnormal", False)),
                "pos": _as_point(raw.get("pos")),
            }
        )

    portal = _as_point(scene.get("portal")) or (0.0, 0.0, 0.0)
    return {
        "demo": bool(scene.get("demo", True)),
        "epoch": _clean_text(scene.get("epoch")) or "未注明",
        "portal": portal,
        "routes": routes,
        "route_by_id": route_by_id,
        "sections": sections,
        "section_by_id": {item["id"]: item for item in sections},
        "temps": temps,
        "temp_by_id": {item["id"]: item for item in temps},
    }


def _resolve_scope(routes: list[dict[str, Any]], requested: Any) -> dict[str, Any]:
    raw = _clean_text(requested)
    lowered = raw.casefold()
    all_scope = lowered in {"all", "*", "全部", "全线", "全线范围"}
    if all_scope:
        selected = list(routes)
    elif raw:
        selected = [
            route
            for route in routes
            if route["id"].casefold() == lowered
            or route["name"].casefold() == lowered
            or f"{route['id']} {route['name']}".casefold() == lowered
        ]
        if not selected:
            LOGGER.warning("route=%r 未在场景中找到，退回到第一条巷道", raw)
            selected = routes[:1]
    else:
        selected = routes[:1]

    primary = selected[0] if selected else None
    if all_scope or (not selected and not routes):
        label = "全线"
        slug = "全线"
    elif selected:
        label = _route_display(primary)
        slug = _clean_text(primary.get("id")) or "巷道"
    else:
        label = "全线"
        slug = "全线"
    return {
        "all": all_scope,
        "routes": selected,
        "primary": primary,
        "label": label,
        "slug": slug,
        "requested": raw,
    }


def _normalize_targets(targets: Any, scene: Mapping[str, Any]) -> list[str]:
    if targets is None:
        supplied: list[Any] = []
    elif isinstance(targets, str):
        supplied = [targets]
    elif isinstance(targets, Sequence) and not isinstance(targets, (bytes, bytearray)):
        supplied = list(targets)
    else:
        supplied = [targets]
    known = (
        {route["id"] for route in scene["routes"]}
        | {item["id"] for item in scene["sections"]}
        | {item["id"] for item in scene["temps"]}
    )
    result: list[str] = []
    for item in supplied:
        text = _clean_text(item)
        if text and text in known and text not in result:
            result.append(text)
    return result


def _target_sets(scene: Mapping[str, Any], targets: list[str]) -> tuple[set[str], set[str], set[str]]:
    target_set = set(targets)
    section_ids = {item["id"] for item in scene["sections"] if item["id"] in target_set}
    temp_ids = {item["id"] for item in scene["temps"] if item["id"] in target_set}
    route_ids = {item["id"] for item in scene["routes"] if item["id"] in target_set}
    return section_ids, temp_ids, route_ids


def _scope_sections(scene: Mapping[str, Any], scope: Mapping[str, Any]) -> list[dict[str, Any]]:
    if scope.get("all"):
        return list(scene["sections"])
    route_ids = {route["id"] for route in scope.get("routes", [])}
    return [item for item in scene["sections"] if item["route"] in route_ids]


def _scope_routes(scene: Mapping[str, Any], scope: Mapping[str, Any]) -> list[dict[str, Any]]:
    if scope.get("all"):
        return list(scene["routes"])
    return list(scope.get("routes", []))


def _join_limited(items: Sequence[str], limit: int = 4) -> str:
    values = [str(item) for item in items if str(item)]
    if not values:
        return "无"
    if len(values) <= limit:
        return "、".join(values)
    return "、".join(values[:limit]) + f" 等 {len(values)} 个"


# ---------------------------------------------------------------------------
# 预设与渲染数据包
# ---------------------------------------------------------------------------


def _load_layouts() -> dict[str, Any]:
    with MAP_LAYOUTS_PATH.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    layouts = data.get("layouts")
    if not isinstance(layouts, dict) or any(kind not in layouts for kind in MAP_KINDS):
        raise RuntimeError("地图布局预设缺少 M01/M02/M03 三套参数")
    return data


def _nice_step(raw: float) -> float:
    raw = max(abs(float(raw)), 1e-9)
    power = 10.0 ** math.floor(math.log10(raw))
    for multiple in (1.0, 2.0, 2.5, 5.0, 10.0):
        if raw <= multiple * power + 1e-12:
            return multiple * power
    return 10.0 * power


def _nice_floor(raw: float) -> float:
    raw = max(abs(float(raw)), 1e-9)
    power = 10.0 ** math.floor(math.log10(raw))
    result = power
    for multiple in (1.0, 2.0, 2.5, 5.0, 10.0):
        if multiple * power <= raw + 1e-12:
            result = multiple * power
    return result


def _chainage_ticks(
    routes: Sequence[Mapping[str, Any]], total_routes: int
) -> list[dict[str, Any]]:
    ticks: list[dict[str, Any]] = []
    multiple = total_routes > 1
    for route in routes:
        points = route.get("points") or []
        if len(points) < 2:
            continue
        metrics = _route_metrics(route)
        total = metrics.get("length") or 0.0
        if total <= 1e-9:
            continue
        step = _nice_step(total / 5.0)
        values = [0.0]
        current = step
        while current < total - step * 0.12:
            values.append(current)
            current += step
        if abs(values[-1] - total) > 1e-9:
            values.append(total)
        for value in values:
            point = _point_at_chainage(points, value)
            if point is None:
                continue
            label = f"{_fmt_compact(value)} m"
            if multiple:
                label = f"{route['id']} {label}"
            ticks.append({"s": value, "x": point[0], "y": point[1], "label": label})
    return ticks


def _summary_lines(
    scene: Mapping[str, Any],
    kind: str,
    scope: Mapping[str, Any],
    targets: list[str],
    scope_routes: Sequence[Mapping[str, Any]],
    scope_sections: Sequence[Mapping[str, Any]],
) -> list[str]:
    epoch = scene["epoch"]
    temps = scene["temps"]
    abrupt = sum(1 for item in temps if item["abnormal"])
    lines: list[str] = []
    if kind == "M01":
        lines.append(f"数据期次：{epoch}")
        lines.append(f"分析范围：{scope['label']}")
        if scope_routes:
            if len(scope_routes) == 1:
                metrics = _route_metrics(scope_routes[0])
                lines.append(f"巷道：{_route_display(scope_routes[0])}")
                lines.append(f"水平长度：{_fmt(metrics['length'])} m")
                lines.append(
                    f"起终点高差：{_fmt(metrics['delta_h'], 2, '—')} m"
                    if metrics["delta_h"] is None
                    else f"起终点高差：{metrics['delta_h']:+.2f} m（{_direction(metrics['delta_h'])}）"
                )
            else:
                total_length = sum((_route_metrics(item)["length"] or 0.0) for item in scope_routes)
                lines.append(f"巷道：{len(scope_routes)} 条，累计水平长 {total_length:.2f} m")
        lines.append(f"已测断面：{len(scope_sections)} 个；测温点：{len(temps)} 个（异常 {abrupt} 个）")
        lines.append(f"重点关注：{_join_limited(targets)}" if targets else "重点关注：未指定")
        lines.append("入口：地面拱门（井口）")
        lines.append("底图：模拟场景数据；坐标：局部米制 E / N / H")
    elif kind == "M02":
        lines.append(f"分析范围：{scope['label']}")
        total_length = sum((_route_metrics(item)["length"] or 0.0) for item in scope_routes)
        lines.append(f"巷道水平长度：{total_length:.2f} m")
        lines.append(f"已测断面：{len(scope_sections)} 个")
        widths = [(item["id"], item["width"]) for item in scope_sections if item["width"] is not None]
        heights = [(item["id"], item["height"]) for item in scope_sections if item["height"] is not None]
        if widths:
            minimum = min(value for _, value in widths)
            ids = [item_id for item_id, value in widths if abs(value - minimum) < 1e-9]
            lines.append(f"最小净宽：{minimum:.2f} m（{_join_limited(ids)}）")
        else:
            lines.append("最小净宽：暂无数据")
        if heights:
            minimum = min(value for _, value in heights)
            ids = [item_id for item_id, value in heights if abs(value - minimum) < 1e-9]
            lines.append(f"最小净高：{minimum:.2f} m（{_join_limited(ids)}）")
        else:
            lines.append("最小净高：暂无数据")
        target_sections = [item for item in scope_sections if item["id"] in set(targets)]
        for item in target_sections[:3]:
            lines.append(
                f"重点：{item['id']}｜里程 {_fmt(item['s'], 1)} m｜"
                f"净宽 {_fmt(item['width'])} m｜净高 {_fmt(item['height'])} m"
            )
        if len(target_sections) > 3:
            lines.append(f"另有 {len(target_sections) - 3} 个重点断面，详见报告表格。")
        if not target_sections:
            lines.append("重点断面：未指定（图面展示全部已测断面）")
    else:
        lines.append(f"数据期次：{epoch}")
        lines.append(f"测温点数：{len(temps)} 个")
        lines.append(f"异常点数：{abrupt} 个（按 abnormal 标记）")
        temps_with_value = [item for item in temps if item["temp"] is not None]
        if temps_with_value:
            highest = max(item["temp"] for item in temps_with_value)
            ids = [item["id"] for item in temps_with_value if abs(item["temp"] - highest) < 1e-9]
            lines.append(f"最高温度：{highest:.1f} ℃（{_join_limited(ids)}）")
        else:
            lines.append("最高温度：暂无数据")
        lines.append(f"重点关注：{_join_limited(targets)}" if targets else "重点关注：未指定")
        lines.append("说明：异常状态取自场景标记，不另行推算阈值。")
    return lines


def _select_report_map_kind(
    scene: Mapping[str, Any], scope: Mapping[str, Any], targets: list[str], answer: str
) -> str:
    section_ids, temp_ids, _ = _target_sets(scene, targets)
    if section_ids and temp_ids:
        return "M01"
    if section_ids:
        return "M02"
    if temp_ids:
        return "M03"
    text = answer or ""
    thermal_words = ("测温", "温度", "热异常", "最高温", "异常点", "热像", "热红外")
    section_words = ("断面", "净宽", "净高", "净空", "最窄", "拱顶")
    has_thermal = any(word in text for word in thermal_words)
    has_section = any(word in text for word in section_words)
    if has_thermal and not has_section:
        return "M03"
    if has_section and not has_thermal:
        return "M02"
    if has_section and has_thermal:
        return "M01"
    # 无文字线索时，若场景测温点更丰富则用热异常图，否则用综合平面图。
    if scene["temps"] and not scene["sections"]:
        return "M03"
    if scene["sections"] and not scene["temps"]:
        return "M02"
    return "M01"


def _compute_extent(
    kind: str,
    scene: Mapping[str, Any],
    scope: Mapping[str, Any],
    preset: Mapping[str, Any],
    drawable_sections: Sequence[Mapping[str, Any]],
    ticks: Sequence[Mapping[str, Any]],
) -> list[float]:
    points: list[tuple[float, float]] = [(scene["portal"][0], scene["portal"][1])]
    if kind in ("M01", "M02"):
        for route in scene["routes"]:
            points.extend((point[0], point[1]) for point in route["points"])
        points.extend((item["pos"][0], item["pos"][1]) for item in drawable_sections if item.get("pos"))
        if kind == "M01":
            points.extend(
                (item["pos"][0], item["pos"][1]) for item in scene["temps"] if item.get("pos")
            )
        if kind == "M02":
            points.extend((item["x"], item["y"]) for item in ticks)
    elif kind == "M03":
        points.extend((item["pos"][0], item["pos"][1]) for item in scene["temps"] if item.get("pos"))

    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    xmin, xmax = min(xs), max(xs)
    ymin, ymax = min(ys), max(ys)
    center_x = (xmin + xmax) / 2.0
    center_y = (ymin + ymax) / 2.0
    padding = float(preset.get("extent_padding_ratio", 0.15))
    min_span = float(preset.get("min_span_m", 20.0))
    width = max((xmax - xmin) * (1.0 + 2.0 * padding), min_span)
    height = max((ymax - ymin) * (1.0 + 2.0 * padding), min_span)
    frame = preset["map_frame"]
    aspect = float(frame["width_mm"]) / max(float(frame["height_mm"]), 1e-9)
    if width / height < aspect:
        width = height * aspect
    else:
        height = width / aspect
    return [
        center_x - width / 2.0,
        center_y - height / 2.0,
        center_x + width / 2.0,
        center_y + height / 2.0,
    ]


def _build_render_payload(
    scene: Mapping[str, Any],
    scope: Mapping[str, Any],
    kind: str,
    preset: Mapping[str, Any],
    targets: list[str],
    answer: str,
) -> dict[str, Any]:
    target_sections, target_temps, _ = _target_sets(scene, targets)
    scope_sections = _scope_sections(scene, scope)
    scope_routes = _scope_routes(scene, scope)
    active_route_ids = {route["id"] for route in scope_routes}
    drawable_sections = [item for item in scope_sections if item.get("pos")]

    routes_payload: list[dict[str, Any]] = []
    if kind in ("M01", "M02"):
        for route in scene["routes"]:
            role = "active" if route["id"] in active_route_ids else "context"
            label = route["id"] if route["name"] == route["id"] else f"{route['id']} {route['name']}"
            routes_payload.append(
                {
                    "id": route["id"],
                    "name": route["name"],
                    "role": role,
                    "points": [list(point) for point in route["points"]],
                    "label": label,
                }
            )

    sections_payload: list[dict[str, Any]] = []
    if kind in ("M01", "M02"):
        for item in drawable_sections:
            emphasis = item["id"] in target_sections
            pos = item["pos"]
            if kind == "M02" and item["s"] is not None:
                label = f"{item['id']} · {item['s']:.1f} m"
            elif emphasis and item["s"] is not None:
                label = f"{item['id']} · {item['s']:.1f} m"
            else:
                label = item["id"]
            sections_payload.append(
                {
                    "id": item["id"],
                    "route": item["route"],
                    "s": item["s"],
                    "width": item["width"],
                    "height": item["height"],
                    "pos": list(pos),
                    "x": pos[0],
                    "y": pos[1],
                    "z": pos[2],
                    "emphasis": emphasis,
                    "label": label,
                }
            )

    temps_payload: list[dict[str, Any]] = []
    if kind in ("M01", "M03"):
        with_value = [item["temp"] for item in scene["temps"] if item["temp"] is not None]
        highest = max(with_value) if with_value else None
        for item in scene["temps"]:
            if not item.get("pos"):
                continue
            pos = item["pos"]
            is_max = highest is not None and item["temp"] is not None and abs(item["temp"] - highest) < 1e-9
            emphasis = item["id"] in target_temps or (kind == "M03" and is_max)
            if item["temp"] is None:
                label = f"{item['id']} 温度未知"
            else:
                label = f"{item['id']} {item['temp']:.1f}℃"
            temps_payload.append(
                {
                    "id": item["id"],
                    "name": item["name"],
                    "temp": item["temp"],
                    "abnormal": item["abnormal"],
                    "pos": list(pos),
                    "x": pos[0],
                    "y": pos[1],
                    "z": pos[2],
                    "emphasis": emphasis,
                    "is_max": is_max,
                    "label": label,
                }
            )

    ticks = _chainage_ticks(scope_routes, len(scope_routes)) if kind == "M02" else []
    extent = _compute_extent(kind, scene, scope, preset, drawable_sections, ticks)
    scale_length = _nice_floor((extent[2] - extent[0]) * 0.2)

    empty_note = ""
    if kind == "M02":
        has_route = any(len(item["points"]) >= 2 for item in routes_payload if item["role"] == "active")
        if not has_route and not sections_payload:
            empty_note = "暂无巷道中线或断面数据"
        elif not sections_payload:
            empty_note = "暂无已测断面数据"
    elif kind == "M03" and not temps_payload:
        empty_note = "暂无测温数据"
    elif kind == "M01":
        has_any = any(len(item["points"]) >= 2 for item in routes_payload) or sections_payload or temps_payload
        if not has_any:
            empty_note = "暂无空间数据"

    sidebar_legend = []
    for entry in preset.get("legend", []):
        sidebar_legend.append(
            {"symbol": entry["symbol"], "glyph": entry["glyph"], "label": entry["label"]}
        )
    summary_lines = _summary_lines(scene, kind, scope, targets, scope_routes, scope_sections)

    return {
        "kind": kind,
        "title": preset["title"],
        "subtitle": f"模拟矿井 · 分析范围：{scope['label']} · 数据期次：{scene['epoch']}",
        "epoch": scene["epoch"],
        "scope_label": scope["label"],
        "scope_slug": scope["slug"],
        "portal": list(scene["portal"]),
        "extent": extent,
        "scale_length_m": scale_length,
        "routes": routes_payload,
        "sections": sections_payload,
        "temps": temps_payload,
        "chainage_ticks": ticks,
        "empty_note": empty_note,
        "sidebar": {
            "heading": preset["sidebar"].get("heading", "图例与概览"),
            "summary_title": preset["sidebar"].get("summary_title", "概览"),
            "legend": sidebar_legend,
            "summary_lines": summary_lines,
        },
        "preset": preset,
    }


# ---------------------------------------------------------------------------
# 文本折行（与简版 Matplotlib 图面共用）
# ---------------------------------------------------------------------------


def _char_units(char: str) -> int:
    if char == "\t":
        return 4
    return 2 if unicodedata.east_asian_width(char) in "WFA" else 1


def _wrap_text(text: Any, max_units: float) -> list[str]:
    limit = max(6, int(max_units))
    lines: list[str] = []
    for paragraph in str(text).splitlines() or [""]:
        tokens = re.findall(r"[A-Za-z0-9_.:/%+\-℃]+|.", paragraph)
        current = ""
        used = 0
        for token in tokens:
            width = sum(_char_units(ch) for ch in token)
            if current and used + width > limit:
                lines.append(current.rstrip())
                current = ""
                used = 0
                if token.isspace():
                    continue
            if width > limit:
                for ch in token:
                    char_width = _char_units(ch)
                    if current and used + char_width > limit:
                        lines.append(current.rstrip())
                        current = ""
                        used = 0
                    current += ch
                    used += char_width
                continue
            current += token
            used += width
        lines.append(current.rstrip())
    while lines and not lines[-1]:
        lines.pop()
    return lines or [""]


# ---------------------------------------------------------------------------
# Matplotlib Agg 中文简版制图
# ---------------------------------------------------------------------------


def _matplotlib_font_family(matplotlib_module: Any) -> str:
    from matplotlib import font_manager

    windows_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    candidates = [
        windows_fonts / "msyh.ttc",
        windows_fonts / "msyhbd.ttc",
        windows_fonts / "simhei.ttf",
        windows_fonts / "Deng.ttf",
        windows_fonts / "simsun.ttc",
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
        Path("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc"),
        Path("/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf"),
        Path("/System/Library/Fonts/PingFang.ttc"),
        Path("/System/Library/Fonts/STHeiti Medium.ttc"),
    ]
    for path in candidates:
        if path.exists():
            try:
                font_manager.fontManager.addfont(str(path))
            except Exception:
                pass
    available = {font.name for font in font_manager.fontManager.ttflist}
    for family in _FONT_PREFERENCE:
        if family in available:
            return family
    return "DejaVu Sans"


def _mpl_legend_color(symbol: str, colors: Mapping[str, str]) -> str:
    return {
        "portal": colors["portal"],
        "route_active": colors["route"],
        "route_context": colors["route_context"],
        "section": colors["section"],
        "section_target": colors["target_dark"],
        "mileage": colors["muted"],
        "temp": colors["normal_dark"],
        "temp_abnormal": colors["abnormal"],
        "temp_emphasis": colors["high_dark"],
    }.get(symbol, colors["ink"])


def _mpl_line_height_mm(size_pt: float, factor: float = 1.62) -> float:
    return float(size_pt) * 0.352778 * factor


def _mpl_text_units(width_mm: float, size_pt: float) -> float:
    return float(width_mm) / (float(size_pt) * 0.352778 * 0.5) * 0.93


def _mpl_fig_text(
    fig: Any,
    text: str,
    x_mm: float,
    y_mm: float,
    page_w: float,
    page_h: float,
    **kwargs: Any,
) -> Any:
    return fig.text(x_mm / page_w, 1.0 - y_mm / page_h, text, **kwargs)


def _render_matplotlib(
    payload: Mapping[str, Any], png_path: Path, pdf_path: Path
) -> str:
    try:
        import matplotlib

        matplotlib.use("Agg", force=True)
        from matplotlib import rc_context
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
        from matplotlib.lines import Line2D
        from matplotlib.patches import FancyBboxPatch, Polygon, Rectangle
        from matplotlib.ticker import FuncFormatter, MaxNLocator
        from matplotlib import patheffects
    except Exception as exc:  # pragma: no cover - 环境缺依赖时给出明确错误
        raise RuntimeError(
            "Matplotlib Agg 不可用，无法生成简版制图；请安装 matplotlib 或配置 QGIS Python"
        ) from exc

    preset = payload["preset"]
    colors = preset["colors"]
    page = preset["page"]
    width_mm = float(page["width_mm"])
    height_mm = float(page["height_mm"])
    dpi = float(preset.get("png_dpi", 200))
    family = _matplotlib_font_family(matplotlib)
    if family == "DejaVu Sans":
        LOGGER.warning("未找到可用中文字体，Matplotlib 简版制图可能出现缺字")

    rc = {
        "font.family": "sans-serif",
        "font.sans-serif": [family, "DejaVu Sans"],
        "axes.unicode_minus": False,
        "pdf.fonttype": 42,
        "ps.fonttype": 42,
        "figure.facecolor": colors["page"],
        "savefig.facecolor": colors["page"],
        "text.color": colors["ink"],
    }

    with rc_context(rc):
        fig = Figure(
            figsize=(width_mm / 25.4, height_mm / 25.4),
            dpi=dpi,
            facecolor=colors["page"],
        )
        canvas = FigureCanvasAgg(fig)
        fig._mine_canvas = canvas  # type: ignore[attr-defined]
        fig.set_layout_engine("none")

        _mpl_header(fig, payload, preset, Line2D, Rectangle)
        _mpl_footer(fig, payload, preset, Line2D)
        _mpl_sidebar(fig, payload, preset, Rectangle)
        _mpl_map(
            fig,
            payload,
            preset,
            Rectangle,
            FancyBboxPatch,
            Polygon,
            Line2D,
            MaxNLocator,
            FuncFormatter,
            patheffects,
        )

        metadata_png = {
            "Title": f"{payload['title']}（模拟数据）",
            "Author": "模拟矿井平台",
            "Description": "模拟数据 · 简版制图",
            "Software": "Matplotlib Agg（中文简版制图）",
        }
        metadata_pdf = {
            "Title": f"{payload['title']}（模拟数据）",
            "Author": "模拟矿井平台",
            "Subject": "模拟数据 · 简版制图",
            "Keywords": "模拟矿井, 模拟数据, Matplotlib Agg, 简版制图",
            "Creator": "模拟矿井平台 · Matplotlib Agg（简版制图）",
        }
        fig.savefig(
            str(png_path),
            format="png",
            dpi=dpi,
            facecolor=colors["page"],
            edgecolor="none",
            metadata=metadata_png,
        )
        fig.savefig(
            str(pdf_path),
            format="pdf",
            dpi=dpi,
            facecolor=colors["page"],
            edgecolor="none",
            metadata=metadata_pdf,
        )
    return family


def _mpl_header(
    fig: Any,
    payload: Mapping[str, Any],
    preset: Mapping[str, Any],
    Line2D: Any,
    Rectangle: Any,
) -> None:
    colors = preset["colors"]
    header = preset["header"]
    page = preset["page"]
    width = float(page["width_mm"])
    height = float(page["height_mm"])
    margin = float(preset["margin_mm"])

    fig.add_artist(
        Rectangle(
            (0.0, 1.0 - 2.2 / height),
            1.0,
            2.2 / height,
            transform=fig.transFigure,
            facecolor=colors["accent"],
            edgecolor="none",
            zorder=20,
        )
    )
    _mpl_fig_text(
        fig,
        header["eyebrow"],
        margin,
        float(header["eyebrow_y_mm"]),
        width,
        height,
        fontsize=float(header["eyebrow_size_pt"]),
        fontweight="bold",
        color=colors["muted"],
        ha="left",
        va="top",
    )
    _mpl_fig_text(
        fig,
        payload.get("title", preset["title"]),
        margin,
        float(header["title_y_mm"]),
        width,
        height,
        fontsize=float(header["title_size_pt"]),
        fontweight="bold",
        color=colors["ink"],
        ha="left",
        va="top",
    )
    _mpl_fig_text(
        fig,
        payload.get("subtitle", ""),
        margin,
        float(header["subtitle_y_mm"]),
        width,
        height,
        fontsize=float(header["subtitle_size_pt"]),
        color=colors["muted"],
        ha="left",
        va="top",
    )
    meta_size = float(header["meta_size_pt"])
    meta_y = float(header["meta_y_mm"])
    gap = float(header["meta_line_gap_mm"])
    _mpl_fig_text(
        fig,
        f"数据期次：{payload.get('epoch', '未注明')}",
        width - margin,
        meta_y,
        width,
        height,
        fontsize=meta_size,
        fontweight="bold",
        color=colors["ink"],
        ha="right",
        va="top",
    )
    _mpl_fig_text(
        fig,
        f"分析范围：{payload.get('scope_label', '全线')}",
        width - margin,
        meta_y + gap,
        width,
        height,
        fontsize=meta_size,
        color=colors["muted"],
        ha="right",
        va="top",
    )
    rule_y = float(header["rule_y_mm"])
    fig.add_artist(
        Line2D(
            [margin / width, (width - margin) / width],
            [1.0 - rule_y / height, 1.0 - rule_y / height],
            transform=fig.transFigure,
            color=colors["rule"],
            linewidth=0.7,
            zorder=21,
        )
    )
    fig.add_artist(
        Rectangle(
            (margin / width, 1.0 - (rule_y + 0.55) / height),
            28.0 / width,
            0.95 / height,
            transform=fig.transFigure,
            facecolor=colors["accent"],
            edgecolor="none",
            zorder=22,
        )
    )


def _mpl_footer(
    fig: Any,
    payload: Mapping[str, Any],
    preset: Mapping[str, Any],
    Line2D: Any,
) -> None:
    colors = preset["colors"]
    footer = preset["footer"]
    page = preset["page"]
    width = float(page["width_mm"])
    height = float(page["height_mm"])
    margin = float(preset["margin_mm"])
    rule_y = float(footer["rule_y_mm"])
    text_y = float(footer["text_y_mm"])
    note_y = float(footer["note_y_mm"])
    size = float(footer["size_pt"])
    note_size = float(footer["note_size_pt"])
    fig.add_artist(
        Line2D(
            [margin / width, (width - margin) / width],
            [1.0 - rule_y / height, 1.0 - rule_y / height],
            transform=fig.transFigure,
            color=colors["rule"],
            linewidth=0.65,
            zorder=21,
        )
    )
    _mpl_fig_text(
        fig,
        "模拟数据 · 简版制图",
        margin,
        text_y,
        width,
        height,
        fontsize=size,
        fontweight="bold",
        color=colors["accent"],
        ha="left",
        va="top",
    )
    _mpl_fig_text(
        fig,
        f"Matplotlib Agg 中文回退 · 数据期次：{payload.get('epoch', '未注明')} · "
        "坐标：局部米制（东 E / 北 N / 高程 H）",
        margin,
        note_y,
        width,
        height,
        fontsize=note_size,
        color=colors["muted"],
        ha="left",
        va="top",
    )
    _mpl_fig_text(
        fig,
        "模拟矿井平台 · 首版",
        width - margin,
        text_y,
        width,
        height,
        fontsize=size,
        color=colors["muted"],
        ha="right",
        va="top",
    )


def _mpl_sidebar(
    fig: Any,
    payload: Mapping[str, Any],
    preset: Mapping[str, Any],
    Rectangle: Any,
) -> None:
    colors = preset["colors"]
    sidebar = preset["sidebar"]
    left = float(sidebar["left_mm"])
    top = float(sidebar["top_mm"])
    width = float(sidebar["width_mm"])
    height = float(sidebar["height_mm"])
    padding = float(sidebar["padding_mm"])
    page = preset["page"]
    page_w = float(page["width_mm"])
    page_h = float(page["height_mm"])
    ax = fig.add_axes(
        [left / page_w, 1.0 - (top + height) / page_h, width / page_w, height / page_h],
        facecolor=colors["panel"],
        zorder=10,
    )
    ax.set_xlim(0.0, width)
    ax.set_ylim(height, 0.0)
    ax.set_xticks([])
    ax.set_yticks([])
    for spine in ax.spines.values():
        spine.set_color(colors["panel_border"])
        spine.set_linewidth(0.7)
    ax.add_patch(Rectangle((0.0, 0.0), width, 1.15, facecolor=colors["accent"], edgecolor="none"))

    x = padding
    inner_width = width - 2.0 * padding
    y = padding + 1.3
    heading_size = float(sidebar["heading_size_pt"])
    ax.text(
        x,
        y,
        sidebar.get("heading", "图例与概览"),
        fontsize=heading_size,
        fontweight="bold",
        color=colors["ink"],
        ha="left",
        va="top",
    )
    y += _mpl_line_height_mm(heading_size) * 1.3 + 0.7
    ax.plot([x, x + inner_width], [y, y], color=colors["rule"], linewidth=0.7, solid_capstyle="butt")
    y += 1.8

    body_size = float(sidebar["body_size_pt"])
    line_h = _mpl_line_height_mm(body_size)
    text_units = _mpl_text_units(inner_width - 5.2, body_size)
    for entry in payload.get("sidebar", {}).get("legend", []):
        glyph = str(entry.get("glyph", "•"))
        label_lines = _wrap_text(entry.get("label", ""), text_units)
        block_h = max(1, len(label_lines)) * line_h
        symbol_color = _mpl_legend_color(str(entry.get("symbol", "")), colors)
        ax.text(
            x,
            y,
            glyph,
            fontsize=body_size + 0.4,
            fontweight="bold",
            color=symbol_color,
            ha="left",
            va="top",
        )
        ax.text(
            x + 5.2,
            y,
            "\n".join(label_lines),
            fontsize=body_size,
            color=colors["ink"],
            ha="left",
            va="top",
            linespacing=1.38,
        )
        y += block_h + 1.05

    y += 1.6
    sub_size = float(sidebar["subheading_size_pt"])
    ax.text(
        x,
        y,
        sidebar.get("summary_title", "概览"),
        fontsize=sub_size,
        fontweight="bold",
        color=colors["accent"],
        ha="left",
        va="top",
    )
    y += _mpl_line_height_mm(sub_size) * 1.3 + 0.8

    summary_units = _mpl_text_units(inner_width, body_size)
    wrapped: list[str] = []
    for line in payload.get("sidebar", {}).get("summary_lines", []):
        wrapped.extend(_wrap_text(line, summary_units))
    available_lines = max(1, int((height - padding - y) / line_h))
    if len(wrapped) > available_lines:
        wrapped = wrapped[:available_lines]
        if wrapped:
            wrapped[-1] = wrapped[-1].rstrip("…") + "…"
    if wrapped:
        ax.text(
            x,
            y,
            "\n".join(wrapped),
            fontsize=body_size,
            color=colors["ink"],
            ha="left",
            va="top",
            linespacing=1.44,
        )


def _route_label_anchor(points: Sequence[Sequence[float]], fraction: float) -> tuple[float, float] | None:
    total = 0.0
    for first, second in zip(points, points[1:]):
        total += math.hypot(second[0] - first[0], second[1] - first[1])
    if total <= 0:
        return None
    point = _point_at_chainage(points, total * fraction)
    return (point[0], point[1]) if point else None


_MPL_POINT_CANDIDATES = (
    (8.0, 8.0, "left", "bottom"),
    (-8.0, 8.0, "right", "bottom"),
    (8.0, -10.0, "left", "top"),
    (-8.0, -10.0, "right", "top"),
    (14.0, 20.0, "left", "bottom"),
    (-14.0, 20.0, "right", "bottom"),
    (14.0, -23.0, "left", "top"),
    (-14.0, -23.0, "right", "top"),
    (20.0, 34.0, "left", "bottom"),
    (-20.0, 34.0, "right", "bottom"),
    (20.0, -37.0, "left", "top"),
    (-20.0, -37.0, "right", "top"),
    (28.0, 50.0, "left", "bottom"),
    (-28.0, 50.0, "right", "bottom"),
    (28.0, -53.0, "left", "top"),
    (-28.0, -53.0, "right", "top"),
)

_MPL_TICK_CANDIDATES = (
    (5.0, 4.0, "left", "bottom"),
    (-5.0, 4.0, "right", "bottom"),
    (5.0, -6.0, "left", "top"),
    (-5.0, -6.0, "right", "top"),
    (10.0, 12.0, "left", "bottom"),
    (-10.0, 12.0, "right", "bottom"),
    (10.0, -14.0, "left", "top"),
    (-10.0, -14.0, "right", "top"),
    (16.0, 24.0, "left", "bottom"),
    (-16.0, 24.0, "right", "bottom"),
    (16.0, -27.0, "left", "top"),
    (-16.0, -27.0, "right", "top"),
)


def _mpl_rects_overlap(first: Sequence[float], second: Sequence[float], gap: float = 1.0) -> bool:
    return not (
        first[2] + gap <= second[0]
        or second[2] + gap <= first[0]
        or first[3] + gap <= second[1]
        or second[3] + gap <= first[1]
    )


def _mpl_place_label(
    ax: Any,
    text: str,
    point: tuple[float, float],
    fontsize: float,
    bold: bool,
    candidates: Sequence[tuple[float, float, str, str]],
    occupied: list[tuple[float, float, float, float]],
    pt_to_px: float,
) -> tuple[float, float, str, str]:
    """在候选方位中选第一个不压盖已有标注/符号的位置，全部冲突时回退首选。"""
    units = sum(_char_units(ch) for ch in str(text))
    width_px = (units * 0.5 * fontsize * (1.14 if bold else 1.09) + 4.0) * pt_to_px
    height_px = (fontsize * 1.24 + 4.4) * pt_to_px
    anchor_x, anchor_y = ax.transData.transform((point[0], point[1]))
    bounds = ax.bbox
    chosen: tuple[float, float, str, str, tuple[float, float, float, float]] | None = None
    for dx, dy, ha, va in candidates:
        x0 = anchor_x + dx * pt_to_px - (width_px if ha == "right" else 0.0)
        y0 = anchor_y + dy * pt_to_px - (height_px if va == "top" else 0.0)
        rect = (x0, y0, x0 + width_px, y0 + height_px)
        if (
            rect[0] < bounds.x0 + 2.5
            or rect[1] < bounds.y0 + 2.5
            or rect[2] > bounds.x1 - 2.5
            or rect[3] > bounds.y1 - 2.5
        ):
            continue
        if any(_mpl_rects_overlap(rect, other, 1.0) for other in occupied):
            continue
        chosen = (dx, dy, ha, va, rect)
        break
    if chosen is None:
        dx, dy, ha, va = candidates[0]
        x0 = anchor_x + dx * pt_to_px - (width_px if ha == "right" else 0.0)
        y0 = anchor_y + dy * pt_to_px - (height_px if va == "top" else 0.0)
        chosen = (dx, dy, ha, va, (x0, y0, x0 + width_px, y0 + height_px))
    occupied.append(chosen[4])
    return chosen[0], chosen[1], chosen[2], chosen[3]


def _mpl_draw_data_layers(
    fig: Any,
    ax: Any,
    payload: Mapping[str, Any],
    preset: Mapping[str, Any],
    colors: Mapping[str, str],
) -> None:
    """先画线、符号，再按估计包围盒贪心放置中文标注，避免标注重叠或裁切符号。"""
    kind = payload["kind"]
    specs: list[dict[str, Any]] = []
    occupied: list[tuple[float, float, float, float]] = []

    def add_spec(
        text: str,
        point: tuple[float, float],
        *,
        fontsize: float,
        bold: bool,
        color: str,
        boxstyle: str,
        pad: float,
        edge: str = "none",
        linewidth: float = 0.0,
        alpha: float = 0.92,
        priority: int = 50,
        portal: bool = False,
        tick: bool = False,
    ) -> None:
        specs.append(
            {
                "text": str(text),
                "point": point,
                "fontsize": float(fontsize),
                "bold": bool(bold),
                "color": color,
                "boxstyle": f"round,pad={pad}",
                "edge": edge,
                "linewidth": float(linewidth),
                "alpha": float(alpha),
                "priority": int(priority),
                "order": len(specs),
                "portal": bool(portal),
                "tick": bool(tick),
            }
        )

    context_routes = [item for item in payload.get("routes", []) if item.get("role") == "context"]
    active_routes = [item for item in payload.get("routes", []) if item.get("role") == "active"]
    for route in context_routes:
        points = route["points"]
        if len(points) < 2:
            continue
        xs = [point[0] for point in points]
        ys = [point[1] for point in points]
        ax.plot(
            xs,
            ys,
            color=colors["route_context"],
            linewidth=1.05,
            zorder=2,
            solid_capstyle="round",
        )
        anchor = _route_label_anchor(points, 0.5)
        if anchor and preset.get("show_route_names", True):
            add_spec(
                route["label"],
                anchor,
                fontsize=7.4,
                bold=False,
                color=colors["muted"],
                boxstyle="round",
                pad=1.5,
                alpha=0.84,
                priority=62,
            )
    for route in active_routes:
        points = route["points"]
        if len(points) < 2:
            continue
        xs = [point[0] for point in points]
        ys = [point[1] for point in points]
        ax.plot(
            xs,
            ys,
            color=colors["route_casing"],
            linewidth=4.3 if kind == "M01" else 3.8,
            zorder=3,
            solid_capstyle="round",
            solid_joinstyle="round",
        )
        ax.plot(
            xs,
            ys,
            color=colors["route"],
            linewidth=2.05 if kind == "M01" else 1.85,
            zorder=4,
            solid_capstyle="round",
            solid_joinstyle="round",
        )
        anchor = _route_label_anchor(points, 0.44)
        if anchor and preset.get("show_route_names", True):
            add_spec(
                route["label"],
                anchor,
                fontsize=8.4 if kind == "M01" else 8.0,
                bold=True,
                color=colors["ink"],
                boxstyle="round",
                pad=1.8,
                edge=colors["rule"],
                linewidth=0.45,
                alpha=0.94,
                priority=22,
            )

    # 符号统一置于标注层之上，彻底避免白底标签裁切圆点、三角形或五角星。
    for tick in payload.get("chainage_ticks", []):
        ax.scatter(
            [tick["x"]],
            [tick["y"]],
            marker="D",
            s=15,
            facecolors=colors["white"],
            edgecolors=colors["muted"],
            linewidths=0.65,
            zorder=20,
        )
        if tick.get("label"):
            add_spec(
                tick["label"],
                (tick["x"], tick["y"]),
                fontsize=6.8,
                bold=False,
                color=colors["muted"],
                boxstyle="round",
                pad=0.9,
                alpha=0.8,
                priority=60,
                tick=True,
            )

    ordinary_sections = [item for item in payload.get("sections", []) if not item.get("emphasis")]
    marked_sections = [item for item in payload.get("sections", []) if item.get("emphasis")]
    for item in ordinary_sections:
        ax.scatter(
            [item["x"]],
            [item["y"]],
            marker="o",
            s=38 if kind == "M01" else 32,
            facecolors=colors["section_fill"],
            edgecolors=colors["section"],
            linewidths=1.15,
            zorder=21,
        )
        add_spec(
            item.get("label", item["id"]),
            (item["x"], item["y"]),
            fontsize=7.4 if kind == "M01" else 7.0,
            bold=False,
            color=colors["section"],
            boxstyle="round",
            pad=1.0,
            alpha=0.9,
            priority=42,
        )
    for item in marked_sections:
        ax.scatter(
            [item["x"]],
            [item["y"]],
            marker="o",
            s=210,
            facecolors="none",
            edgecolors=colors["target"],
            linewidths=1.1,
            alpha=0.42,
            zorder=23,
        )
        ax.scatter(
            [item["x"]],
            [item["y"]],
            marker="o",
            s=88,
            facecolors=colors["target"],
            edgecolors=colors["target_dark"],
            linewidths=0.9,
            zorder=24,
        )
        add_spec(
            item.get("label", item["id"]),
            (item["x"], item["y"]),
            fontsize=8.2,
            bold=True,
            color=colors["target_dark"],
            boxstyle="round",
            pad=1.5,
            edge=colors["target"],
            linewidth=0.55,
            alpha=0.96,
            priority=30,
        )

    portal = payload.get("portal")
    if portal and kind in ("M01", "M02", "M03"):
        ax.scatter(
            [portal[0]],
            [portal[1]],
            marker="*",
            s=194 if kind != "M03" else 210,
            facecolors=colors["portal"],
            edgecolors=colors["white"],
            linewidths=0.85,
            zorder=26,
        )
        add_spec(
            "地面拱门 · 井口",
            (portal[0], portal[1]),
            fontsize=8.5,
            bold=True,
            color=colors["portal"],
            boxstyle="round",
            pad=1.8,
            edge=colors["panel_border"],
            linewidth=0.5,
            alpha=0.96,
            priority=20,
            portal=True,
        )

    normal_temps = [
        item for item in payload.get("temps", []) if not item.get("abnormal") and not item.get("emphasis")
    ]
    abnormal_temps = [
        item for item in payload.get("temps", []) if item.get("abnormal") and not item.get("emphasis")
    ]
    emphasis_temps = [item for item in payload.get("temps", []) if item.get("emphasis")]
    for item in normal_temps:
        ax.scatter(
            [item["x"]],
            [item["y"]],
            marker="o",
            s=42,
            facecolors=colors["normal"],
            edgecolors=colors["normal_dark"],
            linewidths=0.8,
            zorder=21,
        )
        add_spec(
            item["label"],
            (item["x"], item["y"]),
            fontsize=7.5,
            bold=False,
            color=colors["normal_dark"],
            boxstyle="round",
            pad=1.0,
            alpha=0.91,
            priority=52,
        )
    for item in abnormal_temps:
        ax.scatter(
            [item["x"]],
            [item["y"]],
            marker="^",
            s=76,
            facecolors=colors["abnormal"],
            edgecolors=colors["abnormal_dark"],
            linewidths=0.85,
            zorder=23,
        )
        add_spec(
            item["label"],
            (item["x"], item["y"]),
            fontsize=7.9,
            bold=True,
            color=colors["abnormal_dark"],
            boxstyle="round",
            pad=1.1,
            alpha=0.93,
            priority=40,
        )
    for item in emphasis_temps:
        ax.scatter(
            [item["x"]],
            [item["y"]],
            marker="*",
            s=205,
            facecolors=colors["high"],
            edgecolors=colors["high_dark"],
            linewidths=0.85,
            zorder=25,
        )
        add_spec(
            item["label"],
            (item["x"], item["y"]),
            fontsize=8.1,
            bold=True,
            color=colors["high_dark"],
            boxstyle="round",
            pad=1.5,
            edge=colors["high"],
            linewidth=0.6,
            alpha=0.96,
            priority=28,
        )

    # 计算显示坐标下的符号占位，再放置所有标签。
    fig.canvas.draw()
    pt_to_px = float(fig.dpi) / 72.0

    def reserve(x: float, y: float, radius_pt: float) -> None:
        px, py = ax.transData.transform((x, y))
        radius = radius_pt * pt_to_px
        occupied.append((px - radius, py - radius, px + radius, py + radius))

    for tick in payload.get("chainage_ticks", []):
        reserve(tick["x"], tick["y"], 2.4)
    for item in ordinary_sections:
        reserve(item["x"], item["y"], 2.8)
    for item in marked_sections:
        reserve(item["x"], item["y"], 5.6)
    if portal and kind in ("M01", "M02", "M03"):
        reserve(portal[0], portal[1], 6.2)
    for item in normal_temps:
        reserve(item["x"], item["y"], 2.9)
    for item in abnormal_temps:
        reserve(item["x"], item["y"], 3.8)
    for item in emphasis_temps:
        reserve(item["x"], item["y"], 5.7)

    for spec in sorted(specs, key=lambda entry: (entry["priority"], entry["order"])):
        candidates = _MPL_TICK_CANDIDATES if spec["tick"] else _MPL_POINT_CANDIDATES
        dx, dy, ha, va = _mpl_place_label(
            ax,
            spec["text"],
            spec["point"],
            spec["fontsize"],
            spec["bold"],
            candidates,
            occupied,
            pt_to_px,
        )
        annotation_kwargs: dict[str, Any] = {
            "xytext": (dx, dy),
            "textcoords": "offset points",
            "ha": ha,
            "va": va,
            "fontsize": spec["fontsize"],
            "fontweight": "bold" if spec["bold"] else "normal",
            "color": spec["color"],
            "zorder": 12,
            "bbox": {
                "boxstyle": spec["boxstyle"],
                "facecolor": colors["white"],
                "edgecolor": spec["edge"],
                "linewidth": spec["linewidth"],
                "alpha": spec["alpha"],
            },
        }
        if spec["portal"]:
            annotation_kwargs["arrowprops"] = {
                "arrowstyle": "-",
                "color": colors["portal"],
                "linewidth": 0.65,
                "alpha": 0.58,
                "shrinkA": 0,
                "shrinkB": 3,
            }
        ax.annotate(spec["text"], spec["point"], **annotation_kwargs)


def _mpl_map(
    fig: Any,
    payload: Mapping[str, Any],
    preset: Mapping[str, Any],
    Rectangle: Any,
    FancyBboxPatch: Any,
    Polygon: Any,
    Line2D: Any,
    MaxNLocator: Any,
    FuncFormatter: Any,
    patheffects: Any,
) -> None:
    colors = preset["colors"]
    frame = preset["map_frame"]
    page = preset["page"]
    page_w = float(page["width_mm"])
    page_h = float(page["height_mm"])
    left = float(frame["left_mm"])
    top = float(frame["top_mm"])
    frame_w = float(frame["width_mm"])
    frame_h = float(frame["height_mm"])
    ax = fig.add_axes(
        [left / page_w, 1.0 - (top + frame_h) / page_h, frame_w / page_w, frame_h / page_h],
        facecolor=colors["map_bg"],
        zorder=4,
    )
    xmin, ymin, xmax, ymax = [float(value) for value in payload["extent"]]
    ax.set_xlim(xmin, xmax)
    ax.set_ylim(ymin, ymax)
    ax.set_aspect("equal", adjustable="box")
    ax.set_axisbelow(True)
    ax.grid(True, color=colors["grid"], linewidth=0.55, alpha=0.95, zorder=0)
    for spine in ax.spines.values():
        spine.set_color(colors["frame"])
        spine.set_linewidth(0.8)
    span = max(xmax - xmin, ymax - ymin)
    digits = 0 if span >= 24 else 1
    formatter = FuncFormatter(lambda value, position: f"{value:.{digits}f}")
    ax.xaxis.set_major_locator(MaxNLocator(nbins=6, steps=[1, 2, 2.5, 5, 10]))
    ax.yaxis.set_major_locator(MaxNLocator(nbins=6, steps=[1, 2, 2.5, 5, 10]))
    ax.xaxis.set_major_formatter(formatter)
    ax.yaxis.set_major_formatter(formatter)
    ax.tick_params(
        axis="both",
        which="major",
        labelsize=7.4,
        colors=colors["muted"],
        length=2.6,
        width=0.55,
        pad=2.2,
    )
    _mpl_draw_data_layers(fig, ax, payload, preset, colors)

    if payload.get("empty_note"):
        ax.text(
            0.5,
            0.5,
            str(payload["empty_note"]),
            transform=ax.transAxes,
            ha="center",
            va="center",
            fontsize=12,
            fontweight="bold",
            color=colors["muted"],
            zorder=30,
            bbox=dict(boxstyle="round,pad=0.65", facecolor=colors["white"], edgecolor=colors["frame"], linewidth=0.7, alpha=0.95),
        )

    # 指北标记：右上角小白底，北向朝上（+N）。
    nx = 1.0 - (15.0 + 10.5) / frame_w
    ny = 1.0 - (4.0 + 12.6) / frame_h
    nw = 10.5 / frame_w
    nh = 12.6 / frame_h
    ax.add_patch(
        Rectangle(
            (nx, ny),
            nw,
            nh,
            transform=ax.transAxes,
            facecolor=colors["white"],
            edgecolor=colors["frame"],
            linewidth=0.65,
            zorder=24,
        )
    )
    xc = nx + nw / 2.0
    ax.annotate(
        "",
        xy=(xc, ny + nh * 0.9),
        xytext=(xc, ny + nh * 0.34),
        xycoords="axes fraction",
        textcoords="axes fraction",
        arrowprops=dict(arrowstyle="-|>", color=colors["ink"], linewidth=1.35, mutation_scale=11, shrinkA=0, shrinkB=0),
        zorder=26,
    )
    ax.text(
        xc,
        ny + nh * 0.18,
        "北",
        transform=ax.transAxes,
        ha="center",
        va="center",
        fontsize=8.3,
        fontweight="bold",
        color=colors["ink"],
        zorder=27,
    )

    # 比例尺：左下角白底，与 PyQGIS 布局中的比例尺位置对应。
    scale_length = float(payload.get("scale_length_m", 10.0))
    bar_mm = min(frame_w * 0.45, max(15.0, scale_length / max(xmax - xmin, 1e-9) * frame_w))
    box_w_mm = bar_mm + 6.4
    box_h_mm = 10.2
    bx = 5.0 / frame_w
    by = 5.0 / frame_h
    ax.add_patch(
        Rectangle(
            (bx, by),
            box_w_mm / frame_w,
            box_h_mm / frame_h,
            transform=ax.transAxes,
            facecolor=colors["white"],
            edgecolor=colors["frame"],
            linewidth=0.65,
            zorder=22,
        )
    )
    bar_x = bx + 3.2 / frame_w
    bar_y = by + 2.5 / frame_h
    bar_h = 1.7 / frame_h
    segment_frac = (bar_mm / 2.0) / frame_w
    ax.add_patch(
        Rectangle(
            (bar_x, bar_y),
            segment_frac,
            bar_h,
            transform=ax.transAxes,
            facecolor=colors["ink"],
            edgecolor=colors["ink"],
            linewidth=0.4,
            zorder=24,
        )
    )
    ax.add_patch(
        Rectangle(
            (bar_x + segment_frac, bar_y),
            segment_frac,
            bar_h,
            transform=ax.transAxes,
            facecolor=colors["white"],
            edgecolor=colors["ink"],
            linewidth=0.55,
            zorder=24,
        )
    )
    ax.text(
        bar_x,
        by + (box_h_mm - 1.15) / frame_h,
        f"{scale_length:g} m",
        transform=ax.transAxes,
        ha="left",
        va="top",
        fontsize=7.2,
        fontweight="bold",
        color=colors["ink"],
        zorder=25,
    )


# ---------------------------------------------------------------------------
# PyQGIS 进程编排与 Matplotlib 回退
# ---------------------------------------------------------------------------


def _qgis_launcher() -> str | None:
    for key in _QGIS_ENV_KEYS:
        value = os.environ.get(key, "").strip().strip('"').strip("'")
        if value:
            return value
    return None


def _valid_png(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return handle.read(8) == b"\x89PNG\r\n\x1a\n" and path.stat().st_size > 1024
    except OSError:
        return False


def _valid_pdf(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return handle.read(5) == b"%PDF-" and path.stat().st_size > 1024
    except OSError:
        return False


def _try_qgis_render(payload: Mapping[str, Any], png_path: Path, pdf_path: Path) -> dict[str, Any] | None:
    launcher = _qgis_launcher()
    if not launcher:
        LOGGER.info("未配置 QGIS 启动程序，使用 Matplotlib Agg 简版制图")
        return None
    if not QGIS_WORKER_PATH.is_file():
        LOGGER.warning("未找到 PyQGIS 工作脚本，使用 Matplotlib 简版制图")
        return None
    result_path = png_path.parent / "qgis_result.json"
    qgis_payload = dict(payload)
    qgis_payload["out_png"] = str(png_path)
    qgis_payload["out_pdf"] = str(pdf_path)
    try:
        timeout = float(os.environ.get("MINE_QGIS_TIMEOUT", "120"))
    except ValueError:
        timeout = 120.0
    command = [launcher, str(QGIS_WORKER_PATH), "--result", str(result_path)]
    try:
        completed = subprocess.run(
            command,
            input=json.dumps(qgis_payload, ensure_ascii=False).encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=max(10.0, timeout),
            check=False,
            cwd=str(BASE_DIR.parent),
        )
    except FileNotFoundError:
        LOGGER.warning("QGIS 启动程序不存在：%s；使用 Matplotlib 简版制图", launcher)
        return None
    except subprocess.TimeoutExpired:
        LOGGER.warning("PyQGIS 制图超时，使用 Matplotlib 简版制图")
        return None
    except OSError as exc:
        LOGGER.warning("无法启动 PyQGIS（%s），使用 Matplotlib 简版制图", exc)
        return None

    result_data: dict[str, Any] = {}
    if result_path.exists():
        try:
            result_data = json.loads(result_path.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            LOGGER.warning("无法读取 PyQGIS 结果：%s", exc)
    if completed.returncode != 0 or not result_data.get("ok"):
        stderr_tail = completed.stderr.decode("utf-8", errors="replace")[-600:]
        LOGGER.warning(
            "PyQGIS 制图未成功（退出码 %s）：%s；stderr：%s",
            completed.returncode,
            result_data.get("error", "未返回原因"),
            stderr_tail,
        )
        return None
    if not _valid_png(png_path) or not _valid_pdf(pdf_path):
        LOGGER.warning("PyQGIS 返回成功但 PNG/PDF 缺失或无效，使用 Matplotlib 简版制图")
        return None
    result_data["engine"] = "qgis"
    return result_data


def _make_filename(kind: str, slug: str, scope_slug: str, epoch: str, token: str, extension: str) -> str:
    def component(value: str, default: str) -> str:
        text = _clean_text(value) or default
        text = re.sub(r'[<>:"/\\|?*%#\x00-\x1f]', "", text)
        text = re.sub(r"\s+", "-", text).strip(" .-_")
        return text[:40] or default

    name = f"{component(kind, 'mine')}_{component(slug, '专题图')}_{component(scope_slug, '全线')}_" \
           f"{component(epoch, '未注明期次')}_{component(token, '0')}{extension}"
    return name


def _entry(path_or_name: Path | str) -> dict[str, str]:
    name = Path(path_or_name).name
    return {"name": name, "url": f"/api/files/{name}"}


def _render_map_artifact(
    scene: Mapping[str, Any],
    scope: Mapping[str, Any],
    map_kind: str,
    targets: list[str],
    answer: str,
    output_dir: Path,
    filename_kind: str,
    preset: Mapping[str, Any],
) -> dict[str, Any]:
    payload = _build_render_payload(scene, scope, map_kind, preset, targets, answer)
    token = uuid.uuid4().hex[:8]
    base = _make_filename(filename_kind, preset["slug"], scope["slug"], scene["epoch"], token, "")
    png_name = base + ".png"
    pdf_name = base + ".pdf"
    stage_dir = output_dir / f".mine_stage_{token}"
    while stage_dir.exists():
        token = uuid.uuid4().hex[:8]
        stage_dir = output_dir / f".mine_stage_{token}"
    stage_dir.mkdir(parents=False, exist_ok=False)
    stage_png = stage_dir / "map.png"
    stage_pdf = stage_dir / "map.pdf"
    final_png = output_dir / png_name
    final_pdf = output_dir / pdf_name
    moved: list[Path] = []
    try:
        qgis_result = _try_qgis_render(payload, stage_png, stage_pdf)
        if qgis_result:
            engine = "qgis"
        else:
            _render_matplotlib(payload, stage_png, stage_pdf)
            engine = "matplotlib"
        if not _valid_png(stage_png) or not _valid_pdf(stage_pdf):
            raise RuntimeError("地图导出未生成有效的 PNG/PDF 文件")
        shutil.move(str(stage_png), str(final_png))
        moved.append(final_png)
        shutil.move(str(stage_pdf), str(final_pdf))
        moved.append(final_pdf)
    except Exception:
        for path in moved:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        raise
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)
    return {
        "kind": map_kind,
        "title": preset["title"],
        "layout_name": preset["layout_name"],
        "engine": engine,
        "png_path": final_png,
        "pdf_path": final_pdf,
        "entries": [_entry(png_name), _entry(pdf_name)],
        "scope_label": scope["label"],
        "subtitle": payload["subtitle"],
        "payload": payload,
    }


# ---------------------------------------------------------------------------
# python-docx 中文图文报告
# ---------------------------------------------------------------------------


_BODY_FONT = "Microsoft YaHei"
_REPORT_INK = "102A43"
_REPORT_MUTED = "526477"
_REPORT_ACCENT = "C28A2C"
_REPORT_TEAL = "0F766E"
_REPORT_RULE = "CBD5E1"
_REPORT_PANEL = "EDF3F7"
_REPORT_HIGHLIGHT = "FFF3E6"


def _docx_set_run_font(
    run: Any,
    *,
    size: float | None = None,
    bold: bool | None = None,
    color: str | None = None,
    italic: bool | None = None,
    font: str = _BODY_FONT,
) -> None:
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor

    run.font.name = font
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.rFonts
    if rfonts is None:
        from docx.oxml import OxmlElement

        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rfonts.set(qn(attr), font)
    if size is not None:
        run.font.size = Pt(float(size))
    if bold is not None:
        run.font.bold = bool(bold)
    if color:
        run.font.color.rgb = RGBColor.from_string(color.replace("#", "").upper())
    if italic is not None:
        run.font.italic = bool(italic)


def _docx_style_font(style: Any, *, size: float, color: str, bold: bool | None = None) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt, RGBColor

    style.font.name = _BODY_FONT
    style.font.size = Pt(float(size))
    style.font.color.rgb = RGBColor.from_string(color.upper())
    if bold is not None:
        style.font.bold = bool(bold)
    rpr = style.element.get_or_add_rPr()
    rfonts = rpr.rFonts
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rfonts.set(qn(attr), _BODY_FONT)


def _docx_insert_child(parent: Any, tag: str, successors: Sequence[str], attrs: Mapping[str, str] | None = None) -> Any:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    existing = parent.find(qn(tag))
    if existing is not None:
        parent.remove(existing)
    element = OxmlElement(tag)
    for key, value in (attrs or {}).items():
        element.set(qn(key), str(value))
    successor_tags = [qn(item) for item in successors]
    if successor_tags:
        try:
            parent.insert_element_before(element, *successor_tags)
        except Exception:
            parent.append(element)
    else:
        parent.append(element)
    return element


_PPR_AFTER_PBDR = (
    "w:shd",
    "w:tabs",
    "w:suppressAutoHyphens",
    "w:kinsoku",
    "w:wordWrap",
    "w:overflowPunct",
    "w:topLinePunct",
    "w:autoSpaceDE",
    "w:autoSpaceDN",
    "w:bidi",
    "w:adjustRightInd",
    "w:snapToGrid",
    "w:spacing",
    "w:ind",
    "w:contextualSpacing",
    "w:mirrorIndents",
    "w:suppressOverlap",
    "w:jc",
    "w:textDirection",
    "w:textAlignment",
    "w:textboxTightWrap",
    "w:outlineLvl",
    "w:divId",
    "w:cnfStyle",
    "w:rPr",
    "w:sectPr",
    "w:pPrChange",
)

_PPR_AFTER_SHD = _PPR_AFTER_PBDR[1:]

_TCPR_AFTER_BORDERS = (
    "w:shd",
    "w:noWrap",
    "w:tcMar",
    "w:textDirection",
    "w:tcFitText",
    "w:vAlign",
    "w:hideMark",
    "w:headers",
    "w:cellIns",
    "w:cellDel",
    "w:cellMerge",
    "w:tcPrChange",
)

_TCPR_AFTER_SHD = _TCPR_AFTER_BORDERS[1:]

_TBLPR_AFTER_BORDERS = (
    "w:shd",
    "w:tblLayout",
    "w:tblCellMar",
    "w:tblLook",
    "w:tblCaption",
    "w:tblDescription",
    "w:tblPrChange",
)

_TBLPR_AFTER_LAYOUT = (
    "w:tblCellMar",
    "w:tblLook",
    "w:tblCaption",
    "w:tblDescription",
    "w:tblPrChange",
)


def _docx_para_border(paragraph: Any, *, edge: str = "bottom", color: str, size: int = 6, space: int = 3) -> None:
    from docx.oxml.ns import qn

    ppr = paragraph._p.get_or_add_pPr()
    pbdr = ppr.find(qn("w:pBdr"))
    if pbdr is None:
        pbdr = _docx_insert_child(ppr, "w:pBdr", _PPR_AFTER_PBDR)
    child = pbdr.find(qn(f"w:{edge}"))
    if child is None:
        child = _docx_insert_child(pbdr, f"w:{edge}", ())
    child.set(qn("w:val"), "single")
    child.set(qn("w:sz"), str(int(size)))
    child.set(qn("w:space"), str(int(space)))
    child.set(qn("w:color"), color.replace("#", "").upper())


def _docx_para_shading(paragraph: Any, fill: str) -> None:
    ppr = paragraph._p.get_or_add_pPr()
    _docx_insert_child(
        ppr,
        "w:shd",
        _PPR_AFTER_SHD,
        {"w:val": "clear", "w:color": "auto", "w:fill": fill.replace("#", "").upper()},
    )


def _docx_cell_shading(cell: Any, fill: str) -> None:
    tcpr = cell._tc.get_or_add_tcPr()
    _docx_insert_child(
        tcpr,
        "w:shd",
        _TCPR_AFTER_SHD,
        {"w:val": "clear", "w:color": "auto", "w:fill": fill.replace("#", "").upper()},
    )


def _docx_table_borders(table: Any, color: str = _REPORT_RULE, size: int = 4) -> None:
    tblpr = table._tbl.tblPr
    borders = _docx_insert_child(tblpr, "w:tblBorders", _TBLPR_AFTER_BORDERS)
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        item = _docx_insert_child(borders, f"w:{edge}", ())
        item.set(_qn_local("w:val"), "single")
        item.set(_qn_local("w:sz"), str(int(size)))
        item.set(_qn_local("w:space"), "0")
        item.set(_qn_local("w:color"), color.replace("#", "").upper())


def _qn_local(tag: str) -> str:
    from docx.oxml.ns import qn

    return qn(tag)


def _docx_table_fixed_layout(table: Any) -> None:
    tblpr = table._tbl.tblPr
    _docx_insert_child(tblpr, "w:tblLayout", _TBLPR_AFTER_LAYOUT, {"w:type": "fixed"})


def _docx_set_repeat_header(row: Any) -> None:
    trpr = row._tr.get_or_add_trPr()
    _docx_insert_child(trpr, "w:tblHeader", ())
    _docx_insert_child(trpr, "w:cantSplit", ())


def _docx_set_row_cant_split(row: Any) -> None:
    trpr = row._tr.get_or_add_trPr()
    if trpr.find(_qn_local("w:cantSplit")) is None:
        _docx_insert_child(trpr, "w:cantSplit", ())


def _docx_paragraph(doc: Any, text: str, *, size: float = 10.5, color: str = _REPORT_INK, bold: bool = False, align: Any = None, first_line_indent: float | None = None, space_after: float = 5.0, line_spacing: float = 1.38) -> Any:
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Cm, Pt

    paragraph = doc.add_paragraph()
    pf = paragraph.paragraph_format
    pf.space_before = Pt(0)
    pf.space_after = Pt(float(space_after))
    pf.line_spacing = float(line_spacing)
    if first_line_indent is not None:
        pf.first_line_indent = Cm(float(first_line_indent))
    if align is not None:
        paragraph.alignment = align
    run = paragraph.add_run(str(text))
    _docx_set_run_font(run, size=size, color=color, bold=bold)
    return paragraph


def _docx_heading(doc: Any, text: str, number: int | None = None) -> Any:
    from docx.shared import Pt

    chapter = ""
    if number is not None:
        numerals = "一二三四五六七八九十"
        chapter = f"{numerals[number - 1]}、" if 1 <= number <= len(numerals) else f"{number}、"
    paragraph = doc.add_paragraph()
    pf = paragraph.paragraph_format
    pf.keep_with_next = True
    pf.space_before = Pt(13)
    pf.space_after = Pt(6)
    pf.line_spacing = 1.12
    run = paragraph.add_run(chapter + text)
    _docx_set_run_font(run, size=15.0, color=_REPORT_INK, bold=True)
    _docx_para_border(paragraph, edge="bottom", color=_REPORT_RULE, size=5, space=3)
    return paragraph


def _docx_subheading(doc: Any, text: str) -> Any:
    from docx.shared import Pt

    paragraph = doc.add_paragraph()
    paragraph.paragraph_format.keep_with_next = True
    paragraph.paragraph_format.space_before = Pt(8)
    paragraph.paragraph_format.space_after = Pt(3)
    paragraph.paragraph_format.line_spacing = 1.15
    run = paragraph.add_run(text)
    _docx_set_run_font(run, size=11.0, color=_REPORT_TEAL, bold=True)
    return paragraph


def _docx_caption(doc: Any, text: str) -> Any:
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt

    paragraph = doc.add_paragraph()
    paragraph.alignment = WD_ALIGN_PARAGRAPH.LEFT
    paragraph.paragraph_format.keep_with_next = True
    paragraph.paragraph_format.space_before = Pt(7)
    paragraph.paragraph_format.space_after = Pt(3)
    paragraph.paragraph_format.line_spacing = 1.15
    run = paragraph.add_run(text)
    _docx_set_run_font(run, size=9.5, color=_REPORT_MUTED, bold=True)
    return paragraph


def _docx_cell_text(cell: Any, text: str, *, size: float = 9.0, color: str = _REPORT_INK, bold: bool = False, align: Any = None) -> None:
    from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt

    cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
    paragraph = cell.paragraphs[0]
    paragraph.paragraph_format.space_before = Pt(0)
    paragraph.paragraph_format.space_after = Pt(0)
    paragraph.paragraph_format.line_spacing = 1.06
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER if align is None else align
    run = paragraph.add_run(str(text))
    _docx_set_run_font(run, size=size, color=color, bold=bold)


def _docx_table(doc: Any, headers: Sequence[str], rows: Sequence[Sequence[Any]], widths_cm: Sequence[float], *, highlight_rows: Sequence[bool] | None = None, first_col_left: bool = False, empty_text: str = "暂无数据") -> Any:
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Cm

    table = doc.add_table(rows=1, cols=len(headers))
    try:
        table.style = "Table Grid"
    except KeyError:
        pass
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    _docx_table_borders(table)
    _docx_table_fixed_layout(table)
    for index, width in enumerate(widths_cm):
        table.columns[index].width = Cm(float(width))
    header_row = table.rows[0]
    _docx_set_repeat_header(header_row)
    for index, title in enumerate(headers):
        cell = header_row.cells[index]
        cell.width = Cm(float(widths_cm[index]))
        _docx_cell_text(cell, title, size=9.1, color="FFFFFF", bold=True)
        _docx_cell_shading(cell, _REPORT_TEAL)
    if not rows:
        row = table.add_row()
        _docx_set_row_cant_split(row)
        merged = row.cells[0].merge(row.cells[-1])
        _docx_cell_text(merged, empty_text, size=9.2, color=_REPORT_MUTED)
        _docx_cell_shading(merged, "F5F8FA")
        return table
    for row_index, values in enumerate(rows):
        row = table.add_row()
        _docx_set_row_cant_split(row)
        is_highlight = bool(highlight_rows[row_index]) if highlight_rows and row_index < len(highlight_rows) else False
        fill = _REPORT_HIGHLIGHT if is_highlight else ("F5F8FA" if row_index % 2 == 1 else "FFFFFF")
        for col_index, value in enumerate(values):
            cell = row.cells[col_index]
            cell.width = Cm(float(widths_cm[col_index]))
            align = WD_ALIGN_PARAGRAPH.LEFT if (first_col_left and col_index == 0) else None
            _docx_cell_text(cell, str(value), size=9.0, bold=is_highlight and col_index == 0, align=align)
            _docx_cell_shading(cell, fill)
    return table


def _docx_append_page_field(paragraph: Any, instruction: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    run = paragraph.add_run()
    _docx_set_run_font(run, size=8.0, color=_REPORT_MUTED)
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    run._r.append(begin)
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = f" {instruction} "
    run._r.append(instr)
    separate = OxmlElement("w:fldChar")
    separate.set(qn("w:fldCharType"), "separate")
    run._r.append(separate)
    placeholder = OxmlElement("w:t")
    placeholder.text = "1"
    run._r.append(placeholder)
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    run._r.append(end)


def _report_extreme(items: list[tuple[str, float]], *, highest: bool = False) -> str:
    if not items:
        return "暂无数据"
    value = max(value for _, value in items) if highest else min(value for _, value in items)
    ids = [item_id for item_id, current in items if abs(current - value) < 1e-9]
    return f"{value:.2f}（{_join_limited(ids, 3)}）"


def _report_target_details(scene: Mapping[str, Any], targets: Sequence[str]) -> list[str]:
    lines: list[str] = []
    for target_id in targets:
        if target_id in scene["section_by_id"]:
            section = scene["section_by_id"][target_id]
            route = scene["route_by_id"].get(section["route"])
            route_text = _route_display(route) if route else (section["route"] or "未注明巷道")
            lines.append(
                f"{target_id}：{route_text}已测断面，里程 {_fmt(section['s'], 1)} m，"
                f"净宽 {_fmt(section['width'])} m，净高 {_fmt(section['height'])} m。"
            )
        elif target_id in scene["temp_by_id"]:
            temp = scene["temp_by_id"][target_id]
            status = "异常" if temp["abnormal"] else "正常"
            lines.append(
                f"{target_id}：{temp['name']}测温点，温度 {_fmt(temp['temp'], 1)} ℃，状态：{status}。"
            )
        elif target_id in scene["route_by_id"]:
            route = scene["route_by_id"][target_id]
            metrics = _route_metrics(route)
            delta = metrics["delta_h"]
            delta_text = "—" if delta is None else f"{delta:+.2f} m（{_direction(delta)}）"
            lines.append(
                f"{target_id}：{_route_display(route)}，已测水平长度 {_fmt(metrics['length'])} m，"
                f"起终点高差 {delta_text}。"
            )
    return lines


def _report_auto_findings(
    scene: Mapping[str, Any],
    scope_routes: Sequence[Mapping[str, Any]],
    scope_sections: Sequence[Mapping[str, Any]],
    temps: Sequence[Mapping[str, Any]],
) -> list[str]:
    findings: list[str] = []
    if scope_routes:
        for route in scope_routes[:3]:
            metrics = _route_metrics(route)
            if metrics["delta_h"] is None:
                findings.append(
                    f"{_route_display(route)}已测水平长度 {_fmt(metrics['length'])} m，起终点高差暂无数据。"
                )
            else:
                findings.append(
                    f"{_route_display(route)}已测水平长度 {_fmt(metrics['length'])} m，"
                    f"起终点高差 {metrics['delta_h']:+.2f} m，呈{_direction(metrics['delta_h'])}。"
                )
        if len(scope_routes) > 3:
            findings.append(f"其余 {len(scope_routes) - 3} 条巷道的长度与高差见表2。")
    else:
        findings.append("分析范围内暂无巷道中线数据。")
    if scope_sections:
        widths = [(item["id"], item["width"]) for item in scope_sections if item["width"] is not None]
        heights = [(item["id"], item["height"]) for item in scope_sections if item["height"] is not None]
        text = f"分析范围内共有已测断面 {len(scope_sections)} 个。"
        if widths:
            min_width = min(value for _, value in widths)
            ids = [item_id for item_id, value in widths if abs(value - min_width) < 1e-9]
            chainages = [
                _fmt(item["s"], 1) + " m"
                for item in scope_sections
                if item["id"] in ids and item["s"] is not None
            ]
            suffix = f"，里程 {'、'.join(chainages)}" if chainages else ""
            text += f"最小净宽 {min_width:.2f} m，涉及 {'、'.join(ids)}{suffix}。"
        else:
            text += "净宽暂无数据。"
        if heights:
            min_height = min(value for _, value in heights)
            ids = [item_id for item_id, value in heights if abs(value - min_height) < 1e-9]
            chainages = [
                _fmt(item["s"], 1) + " m"
                for item in scope_sections
                if item["id"] in ids and item["s"] is not None
            ]
            suffix = f"，里程 {'、'.join(chainages)}" if chainages else ""
            text += f"最小净高 {min_height:.2f} m，涉及 {'、'.join(ids)}{suffix}。"
        else:
            text += "净高暂无数据。"
        findings.append(text)
    else:
        findings.append("分析范围内暂无已测断面数据。")
    if temps:
        with_value = [item for item in temps if item["temp"] is not None]
        abnormal = [item["id"] for item in temps if item["abnormal"]]
        text = f"场景共有测温点 {len(temps)} 个，其中标记为异常 {len(abnormal)} 个。"
        if with_value:
            highest = max(item["temp"] for item in with_value)
            ids = [item["id"] for item in with_value if abs(item["temp"] - highest) < 1e-9]
            text += f"最高温度 {highest:.1f} ℃，涉及 {'、'.join(ids)}。"
        else:
            text += "暂无有效温度数值。"
        findings.append(text)
    else:
        findings.append("场景暂无测温数据。")
    return findings


def _write_report_docx(
    docx_path: Path,
    scene: Mapping[str, Any],
    scope: Mapping[str, Any],
    targets: list[str],
    answer: str,
    report_kind: str,
    map_info: Mapping[str, Any] | None,
) -> None:
    from docx import Document
    from docx.enum.section import WD_SECTION
    from docx.enum.table import WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt

    has_map = report_kind == "report_map"
    scope_routes = _scope_routes(scene, scope)
    scope_sections = _scope_sections(scene, scope)
    all_temps = list(scene["temps"])
    target_section_ids, target_temp_ids, target_route_ids = _target_sets(scene, targets)
    abnormal_count = sum(1 for item in all_temps if item["abnormal"])
    epoch = scene["epoch"]
    scope_label = scope["label"]

    document = Document()
    section = document.sections[0]
    section.page_width = Cm(21.0)
    section.page_height = Cm(29.7)
    section.top_margin = Cm(2.15)
    section.bottom_margin = Cm(2.0)
    section.left_margin = Cm(2.1)
    section.right_margin = Cm(2.1)
    section.header_distance = Cm(1.15)
    section.footer_distance = Cm(1.0)
    usable_width = 16.8

    # 文档默认样式：中文使用微软雅黑，西文与数字同族，保证 Word/LibreOffice 一致。
    normal = document.styles["Normal"]
    _docx_style_font(normal, size=10.5, color=_REPORT_INK)
    normal.paragraph_format.line_spacing = 1.38
    normal.paragraph_format.space_after = Pt(5)
    try:
        settings = document.settings.element
        # 默认语言设为简体中文，减少 Word 拼写提示干扰。
        theme_font_lang = settings.find(qn("w:themeFontLang"))
        if theme_font_lang is None:
            theme_font_lang = settings.makeelement(qn("w:themeFontLang"), {})
            settings.append(theme_font_lang)
        theme_font_lang.set(qn("w:val"), "en-US")
        theme_font_lang.set(qn("w:eastAsia"), "zh-CN")
    except Exception:
        pass

    # 页眉：平台署名与细线。
    header_p = section.header.paragraphs[0]
    header_p.paragraph_format.space_after = Pt(0)
    header_run = header_p.add_run("模拟矿井平台　|　空间信息成果")
    _docx_set_run_font(header_run, size=8.0, color=_REPORT_MUTED, bold=True)
    _docx_para_border(header_p, edge="bottom", color=_REPORT_RULE, size=4, space=3)
    # 页脚：模拟数据声明 + 页码。
    footer_p = section.footer.paragraphs[0]
    footer_p.paragraph_format.space_before = Pt(0)
    footer_p.paragraph_format.space_after = Pt(0)
    footer_p.paragraph_format.tab_stops.add_tab_stop(Cm(usable_width), WD_TAB_ALIGNMENT.RIGHT)
    footer_run = footer_p.add_run("模拟数据 · 仅用于首版平台演示与功能验证")
    _docx_set_run_font(footer_run, size=7.8, color=_REPORT_MUTED)
    footer_run2 = footer_p.add_run("\t第 ")
    _docx_set_run_font(footer_run2, size=7.8, color=_REPORT_MUTED)
    _docx_append_page_field(footer_p, "PAGE")
    footer_run3 = footer_p.add_run(" 页 / 共 ")
    _docx_set_run_font(footer_run3, size=7.8, color=_REPORT_MUTED)
    _docx_append_page_field(footer_p, "NUMPAGES")
    footer_run4 = footer_p.add_run(" 页")
    _docx_set_run_font(footer_run4, size=7.8, color=_REPORT_MUTED)

    # 封面式抬头（不单独占页，保持简报紧凑）。
    eyebrow = document.add_paragraph()
    eyebrow.paragraph_format.space_before = Pt(0)
    eyebrow.paragraph_format.space_after = Pt(5)
    eyebrow.paragraph_format.line_spacing = 1.05
    eyebrow_run = eyebrow.add_run("模拟矿井平台　·　首版成果")
    _docx_set_run_font(eyebrow_run, size=8.5, color=_REPORT_ACCENT, bold=True)

    title_text = "模拟矿井空间信息图文报告" if has_map else "模拟矿井空间信息简报"
    title = document.add_paragraph()
    title.paragraph_format.space_before = Pt(0)
    title.paragraph_format.space_after = Pt(7)
    title.paragraph_format.line_spacing = 1.08
    title_run = title.add_run(title_text)
    _docx_set_run_font(title_run, size=23.0, color=_REPORT_INK, bold=True)
    _docx_para_border(title, edge="bottom", color=_REPORT_ACCENT, size=13, space=6)

    subtitle = document.add_paragraph()
    subtitle.paragraph_format.space_before = Pt(5)
    subtitle.paragraph_format.space_after = Pt(9)
    subtitle.paragraph_format.line_spacing = 1.2
    subtitle_run = subtitle.add_run(
        f"数据期次 {epoch}　|　分析范围 {scope_label}　|　"
        + ("专题图 + 正文 + 统计表" if has_map else "正文 + 统计表")
    )
    _docx_set_run_font(subtitle_run, size=9.6, color=_REPORT_MUTED)

    # 抬头信息表：标签/值两对。
    meta_rows = [
        ("数据期次", epoch, "分析范围", scope_label),
        (
            "数据性质",
            "模拟数据（演示场景）" if scene["demo"] else "场景数据",
            "成果类型",
            "图文报告" if has_map else "文字简报",
        ),
        ("关注对象", _join_limited(targets, 5) if targets else "未指定", "坐标基准", "局部米制 E / N / H"),
    ]
    meta_table = document.add_table(rows=0, cols=4)
    meta_table.alignment = WD_TABLE_ALIGNMENT.CENTER
    meta_table.autofit = False
    _docx_table_borders(meta_table, color="D6E1E9", size=4)
    _docx_table_fixed_layout(meta_table)
    meta_widths = [2.45, 5.95, 2.45, 5.95]
    for index, width in enumerate(meta_widths):
        meta_table.columns[index].width = Cm(width)
    for label1, value1, label2, value2 in meta_rows:
        row = meta_table.add_row()
        _docx_set_row_cant_split(row)
        for col, (text, is_label) in enumerate(((label1, True), (value1, False), (label2, True), (value2, False))):
            cell = row.cells[col]
            cell.width = Cm(meta_widths[col])
            _docx_cell_text(
                cell,
                str(text),
                size=8.7 if is_label else 9.0,
                color=_REPORT_MUTED if is_label else _REPORT_INK,
                bold=is_label,
                align=None if is_label else WD_ALIGN_PARAGRAPH.LEFT,
            )
            _docx_cell_shading(cell, _REPORT_PANEL if is_label else "FFFFFF")

    document.add_paragraph().paragraph_format.space_after = Pt(0)
    chapter = 0
    table_number = 0

    # 一、分析范围与数据概况
    chapter += 1
    _docx_heading(document, "分析范围与数据概况", chapter)
    overview = (
        f"本报告依据模拟矿井平台统一场景接口本次返回的数据编制。数据期次为 {epoch}，"
        f"分析范围为 {scope_label}，统计对象包括巷道中线 {len(scope_routes)} 条、"
        f"已测断面 {len(scope_sections)} 个以及测温点 {len(all_temps)} 个。"
    )
    _docx_paragraph(document, overview, first_line_indent=0.74)
    if scene["demo"]:
        _docx_paragraph(
            document,
            "本次场景带有 demo=true 标记，属于模拟数据。报告中的巷道长度、高差、断面尺度、"
            "测温数值与图件均用于首版平台演示、联调与功能验证，不代表现场实测成果。",
            first_line_indent=0.74,
        )
    else:
        _docx_paragraph(
            document,
            "本报告按本次场景返回的范围与对象生成，不跨期次合并数据，也不引入场景之外的观测值。",
            first_line_indent=0.74,
        )

    table_number += 1
    _docx_caption(document, f"表{table_number}　场景数据统计摘要")
    widths = [(item["id"], item["width"]) for item in scope_sections if item["width"] is not None]
    heights = [(item["id"], item["height"]) for item in scope_sections if item["height"] is not None]
    temperatures = [(item["id"], item["temp"]) for item in all_temps if item["temp"] is not None]
    summary_rows = [
        ("巷道条数", f"{len(scope_routes)} 条", "已测断面", f"{len(scope_sections)} 个"),
        ("测温点数", f"{len(all_temps)} 个", "异常测温点", f"{abnormal_count} 个"),
        ("最小净宽（m）", _report_extreme(widths), "最大净宽（m）", _report_extreme(widths, highest=True)),
        ("最小净高（m）", _report_extreme(heights), "最大净高（m）", _report_extreme(heights, highest=True)),
        ("最高温度（℃）", _report_extreme(temperatures, highest=True), "最低温度（℃）", _report_extreme(temperatures)),
    ]
    _docx_table(document, ["指标", "数值", "指标", "数值"], summary_rows, [3.15, 5.25, 3.15, 5.25], first_col_left=False)
    _docx_paragraph(
        document,
        "注：断面尺度仅统计分析范围内已测断面；测温点按本次场景全部有效记录统计，未推算地下火情。"
        "极值并列时在数值后括号内列出对象编号。",
        size=8.4,
        color=_REPORT_MUTED,
        space_after=2.0,
        line_spacing=1.25,
    )

    # 二、专题图（仅 report_map）
    if has_map and map_info:
        chapter += 1
        _docx_heading(document, "专题图", chapter)
        try:
            picture = document.add_picture(str(map_info["png_path"]), width=Cm(16.5))
            picture_paragraph = document.paragraphs[-1]
            picture_paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
            picture_paragraph.paragraph_format.keep_with_next = True
            picture_paragraph.paragraph_format.space_before = Pt(2)
            picture_paragraph.paragraph_format.space_after = Pt(3)
        except Exception as exc:
            _docx_paragraph(document, f"（图件插入失败：{exc}）", color=_REPORT_MUTED)
        caption = document.add_paragraph()
        caption.alignment = WD_ALIGN_PARAGRAPH.CENTER
        caption.paragraph_format.space_before = Pt(0)
        caption.paragraph_format.space_after = Pt(4)
        caption.paragraph_format.line_spacing = 1.15
        caption_run = caption.add_run(
            f"图1　{map_info['title']}（{map_info['scope_label']}，数据期次 {epoch}）"
        )
        _docx_set_run_font(caption_run, size=9.2, color=_REPORT_INK, bold=True)
        if map_info.get("engine") == "qgis":
            engine_note = "图件由独立 PyQGIS 打印布局进程按本次数据动态生成，图面标注“模拟数据 · PyQGIS 制图”。"
        else:
            engine_note = "图件由 Matplotlib Agg 中文回退按本次数据动态绘制，图面标注“模拟数据 · 简版制图”。"
        _docx_paragraph(
            document,
            engine_note + "底图与专题要素均来自本次场景，未加载外部底图。",
            size=8.4,
            color=_REPORT_MUTED,
            space_after=3.0,
            line_spacing=1.25,
        )

    # 三、观测结果与统计
    chapter += 1
    _docx_heading(document, "观测结果与统计", chapter)

    _docx_subheading(document, "（一）巷道中线")
    route_sentences: list[str] = []
    for route in scope_routes:
        metrics = _route_metrics(route)
        if metrics["delta_h"] is None:
            route_sentences.append(
                f"{_route_display(route)}已测水平长度 {_fmt(metrics['length'])} m，高差暂无数据"
            )
        else:
            route_sentences.append(
                f"{_route_display(route)}已测水平长度 {_fmt(metrics['length'])} m，"
                f"起终点高差 {metrics['delta_h']:+.2f} m（{_direction(metrics['delta_h'])}）"
            )
    if route_sentences:
        _docx_paragraph(document, "；".join(route_sentences) + "。", first_line_indent=0.74)
    else:
        _docx_paragraph(document, "分析范围内暂无巷道中线数据。", first_line_indent=0.74)
    table_number += 1
    _docx_caption(document, f"表{table_number}　巷道中线长度与高差统计")
    route_table_headers = ["编号", "名称", "水平长度(m)", "起点高程(m)", "终点高程(m)", "高差(m)", "断面数"]
    route_rows = []
    for route in scope_routes:
        metrics = _route_metrics(route)
        section_count = sum(1 for item in scene["sections"] if item["route"] == route["id"])
        delta = metrics["delta_h"]
        route_rows.append(
            (
                route["id"],
                route["name"],
                _fmt(metrics["length"]),
                _fmt(metrics["start_z"]),
                _fmt(metrics["end_z"]),
                "—" if delta is None else f"{delta:+.2f}",
                str(section_count),
            )
        )
    _docx_table(
        document,
        route_table_headers,
        route_rows,
        [1.65, 3.15, 2.65, 2.65, 2.65, 2.25, 1.8],
        first_col_left=True,
    )
    _docx_paragraph(
        document,
        "注：水平长度为中线相邻点东、北坐标距离的累计值；高差为终点高程减起点高程，负值表示下降。",
        size=8.4,
        color=_REPORT_MUTED,
        space_after=2.0,
        line_spacing=1.25,
    )

    _docx_subheading(document, "（二）已测断面尺度")
    table_number += 1
    _docx_caption(document, f"表{table_number}　已测断面净宽、净高与里程")
    section_headers = ["断面编号", "所属巷道", "里程(m)", "净宽(m)", "净高(m)", "关注"]
    section_rows: list[tuple[Any, ...]] = []
    section_highlight: list[bool] = []
    for item in scope_sections:
        route = scene["route_by_id"].get(item["route"])
        route_text = _route_display(route) if route else (item["route"] or "—")
        is_target = item["id"] in target_section_ids
        section_rows.append(
            (
                item["id"],
                route_text,
                _fmt(item["s"], 1),
                _fmt(item["width"]),
                _fmt(item["height"]),
                "★ 重点" if is_target else "",
            )
        )
        section_highlight.append(is_target)
    _docx_table(
        document,
        section_headers,
        section_rows,
        [2.05, 3.95, 2.15, 2.65, 2.65, 3.35],
        highlight_rows=section_highlight,
        first_col_left=False,
        empty_text="分析范围内暂无已测断面数据",
    )

    _docx_subheading(document, "（三）测温点观测结果")
    table_number += 1
    _docx_caption(document, f"表{table_number}　测温点温度与异常状态")
    temp_headers = ["点号", "测温部位", "温度(℃)", "异常状态", "关注"]
    temp_rows: list[tuple[Any, ...]] = []
    temp_highlight: list[bool] = []
    for item in all_temps:
        is_target = item["id"] in target_temp_ids
        temp_rows.append(
            (
                item["id"],
                item["name"],
                _fmt(item["temp"], 1),
                "异常" if item["abnormal"] else "正常",
                "★ 重点" if is_target else "",
            )
        )
        temp_highlight.append(is_target)
    _docx_table(
        document,
        temp_headers,
        temp_rows,
        [2.4, 5.25, 2.9, 3.05, 3.2],
        highlight_rows=temp_highlight,
        first_col_left=False,
        empty_text="暂无测温数据",
    )
    _docx_paragraph(
        document,
        "注：异常状态直接取自场景数据的 abnormal 标记；本报告不根据颜色、截图或经验阈值另行判定。"
        "温度显示保留一位小数，空值显示为“—”。",
        size=8.4,
        color=_REPORT_MUTED,
        space_after=2.0,
        line_spacing=1.25,
    )

    # 四、主要发现
    chapter += 1
    _docx_heading(document, "主要发现", chapter)
    answer_clean = _clean_multiline(answer)
    if answer_clean:
        paragraphs = [part.strip() for part in re.split(r"\n\s*\n|\n", answer_clean) if part.strip()]
        _docx_subheading(document, "（一）查询答复")
        for part in paragraphs:
            paragraph = _docx_paragraph(
                document,
                part,
                size=10.5,
                color=_REPORT_INK,
                space_after=3.0,
                line_spacing=1.38,
            )
            paragraph.paragraph_format.left_indent = Cm(0.28)
            paragraph.paragraph_format.right_indent = Cm(0.15)
            _docx_para_shading(paragraph, "EFF6FA")
            _docx_para_border(paragraph, edge="left", color=_REPORT_TEAL, size=16, space=6)
        if targets:
            _docx_subheading(document, "（二）重点关注对象")
        else:
            _docx_subheading(document, "（二）数据要点")
    else:
        _docx_subheading(document, "（一）由本次数据直接汇总")
        for finding in _report_auto_findings(scene, scope_routes, scope_sections, all_temps):
            p = _docx_paragraph(document, "• " + finding, size=10.2, space_after=3.0, line_spacing=1.36)
            p.paragraph_format.left_indent = Cm(0.28)
        if targets:
            _docx_subheading(document, "（二）重点关注对象")

    details = _report_target_details(scene, targets)
    if targets:
        if details:
            for line in details:
                p = _docx_paragraph(document, "• " + line, size=10.0, space_after=3.0, line_spacing=1.36)
                p.paragraph_format.left_indent = Cm(0.28)
        else:
            _docx_paragraph(document, "本次请求指定的对象编号未在场景中找到，未生成对象定位描述。", color=_REPORT_MUTED)
    elif answer_clean:
        for finding in _report_auto_findings(scene, scope_routes, scope_sections, all_temps):
            p = _docx_paragraph(document, "• " + finding, size=10.0, space_after=3.0, line_spacing=1.36)
            p.paragraph_format.left_indent = Cm(0.28)

    # 五、数据来源与使用说明
    chapter += 1
    _docx_heading(document, "数据来源与使用说明", chapter)
    notes = [
        f"数据来源：模拟矿井平台统一场景接口（GET /api/scene）本次返回数据；数据期次：{epoch}。",
        "坐标与单位：局部米制坐标，东 E、北 N、高程 H（Z 轴向上），入口朝 +Y 进入；长度与高程单位为米（m），温度单位为摄氏度（℃）。",
        "数据性质："
        + ("模拟数据（demo=true），仅用于模拟矿井平台首版演示、联调与功能验证，不得作为实际工程勘测、设计或安全评价依据。" if scene["demo"] else "本次场景数据，仅反映请求范围内的返回记录。"),
        "计算口径：巷道水平长度为中线相邻点 E、N 平面距离累计；高差为终点高程减起点高程；"
        "断面净宽、净高及测温点温度直接取自本次场景数据；并列极值在表格中同时列出。",
        "成果范围：本报告仅汇总本次请求的路线范围与关注对象；未在场景中返回的断面、导线、照片或复核记录不纳入推算，也不作推断性补全。",
    ]
    for note in notes:
        p = _docx_paragraph(document, "• " + note, size=9.6, space_after=3.5, line_spacing=1.34)
        p.paragraph_format.left_indent = Cm(0.28)

    closing = document.add_paragraph()
    closing.alignment = WD_ALIGN_PARAGRAPH.CENTER
    closing.paragraph_format.space_before = Pt(12)
    closing.paragraph_format.space_after = Pt(0)
    closing_run = closing.add_run("—　模拟数据 · 报告完　—")
    _docx_set_run_font(closing_run, size=8.4, color=_REPORT_MUTED)

    properties = document.core_properties
    properties.title = title_text
    properties.subject = f"模拟矿井 · {scope_label} · 数据期次 {epoch}"
    properties.author = "模拟矿井平台"
    properties.last_modified_by = "模拟矿井平台"
    properties.comments = "模拟数据 · 首版动态报告；正文、表格与图件均据本次场景数据生成。"
    properties.keywords = "模拟矿井, 模拟数据, 专题简报, 巷道断面, 测温点"

    docx_path.parent.mkdir(parents=True, exist_ok=True)
    document.save(str(docx_path))


# ---------------------------------------------------------------------------
# LibreOffice 可选 PDF 转换
# ---------------------------------------------------------------------------


def _find_soffice() -> str | None:
    for key in ("MINE_SOFFICE", "SOFFICE_PATH", "LIBREOFFICE_PATH"):
        value = os.environ.get(key, "").strip().strip('"').strip("'")
        if not value:
            continue
        candidate = Path(value)
        if candidate.is_file():
            return str(candidate)
        found = shutil.which(value)
        if found:
            return found
    for name in ("soffice", "libreoffice", "lowriter"):
        found = shutil.which(name)
        if found:
            return found
    known: list[Path] = []
    if os.name == "nt":
        for base_key in ("ProgramFiles", "ProgramFiles(x86)"):
            base = os.environ.get(base_key)
            if base:
                known.append(Path(base) / "LibreOffice" / "program" / "soffice.exe")
        local = os.environ.get("LOCALAPPDATA")
        if local:
            known.append(Path(local) / "Programs" / "LibreOffice" / "program" / "soffice.exe")
    else:
        known.extend(
            [
                Path("/usr/bin/libreoffice"),
                Path("/usr/bin/soffice"),
                Path("/usr/local/bin/libreoffice"),
                Path("/opt/libreoffice/program/soffice"),
                Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"),
            ]
        )
    for candidate in known:
        if candidate.is_file():
            return str(candidate)
    return None


def _convert_docx_to_pdf(docx_path: Path, output_dir: Path) -> Path | None:
    soffice = _find_soffice()
    if not soffice:
        LOGGER.info("未找到 LibreOffice，仅返回可编辑 Word 报告")
        return None
    target = output_dir / (docx_path.stem + ".pdf")
    try:
        timeout = float(os.environ.get("MINE_LO_TIMEOUT", "90"))
    except ValueError:
        timeout = 90.0
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        with tempfile.TemporaryDirectory(prefix=".mine_lo_", dir=str(output_dir)) as temp_name:
            temp_dir = Path(temp_name)
            profile_dir = temp_dir / "profile"
            convert_dir = temp_dir / "out"
            profile_dir.mkdir()
            convert_dir.mkdir()
            profile_uri = profile_dir.resolve().as_uri()
            command = [
                soffice,
                f"-env:UserInstallation={profile_uri}",
                "--headless",
                "--nologo",
                "--nodefault",
                "--nofirststartwizard",
                "--norestore",
                "--convert-to",
                "pdf",
                "--outdir",
                str(convert_dir),
                str(docx_path),
            ]
            completed = subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=max(15.0, timeout),
                check=False,
                creationflags=creation_flags,
            )
            produced = convert_dir / (docx_path.stem + ".pdf")
            if completed.returncode != 0 or not _valid_pdf(produced):
                LOGGER.warning(
                    "LibreOffice 转 PDF 未成功（退出码 %s）：%s",
                    completed.returncode,
                    completed.stderr.decode("utf-8", errors="replace")[-400:],
                )
                return None
            shutil.move(str(produced), str(target))
            if not _valid_pdf(target):
                target.unlink(missing_ok=True)
                return None
            return target
    except subprocess.TimeoutExpired:
        LOGGER.warning("LibreOffice 转 PDF 超时，仅返回 Word 报告")
        return None
    except Exception as exc:
        LOGGER.warning("LibreOffice 转 PDF 失败：%s，仅返回 Word 报告", exc)
        return None


# ---------------------------------------------------------------------------
# 公共入口
# ---------------------------------------------------------------------------


def export_files(
    scene: dict,
    kind: str,
    route: str,
    targets: list[str],
    answer: str,
    output_dir: Path,
) -> list[dict]:
    """按本次场景数据生成专题图或中文报告，返回可下载文件清单。

    参数
    ----
    scene:
        统一接口 ``GET /api/scene`` 的返回对象。坐标单位为米，采用东 E、北 N、
        高程 H（Z 向上）的局部米制坐标。
    kind:
        ``M01`` 井上下综合平面图；``M02`` 巷道断面位置图；``M03`` 地表热异常
        分布图；``report`` 图文简报（Word 表格与正文）；``report_map`` 在简报中
        增加按数据选择的对应专题图，并同时返回该图的 PNG/PDF 附件。
    route:
        分析巷道编号（如 ``R1``）。也接受 ``all`` / ``全线`` 表示全部路线。
    targets:
        需要突出的对象编号，可包含断面、测温点或路线编号；未知编号会被忽略。
    answer:
        上一轮查询返回的中文答复，原样排入报告“主要发现”；为空时由本次数据
        生成确定性摘要，不调用大模型、不编造数值。
    output_dir:
        成果输出目录（由调用方提供，对应文件下载根目录）。

    返回
    ----
    list[dict]
        每项为 ``{"name": "文件名", "url": "/api/files/文件名"}``。地图类返回
        PNG 与 PDF；报告类返回 DOCX，若本机 LibreOffice 可用则同时返回 PDF；
        ``report_map`` 还会在末尾附带对应专题图的 PNG 与 PDF。
    """
    if kind not in ALLOWED_KINDS:
        raise ValueError(f"不支持的导出类型：{kind!r}；允许值为 {', '.join(ALLOWED_KINDS)}")
    if not isinstance(scene, Mapping):
        raise TypeError("scene 必须是字典")
    normalized = _normalize_scene(scene)
    scope = _resolve_scope(normalized["routes"], route)
    normalized_targets = _normalize_targets(targets, normalized)
    clean_answer = _clean_multiline(answer)
    out_dir = Path(output_dir)
    if out_dir.exists() and not out_dir.is_dir():
        raise NotADirectoryError("output_dir 已存在且不是目录")
    out_dir.mkdir(parents=True, exist_ok=True)

    layouts_document = _load_layouts()
    layouts = layouts_document["layouts"]

    if kind in MAP_KINDS:
        artifact = _render_map_artifact(
            normalized,
            scope,
            kind,
            normalized_targets,
            clean_answer,
            out_dir,
            kind,
            layouts[kind],
        )
        return [dict(item) for item in artifact["entries"]]

    # report / report_map：先创建地图（如需），再写 DOCX，最后尽可能转 PDF。
    token = uuid.uuid4().hex[:8]
    report_slug = "模拟矿井简报" if kind == "report" else "模拟矿井图文报告"
    docx_name = _make_filename(kind, report_slug, scope["slug"], normalized["epoch"], token, ".docx")
    docx_path = out_dir / docx_name
    pdf_path = out_dir / (docx_path.stem + ".pdf")
    created_paths: list[Path] = []
    map_artifact: dict[str, Any] | None = None
    map_info: dict[str, Any] | None = None
    try:
        if kind == "report_map":
            map_kind = _select_report_map_kind(normalized, scope, normalized_targets, clean_answer)
            map_artifact = _render_map_artifact(
                normalized,
                scope,
                map_kind,
                normalized_targets,
                clean_answer,
                out_dir,
                "report_map",
                layouts[map_kind],
            )
            created_paths.extend([map_artifact["png_path"], map_artifact["pdf_path"]])
            payload = map_artifact["payload"]
            map_info = {
                "kind": map_kind,
                "title": map_artifact["title"],
                "engine": map_artifact["engine"],
                "png_path": map_artifact["png_path"],
                "scope_label": map_artifact["scope_label"],
                "subtitle": payload["subtitle"],
            }
        _write_report_docx(
            docx_path,
            normalized,
            scope,
            normalized_targets,
            clean_answer,
            kind,
            map_info,
        )
        if not docx_path.exists() or docx_path.stat().st_size < 1024:
            raise RuntimeError("Word 报告生成失败")
        created_paths.append(docx_path)
        entries = [_entry(docx_name)]
        produced_pdf = _convert_docx_to_pdf(docx_path, out_dir)
        if produced_pdf is not None:
            created_paths.append(produced_pdf)
            entries.append(_entry(produced_pdf.name))
        if map_artifact is not None:
            entries.extend(dict(item) for item in map_artifact["entries"])
        return entries
    except Exception:
        for path in created_paths:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        for path in (docx_path, pdf_path):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        raise
