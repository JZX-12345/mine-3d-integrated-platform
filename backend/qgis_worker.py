#!/usr/bin/env python3
"""模拟矿井首版 · PyQGIS 独立制图进程。

本文件由 ``backend.exports.export_files`` 通过环境变量配置的 QGIS Python
启动程序调用，也可以独立运行::

    python-qgis-ltr.bat backend/qgis_worker.py --result result.json < payload.json

环境变量 ``MINE_QGIS_PYTHON``（或 ``QGIS_PYTHON`` / ``QGIS_PYTHON_EXE`` /
``MINE_QGIS_LAUNCHER``）指向能够 ``import qgis.core`` 的 Python 解释器或
QGIS 自带的 ``python-qgis*.bat``。若设置了 ``QGIS_PREFIX_PATH``，会同步传给
QgsApplication。脚本从标准输入读取本次请求的数据包，使用真正的 PyQGIS
矢量图层、打印布局 QgsPrintLayout 和 QgsLayoutExporter 输出 PNG/PDF，
并把结构化执行结果写入 ``--result`` 指定的 JSON 文件。

布局来自 ``backend/templates/map_layouts.json`` 中的 M01/M02/M03 三套预设；
脚本本身不读取数据库，不访问网络，不保留请求之间的数据。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import traceback
import unicodedata
from pathlib import Path
from typing import Any


_FONT_FAMILY = "Sans Serif"
_FONT_PREFERENCE = (
    "Microsoft YaHei",
    "微软雅黑",
    "Noto Sans CJK SC",
    "Source Han Sans SC",
    "Noto Sans SC",
    "SimHei",
    "WenQuanYi Micro Hei",
    "PingFang SC",
    "DejaVu Sans",
)


def _import_qgis() -> None:
    """延迟导入 PyQGIS，便于环境缺少 QGIS 时给出可诊断的结果。"""
    global Qgis, QgsApplication, QgsProject, QgsCoordinateReferenceSystem
    global QgsVectorLayer, QgsFeature, QgsGeometry, QgsPointXY, QgsField
    global QgsLineSymbol, QgsFillSymbol, QgsMarkerSymbol, QgsSingleSymbolRenderer
    global QgsPalLayerSettings, QgsVectorLayerSimpleLabeling, QgsTextFormat
    global QgsTextBufferSettings, QgsPrintLayout, QgsLayoutPoint, QgsLayoutSize
    global QgsLayoutItemLabel, QgsLayoutItemMap, QgsLayoutItemShape
    global QgsLayoutItemScaleBar, QgsLayoutExporter, QgsLayoutMeasurement
    global QgsLayoutItemMapGrid, QgsUnitTypes, QgsRectangle
    global Qt, QVariant, QColor, QFont, QFontDatabase

    from qgis.core import (  # type: ignore[import-not-found]
        Qgis,
        QgsApplication,
        QgsCoordinateReferenceSystem,
        QgsFeature,
        QgsField,
        QgsFillSymbol,
        QgsGeometry,
        QgsLayoutExporter,
        QgsLayoutItemLabel,
        QgsLayoutItemMap,
        QgsLayoutItemMapGrid,
        QgsLayoutItemScaleBar,
        QgsLayoutItemShape,
        QgsLayoutMeasurement,
        QgsLayoutPoint,
        QgsLayoutSize,
        QgsLineSymbol,
        QgsMarkerSymbol,
        QgsPalLayerSettings,
        QgsPointXY,
        QgsPrintLayout,
        QgsProject,
        QgsRectangle,
        QgsSingleSymbolRenderer,
        QgsTextBufferSettings,
        QgsTextFormat,
        QgsUnitTypes,
        QgsVectorLayer,
        QgsVectorLayerSimpleLabeling,
    )
    from qgis.PyQt.QtCore import Qt, QVariant  # type: ignore[import-not-found]
    from qgis.PyQt.QtGui import (  # type: ignore[import-not-found]
        QColor,
        QFont,
        QFontDatabase,
    )


def _write_result(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _choose_font_family() -> str:
    try:
        try:
            families = list(QFontDatabase().families())
        except Exception:
            families = list(QFontDatabase.families())
    except Exception:
        return "Sans Serif"
    available = {str(name).casefold(): str(name) for name in families}
    for candidate in _FONT_PREFERENCE:
        match = available.get(candidate.casefold())
        if match:
            return match
    return "Sans Serif"


def _font(size_pt: float, bold: bool = False) -> "QFont":
    font = QFont(_FONT_FAMILY)
    font.setPointSizeF(float(size_pt))
    font.setBold(bool(bold))
    return font


def _char_units(char: str) -> int:
    if char == "\t":
        return 4
    return 2 if unicodedata.east_asian_width(char) in "WFA" else 1


def _wrap_text(text: str, max_units: float) -> list[str]:
    """按中文全角/半角宽度折行；保留英文与号码片段，不截断单词。"""
    limit = max(6, int(max_units))
    lines: list[str] = []
    for paragraph in str(text).splitlines() or [""]:
        tokens = re.findall(r"[A-Za-z0-9_.:/%+\-℃]+|.", paragraph)
        current = ""
        used = 0
        for token in tokens:
            width = sum(_char_units(ch) for ch in token)
            if token == "\n":
                continue
            if current and used + width > limit:
                lines.append(current.rstrip())
                current = ""
                used = 0
                if token.isspace():
                    continue
            if width > limit:
                for ch in token:
                    cw = _char_units(ch)
                    if current and used + cw > limit:
                        lines.append(current.rstrip())
                        current = ""
                        used = 0
                    current += ch
                    used += cw
                continue
            current += token
            used += width
        lines.append(current.rstrip())
    while lines and not lines[-1]:
        lines.pop()
    return lines or [""]


def _line_height_mm(size_pt: float, factor: float = 1.62) -> float:
    return float(size_pt) * 0.352778 * factor


def _text_units(width_mm: float, size_pt: float) -> float:
    # 一个半角单位约为 0.5 em；0.93 为字距与标点的安全余量。
    return float(width_mm) / (float(size_pt) * 0.352778 * 0.5) * 0.93


def _nice_step(raw: float) -> float:
    raw = max(abs(float(raw)), 1e-9)
    power = 10.0 ** math.floor(math.log10(raw))
    for multiple in (1.0, 2.0, 2.5, 5.0, 10.0):
        if raw <= multiple * power + 1e-12:
            return multiple * power
    return 10.0 * power


def _legend_color(symbol: str, colors: dict[str, str]) -> str:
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


def _local_crs() -> "QgsCoordinateReferenceSystem":
    """为局部米制坐标定义一个工程测量坐标系，不把模拟坐标伪装成经纬度。"""
    wkt = (
        'LOCAL_CS["Mine local ENU (m)",'
        'LOCAL_DATUM["Mine local origin",0],'
        'UNIT["metre",1,AUTHORITY["EPSG","9001"]],'
        'AXIS["Easting",EAST],AXIS["Northing",NORTH]]'
    )
    try:
        crs = QgsCoordinateReferenceSystem(wkt)
        if crs.isValid():
            return crs
    except Exception:
        pass
    # 极少数精简版 PROJ 不识别工程 CRS；EPSG:3857 仅作为米制显示后备，
    # 所有坐标值仍按局部米制原样绘制，不做重投影。
    return QgsCoordinateReferenceSystem("EPSG:3857")


def _add_rect(
    layout: "QgsPrintLayout",
    x: float,
    y: float,
    width: float,
    height: float,
    color: str,
    z_value: float = 0.0,
    border_color: str | None = None,
    border_width: float = 0.0,
) -> "QgsLayoutItemShape":
    shape = QgsLayoutItemShape(layout)
    shape.setShapeType(QgsLayoutItemShape.Rectangle)
    props: dict[str, str] = {"color": color}
    if border_color:
        props.update(
            {
                "outline_style": "solid",
                "outline_color": border_color,
                "outline_width": str(float(border_width)),
            }
        )
    else:
        props["outline_style"] = "no"
    shape.setSymbol(QgsFillSymbol.createSimple(props))
    layout.addLayoutItem(shape)
    shape.attemptMove(QgsLayoutPoint(x, y, QgsUnitTypes.LayoutMillimeters))
    shape.attemptResize(QgsLayoutSize(width, height, QgsUnitTypes.LayoutMillimeters))
    shape.setZValue(float(z_value))
    return shape


def _add_label(
    layout: "QgsPrintLayout",
    text: str,
    x: float,
    y: float,
    width: float,
    height: float,
    size_pt: float,
    color: str,
    *,
    bold: bool = False,
    h_align: Any = None,
    v_align: Any = None,
    z_value: float = 20.0,
) -> "QgsLayoutItemLabel":
    item = QgsLayoutItemLabel(layout)
    item.setText(str(text))
    item.setFont(_font(size_pt, bold))
    item.setFontColor(QColor(color))
    try:
        item.setMarginX(0.0)
        item.setMarginY(0.0)
    except Exception:
        pass
    item.setFrameEnabled(False)
    item.setHAlign(Qt.AlignLeft if h_align is None else h_align)
    item.setVAlign(Qt.AlignTop if v_align is None else v_align)
    layout.addLayoutItem(item)
    item.attemptMove(QgsLayoutPoint(x, y, QgsUnitTypes.LayoutMillimeters))
    item.attemptResize(QgsLayoutSize(width, height, QgsUnitTypes.LayoutMillimeters))
    item.setZValue(float(z_value))
    return item


def _apply_labels(
    layer: "QgsVectorLayer",
    placement: Any,
    color: str,
    size_pt: float,
    *,
    bold: bool = False,
    distance: float = 1.6,
    buffer_size: float = 0.85,
) -> None:
    """给内存矢量图层配置 QGIS 标注；失败时退化为无标注符号，不阻断出图。"""
    try:
        settings = QgsPalLayerSettings()
        settings.fieldName = "label"
        settings.enabled = True
        settings.placement = placement
        settings.dist = float(distance)
        text_format = QgsTextFormat()
        text_format.setFont(_font(size_pt, bold))
        text_format.setSize(float(size_pt))
        text_format.setColor(QColor(color))
        buffer = QgsTextBufferSettings()
        buffer.setEnabled(True)
        buffer.setSize(float(buffer_size))
        buffer.setColor(QColor("#FFFFFF"))
        text_format.setBuffer(buffer)
        settings.setFormat(text_format)
        layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
        layer.setLabelsEnabled(True)
    except Exception as exc:  # pragma: no cover - 取决于 QGIS 小版本
        print(f"[qgis_worker] 标注配置跳过：{type(exc).__name__}: {exc}", file=sys.stderr)


def _line_placement() -> Any:
    """QGIS 3.40+ 将沿线标注改为 Qgis.LabelPlacement.Line，旧版用 AboveLine。"""
    try:
        return Qgis.LabelPlacement.Line
    except Exception:
        return QgsPalLayerSettings.AboveLine


def _new_memory_layer(name: str, geometry_type: str, crs: Any) -> "QgsVectorLayer":
    layer = QgsVectorLayer(geometry_type, name, "memory")
    layer.setCrs(crs)
    provider = layer.dataProvider()
    provider.addAttributes([QgsField("label", QVariant.String)])
    layer.updateFields()
    return layer


def _make_line_layer(
    name: str,
    lines: list[tuple[list[list[float]], str]],
    props: dict[str, str],
    crs: Any,
    *,
    label_color: str | None = None,
    label_size: float = 8.0,
    label_bold: bool = False,
) -> "QgsVectorLayer":
    layer = _new_memory_layer(name, "LineString", crs)
    provider = layer.dataProvider()
    features = []
    for points, label in lines:
        if len(points) < 2:
            continue
        xy = [QgsPointXY(float(point[0]), float(point[1])) for point in points]
        feature = QgsFeature(layer.fields())
        feature.setGeometry(QgsGeometry.fromPolylineXY(xy))
        feature.setAttributes([str(label)])
        features.append(feature)
    if features:
        provider.addFeatures(features)
    layer.updateExtents()
    layer.setRenderer(QgsSingleSymbolRenderer(QgsLineSymbol.createSimple(props)))
    if label_color:
        _apply_labels(
            layer,
            _line_placement(),
            label_color,
            label_size,
            bold=label_bold,
            distance=1.2,
            buffer_size=0.7,
        )
    layer.triggerRepaint()
    return layer


def _make_point_layer(
    name: str,
    points: list[tuple[float, float, str]],
    props: dict[str, str],
    crs: Any,
    *,
    label_color: str | None = None,
    label_size: float = 8.0,
    label_bold: bool = False,
    label_distance: float = 1.8,
) -> "QgsVectorLayer":
    layer = _new_memory_layer(name, "Point", crs)
    provider = layer.dataProvider()
    features = []
    for x, y, label in points:
        feature = QgsFeature(layer.fields())
        feature.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(float(x), float(y))))
        feature.setAttributes([str(label)])
        features.append(feature)
    if features:
        provider.addFeatures(features)
    layer.updateExtents()
    layer.setRenderer(QgsSingleSymbolRenderer(QgsMarkerSymbol.createSimple(props)))
    if label_color:
        _apply_labels(
            layer,
            QgsPalLayerSettings.AroundPoint,
            label_color,
            label_size,
            bold=label_bold,
            distance=label_distance,
        )
    layer.triggerRepaint()
    return layer


def _build_layers(payload: dict[str, Any], preset: dict[str, Any], crs: Any) -> list[Any]:
    kind = payload["kind"]
    colors = preset["colors"]
    scale = 1.0 if kind == "M01" else 0.9
    layers: list[Any] = []  # 底 → 顶

    if kind in ("M01", "M02"):
        routes = [route for route in payload.get("routes", []) if len(route.get("points", [])) >= 2]
        context_routes = [route for route in routes if route.get("role") == "context"]
        active_routes = [route for route in routes if route.get("role") == "active"]
        if context_routes:
            layers.append(
                _make_line_layer(
                    "其他巷道中线",
                    [(route["points"], route.get("label", route["id"])) for route in context_routes],
                    {
                        "color": colors["route_context"],
                        "width": str(0.42 * scale),
                        "line_style": "solid",
                    },
                    crs,
                    label_color=colors["muted"] if preset.get("show_route_names", True) else None,
                    label_size=7.4 * scale,
                )
            )
        if active_routes:
            layers.append(
                _make_line_layer(
                    "巷道中线衬边",
                    [(route["points"], "") for route in active_routes],
                    {
                        "color": colors["route_casing"],
                        "width": str(2.55 * scale),
                        "line_style": "solid",
                    },
                    crs,
                )
            )
            layers.append(
                _make_line_layer(
                    "分析巷道中线",
                    [(route["points"], route.get("label", route["id"])) for route in active_routes],
                    {
                        "color": colors["route"],
                        "width": str(1.05 * scale),
                        "line_style": "solid",
                    },
                    crs,
                    label_color=colors["ink"] if preset.get("show_route_names", True) else None,
                    label_size=8.6 * scale,
                    label_bold=True,
                )
            )

        if preset.get("show_chainage"):
            ticks = payload.get("chainage_ticks", [])
            if ticks:
                layers.append(
                    _make_point_layer(
                        "里程刻点",
                        [(tick["x"], tick["y"], tick.get("label", "")) for tick in ticks],
                        {
                            "name": "diamond",
                            "size": "2.3",
                            "color": colors["white"],
                            "outline_color": colors["muted"],
                            "outline_width": "0.42",
                        },
                        crs,
                        label_color=colors["muted"],
                        label_size=7.0,
                        label_distance=1.3,
                    )
                )

        sections = payload.get("sections", [])
        ordinary_sections = [item for item in sections if not item.get("emphasis")]
        marked_sections = [item for item in sections if item.get("emphasis")]
        if ordinary_sections:
            layers.append(
                _make_point_layer(
                    "已测断面",
                    [(item["x"], item["y"], item.get("label", item["id"])) for item in ordinary_sections],
                    {
                        "name": "circle",
                        "size": str(3.15 * scale),
                        "color": colors["section_fill"],
                        "outline_color": colors["section"],
                        "outline_width": "0.55",
                    },
                    crs,
                    label_color=colors["section"],
                    label_size=8.0 * scale,
                    label_distance=1.7,
                )
            )
        if marked_sections:
            layers.append(
                _make_point_layer(
                    "重点断面",
                    [(item["x"], item["y"], item.get("label", item["id"])) for item in marked_sections],
                    {
                        "name": "circle",
                        "size": str(4.7 * scale),
                        "color": colors["target"],
                        "outline_color": colors["target_dark"],
                        "outline_width": "0.6",
                    },
                    crs,
                    label_color=colors["target_dark"],
                    label_size=8.9 * scale,
                    label_bold=True,
                    label_distance=1.8,
                )
            )

        portal = payload.get("portal")
        if portal:
            layers.append(
                _make_point_layer(
                    "地面拱门与井口",
                    [(portal[0], portal[1], "地面拱门 · 井口")],
                    {
                        "name": "star",
                        "size": str(6.1 * scale),
                        "color": colors["portal"],
                        "outline_color": colors["white"],
                        "outline_width": "0.65",
                    },
                    crs,
                    label_color=colors["portal"],
                    label_size=8.5 * scale,
                    label_bold=True,
                    label_distance=2.2,
                )
            )

    temps = payload.get("temps", []) if kind in ("M01", "M03") else []
    normal_temps = [
        item for item in temps if not item.get("abnormal") and not item.get("emphasis")
    ]
    abnormal_temps = [
        item for item in temps if item.get("abnormal") and not item.get("emphasis")
    ]
    emphasis_temps = [item for item in temps if item.get("emphasis")]
    if normal_temps:
        layers.append(
            _make_point_layer(
                "正常测温点",
                [(item["x"], item["y"], item.get("label", item["id"])) for item in normal_temps],
                {
                    "name": "circle",
                    "size": str(3.15 * scale),
                    "color": colors["normal"],
                    "outline_color": colors["normal_dark"],
                    "outline_width": "0.48",
                },
                crs,
                label_color=colors["normal_dark"],
                label_size=8.0 * scale,
                label_distance=1.6,
            )
        )
    if abnormal_temps:
        layers.append(
            _make_point_layer(
                "异常测温点",
                [(item["x"], item["y"], item.get("label", item["id"])) for item in abnormal_temps],
                {
                    "name": "triangle",
                    "size": str(4.3 * scale),
                    "color": colors["abnormal"],
                    "outline_color": colors["abnormal_dark"],
                    "outline_width": "0.55",
                },
                crs,
                label_color=colors["abnormal_dark"],
                label_size=8.2 * scale,
                label_bold=True,
                label_distance=1.7,
            )
        )
    if emphasis_temps:
        layers.append(
            _make_point_layer(
                "重点或最高温测温点",
                [(item["x"], item["y"], item.get("label", item["id"])) for item in emphasis_temps],
                {
                    "name": "star",
                    "size": str(6.5 * scale),
                    "color": colors["high"],
                    "outline_color": colors["high_dark"],
                    "outline_width": "0.62",
                },
                crs,
                label_color=colors["high_dark"],
                label_size=8.8 * scale,
                label_bold=True,
                label_distance=1.8,
            )
        )

    # M03 的重点是地表测温点；地下中线不属于地表热异常底图，避免尺度失真。
    if kind == "M03":
        portal = payload.get("portal")
        if portal:
            portal_layer = _make_point_layer(
                "地面拱门与井口",
                [(portal[0], portal[1], "地面拱门 · 井口")],
                {
                    "name": "star",
                    "size": "6.1",
                    "color": colors["portal"],
                    "outline_color": colors["white"],
                    "outline_width": "0.65",
                },
                crs,
                label_color=colors["portal"],
                label_size=8.5,
                label_bold=True,
                label_distance=2.2,
            )
            layers.insert(0, portal_layer)

    return layers


def _add_header(
    layout: "QgsPrintLayout", payload: dict[str, Any], preset: dict[str, Any]
) -> None:
    colors = preset["colors"]
    header = preset["header"]
    page = preset["page"]
    width = float(page["width_mm"])
    margin = float(preset["margin_mm"])
    epoch = str(payload.get("epoch", "未注明"))
    scope_label = str(payload.get("scope_label", "全线"))

    _add_rect(layout, 0.0, 0.0, width, 2.2, colors["accent"], z_value=1.0)
    _add_label(
        layout,
        header["eyebrow"],
        margin,
        float(header["eyebrow_y_mm"]),
        width - 2 * margin,
        _line_height_mm(header["eyebrow_size_pt"]) * 1.15,
        float(header["eyebrow_size_pt"]),
        colors["muted"],
        bold=True,
    )
    _add_label(
        layout,
        payload.get("title", preset["title"]),
        margin,
        float(header["title_y_mm"]),
        width - 2 * margin - 88.0,
        _line_height_mm(header["title_size_pt"]) * 1.15,
        float(header["title_size_pt"]),
        colors["ink"],
        bold=True,
    )
    _add_label(
        layout,
        payload.get("subtitle", ""),
        margin,
        float(header["subtitle_y_mm"]),
        width - 2 * margin - 72.0,
        _line_height_mm(header["subtitle_size_pt"]) * 1.35,
        float(header["subtitle_size_pt"]),
        colors["muted"],
    )

    meta_size = float(header["meta_size_pt"])
    meta_width = 92.0
    meta_x = width - margin - meta_width
    meta_y = float(header["meta_y_mm"])
    gap = float(header["meta_line_gap_mm"])
    _add_label(
        layout,
        f"数据期次：{epoch}",
        meta_x,
        meta_y,
        meta_width,
        _line_height_mm(meta_size) * 1.25,
        meta_size,
        colors["ink"],
        bold=True,
        h_align=Qt.AlignRight,
    )
    _add_label(
        layout,
        f"分析范围：{scope_label}",
        meta_x,
        meta_y + gap,
        meta_width,
        _line_height_mm(meta_size) * 1.25,
        meta_size,
        colors["muted"],
        h_align=Qt.AlignRight,
    )
    rule_y = float(header["rule_y_mm"])
    _add_rect(layout, margin, rule_y, width - 2 * margin, 0.28, colors["rule"], z_value=2.0)
    _add_rect(layout, margin, rule_y - 0.2, 28.0, 0.9, colors["accent"], z_value=3.0)


def _add_footer(
    layout: "QgsPrintLayout", payload: dict[str, Any], preset: dict[str, Any]
) -> None:
    colors = preset["colors"]
    footer = preset["footer"]
    page = preset["page"]
    width = float(page["width_mm"])
    margin = float(preset["margin_mm"])
    epoch = str(payload.get("epoch", "未注明"))
    rule_y = float(footer["rule_y_mm"])
    text_y = float(footer["text_y_mm"])
    note_y = float(footer["note_y_mm"])
    size = float(footer["size_pt"])
    note_size = float(footer["note_size_pt"])

    _add_rect(layout, margin, rule_y, width - 2 * margin, 0.25, colors["rule"], z_value=2.0)
    _add_label(
        layout,
        "模拟数据 · PyQGIS 制图",
        margin,
        text_y,
        130.0,
        _line_height_mm(size) * 1.35,
        size,
        colors["accent"],
        bold=True,
    )
    _add_label(
        layout,
        f"数据期次：{epoch} · 坐标：局部米制（东 E / 北 N / 高程 H） · 制图引擎：PyQGIS 打印布局",
        margin,
        note_y,
        width - 2 * margin - 62.0,
        _line_height_mm(note_size) * 1.35,
        note_size,
        colors["muted"],
    )
    _add_label(
        layout,
        "模拟矿井平台 · 首版",
        width - margin - 62.0,
        text_y,
        62.0,
        _line_height_mm(size) * 1.35,
        size,
        colors["muted"],
        h_align=Qt.AlignRight,
    )


def _add_sidebar(
    layout: "QgsPrintLayout", payload: dict[str, Any], preset: dict[str, Any]
) -> None:
    colors = preset["colors"]
    sidebar = preset["sidebar"]
    left = float(sidebar["left_mm"])
    top = float(sidebar["top_mm"])
    width = float(sidebar["width_mm"])
    height = float(sidebar["height_mm"])
    padding = float(sidebar["padding_mm"])
    accent = colors["accent"]
    ink = colors["ink"]
    muted = colors["muted"]

    _add_rect(
        layout,
        left,
        top,
        width,
        height,
        colors["panel"],
        z_value=1.0,
        border_color=colors["panel_border"],
        border_width=0.22,
    )
    _add_rect(layout, left, top, width, 1.1, accent, z_value=2.0)

    x = left + padding
    inner_width = width - 2 * padding
    y = top + padding + 1.2
    heading_size = float(sidebar["heading_size_pt"])
    heading_height = _line_height_mm(heading_size) * 1.3
    _add_label(
        layout,
        sidebar.get("heading", "图例与概览"),
        x,
        y,
        inner_width,
        heading_height,
        heading_size,
        ink,
        bold=True,
    )
    y += heading_height + 0.7
    _add_rect(layout, x, y, inner_width, 0.24, colors["rule"], z_value=2.0)
    y += 1.8

    body_size = float(sidebar["body_size_pt"])
    line_h = _line_height_mm(body_size)
    text_units = _text_units(inner_width - 5.2, body_size)
    for entry in payload.get("sidebar", {}).get("legend", []):
        glyph = str(entry.get("glyph", "•"))
        label_lines = _wrap_text(str(entry.get("label", "")), text_units)
        line_count = max(1, len(label_lines))
        block_h = line_count * line_h
        symbol_color = _legend_color(str(entry.get("symbol", "")), colors)
        _add_label(
            layout,
            glyph,
            x,
            y,
            5.0,
            line_h,
            body_size + 0.4,
            symbol_color,
            bold=True,
        )
        _add_label(
            layout,
            "\n".join(label_lines),
            x + 5.2,
            y,
            inner_width - 5.2,
            block_h,
            body_size,
            ink,
        )
        y += block_h + 1.05

    y += 1.6
    sub_size = float(sidebar["subheading_size_pt"])
    _add_label(
        layout,
        sidebar.get("summary_title", "概览"),
        x,
        y,
        inner_width,
        _line_height_mm(sub_size) * 1.3,
        sub_size,
        accent,
        bold=True,
    )
    y += _line_height_mm(sub_size) * 1.3 + 0.8

    summary_units = _text_units(inner_width, body_size)
    wrapped: list[str] = []
    for line in payload.get("sidebar", {}).get("summary_lines", []):
        wrapped.extend(_wrap_text(str(line), summary_units))
    available_lines = max(1, int((top + height - padding - y) / line_h))
    if len(wrapped) > available_lines:
        wrapped = wrapped[:available_lines]
        if wrapped:
            wrapped[-1] = wrapped[-1].rstrip("…") + "…"
    if wrapped:
        _add_label(
            layout,
            "\n".join(wrapped),
            x,
            y,
            inner_width,
            available_lines * line_h,
            body_size,
            ink,
        )


def _apply_grid(
    map_item: "QgsLayoutItemMap", payload: dict[str, Any], colors: dict[str, str]
) -> None:
    """可选的浅色坐标网格，只画线不压住页脚。接口随版本变化时静默跳过。"""
    try:
        xmin, ymin, xmax, ymax = [float(v) for v in payload["extent"]]
        interval = _nice_step(max(xmax - xmin, ymax - ymin) / 6.0)
        grid = map_item.grid()
        grid.setEnabled(True)
        grid.setIntervalX(interval)
        grid.setIntervalY(interval)
        grid.setStyle(QgsLayoutItemMapGrid.Solid)
        grid.setLineSymbol(
            QgsLineSymbol.createSimple(
                {"color": colors["grid"], "width": "0.16", "line_style": "solid"}
            )
        )
    except Exception as exc:  # pragma: no cover - 取决于 QGIS 小版本
        print(f"[qgis_worker] 网格跳过：{type(exc).__name__}: {exc}", file=sys.stderr)


def _add_manual_scalebar(
    layout: "QgsPrintLayout",
    payload: dict[str, Any],
    preset: dict[str, Any],
    colors: dict[str, str],
) -> None:
    frame = preset["map_frame"]
    left = float(frame["left_mm"])
    top = float(frame["top_mm"])
    frame_width = float(frame["width_mm"])
    frame_height = float(frame["height_mm"])
    xmin, ymin, xmax, ymax = [float(v) for v in payload["extent"]]
    span = max(xmax - xmin, 1e-9)
    scale_length = float(payload.get("scale_length_m", 10.0))
    bar_mm = min(frame_width * 0.42, max(14.0, scale_length * frame_width / span))
    x = left + 5.0
    y = top + frame_height - 13.5
    box_w = bar_mm + 6.0
    _add_rect(
        layout,
        x,
        y,
        box_w,
        9.0,
        colors["white"],
        z_value=17.0,
        border_color=colors["frame"],
        border_width=0.18,
    )
    seg = bar_mm / 2.0
    _add_rect(layout, x + 3.0, y + 4.9, seg, 1.65, colors["ink"], z_value=18.0)
    _add_rect(
        layout,
        x + 3.0 + seg,
        y + 4.9,
        seg,
        1.65,
        colors["white"],
        z_value=18.0,
        border_color=colors["ink"],
        border_width=0.16,
    )
    label = f"{scale_length:g} m"
    _add_label(
        layout,
        label,
        x + 3.0,
        y + 0.9,
        box_w - 4.0,
        3.4,
        7.3,
        colors["ink"],
        bold=True,
        z_value=19.0,
    )


def _add_scalebar(
    layout: "QgsPrintLayout",
    map_item: "QgsLayoutItemMap",
    payload: dict[str, Any],
    preset: dict[str, Any],
    colors: dict[str, str],
) -> None:
    frame = preset["map_frame"]
    scale_length = float(payload.get("scale_length_m", 10.0))
    try:
        bar = QgsLayoutItemScaleBar(layout)
        bar.setStyle("Single Box")
        bar.setLinkedMap(map_item)
        try:
            bar.setUnits(QgsUnitTypes.DistanceMeters)
        except Exception:
            bar.setUnits(Qgis.DistanceUnit.Meters)
        bar.setUnitLabel("m")
        bar.setNumberOfSegments(2)
        bar.setNumberOfSegmentsLeft(0)
        bar.setUnitsPerSegment(scale_length / 2.0)
        bar.setHeight(1.8)
        bar.setLabelBarSpace(1.0)
        bar.setBoxContentSpace(1.4)
        fmt = QgsTextFormat()
        fmt.setFont(_font(7.3, True))
        fmt.setSize(7.3)
        fmt.setColor(QColor(colors["ink"]))
        bar.setTextFormat(fmt)
        if hasattr(bar, "setBackgroundEnabled"):
            bar.setBackgroundEnabled(True)
            bar.setBackgroundColor(QColor(colors["white"]))
        layout.addLayoutItem(bar)
        bar.attemptMove(
            QgsLayoutPoint(
                float(frame["left_mm"]) + 5.2,
                float(frame["top_mm"]) + float(frame["height_mm"]) - 17.0,
                QgsUnitTypes.LayoutMillimeters,
            )
        )
        bar.setZValue(19.0)
        bar.update()
        if bar.sizeWithUnits().width() <= 0 or not math.isfinite(bar.sizeWithUnits().width()):
            raise RuntimeError("比例尺宽度无效")
    except Exception as exc:  # pragma: no cover - 取决于 QGIS 小版本
        print(f"[qgis_worker] 比例尺改用布局图元：{type(exc).__name__}: {exc}", file=sys.stderr)
        _add_manual_scalebar(layout, payload, preset, colors)


def _add_map_decorations(
    layout: "QgsPrintLayout", payload: dict[str, Any], preset: dict[str, Any]
) -> None:
    colors = preset["colors"]
    frame = preset["map_frame"]
    left = float(frame["left_mm"])
    top = float(frame["top_mm"])
    width = float(frame["width_mm"])
    height = float(frame["height_mm"])
    # 指北标记放在图框内右上角，外衬浅底，压在底图之上。
    nx = left + width - 15.0
    ny = top + 4.0
    _add_rect(
        layout,
        nx,
        ny,
        10.5,
        12.6,
        colors["white"],
        z_value=24.0,
        border_color=colors["frame"],
        border_width=0.2,
    )
    _add_label(
        layout,
        "↑\n北",
        nx,
        ny + 0.6,
        10.5,
        11.4,
        8.7,
        colors["ink"],
        bold=True,
        h_align=Qt.AlignHCenter,
        v_align=Qt.AlignVCenter,
        z_value=25.0,
    )
    note = payload.get("empty_note")
    if note:
        _add_label(
            layout,
            str(note),
            left + 12.0,
            top + height / 2.0 - 5.0,
            width - 24.0,
            12.0,
            12.0,
            colors["muted"],
            bold=True,
            h_align=Qt.AlignHCenter,
            v_align=Qt.AlignVCenter,
            z_value=26.0,
        )


def render_layout(payload: dict[str, Any]) -> dict[str, Any]:
    """用 QgsPrintLayout 动态绘制一套预设布局并导出 PNG 与 PDF。"""
    if payload.get("kind") not in ("M01", "M02", "M03"):
        raise ValueError("PyQGIS 制图仅支持 M01、M02、M03")
    preset = payload["preset"]
    colors = preset["colors"]
    page = preset["page"]
    width = float(page["width_mm"])
    height = float(page["height_mm"])
    png_path = Path(payload["out_png"])
    pdf_path = Path(payload["out_pdf"])
    png_path.parent.mkdir(parents=True, exist_ok=True)
    pdf_path.parent.mkdir(parents=True, exist_ok=True)

    global _FONT_FAMILY
    _FONT_FAMILY = _choose_font_family()
    project = QgsProject.instance()
    project.clear()
    project.setTitle(f"模拟矿井 · {preset['title']}（模拟数据）")
    crs = _local_crs()
    project.setCrs(crs)

    layers = _build_layers(payload, preset, crs)
    for layer in layers:
        project.addMapLayer(layer, False)

    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName(f"模拟矿井_{payload['kind']}_{preset.get('layout_name', preset['title'])}")
    page_item = layout.pageCollection().page(0)
    page_item.setPageSize(QgsLayoutSize(width, height, QgsUnitTypes.LayoutMillimeters))

    # 页面底色、标题区、页脚线与侧栏底板。
    _add_rect(layout, 0.0, 0.0, width, height, colors["page"], z_value=-10.0)
    _add_header(layout, payload, preset)
    _add_footer(layout, payload, preset)
    _add_sidebar(layout, payload, preset)

    frame = preset["map_frame"]
    map_item = QgsLayoutItemMap(layout)
    map_item.setId("main_map")
    layout.addLayoutItem(map_item)
    map_item.attemptMove(
        QgsLayoutPoint(float(frame["left_mm"]), float(frame["top_mm"]), QgsUnitTypes.LayoutMillimeters)
    )
    map_item.attemptResize(
        QgsLayoutSize(
            float(frame["width_mm"]),
            float(frame["height_mm"]),
            QgsUnitTypes.LayoutMillimeters,
        )
    )
    map_item.setZValue(5.0)
    map_item.setCrs(crs)
    map_item.setBackgroundEnabled(True)
    map_item.setBackgroundColor(QColor(colors["map_bg"]))
    map_item.setFrameEnabled(True)
    map_item.setFrameStrokeColor(QColor(colors["frame"]))
    map_item.setFrameStrokeWidth(QgsLayoutMeasurement(0.36, QgsUnitTypes.LayoutMillimeters))
    if layers:
        # QgsLayoutItemMap 的图层列表按“顶 → 底”解释，内部构建顺序为“底 → 顶”。
        map_item.setLayers(list(reversed(layers)))
        map_item.setKeepLayerSet(True)
    xmin, ymin, xmax, ymax = [float(value) for value in payload["extent"]]
    map_item.zoomToExtent(QgsRectangle(xmin, ymin, xmax, ymax))
    _apply_grid(map_item, payload, colors)
    _add_map_decorations(layout, payload, preset)
    _add_scalebar(layout, map_item, payload, preset, colors)

    exporter = QgsLayoutExporter(layout)
    image_settings = QgsLayoutExporter.ImageExportSettings()
    image_settings.dpi = float(preset.get("png_dpi", 200))
    png_result = exporter.exportToImage(str(png_path), image_settings)
    if png_result != QgsLayoutExporter.Success:
        raise RuntimeError(f"QgsLayoutExporter 导出 PNG 失败，返回代码 {png_result}")
    pdf_settings = QgsLayoutExporter.PdfExportSettings()
    pdf_settings.dpi = float(preset.get("png_dpi", 200))
    pdf_result = exporter.exportToPdf(str(pdf_path), pdf_settings)
    if pdf_result != QgsLayoutExporter.Success:
        raise RuntimeError(f"QgsLayoutExporter 导出 PDF 失败，返回代码 {pdf_result}")
    if not png_path.exists() or png_path.stat().st_size < 1024:
        raise RuntimeError("PyQGIS 未生成有效的 PNG 文件")
    if not pdf_path.exists() or pdf_path.stat().st_size < 1024:
        raise RuntimeError("PyQGIS 未生成有效的 PDF 文件")
    return {
        "ok": True,
        "engine": "qgis",
        "font_family": _FONT_FAMILY,
        "layout": preset.get("layout_name", payload["kind"]),
        "outputs": [str(png_path), str(pdf_path)],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="模拟矿井首版 PyQGIS 独立制图进程")
    parser.add_argument("--result", required=True, help="结构化执行结果 JSON 的写入路径")
    args = parser.parse_args(argv)
    result_path = Path(args.result)
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
    except Exception as exc:
        _write_result(result_path, {"ok": False, "error": f"输入数据不是有效 JSON：{exc}"})
        return 2

    try:
        _import_qgis()
    except Exception as exc:
        _write_result(
            result_path,
            {
                "ok": False,
                "error": f"PyQGIS 不可用：{type(exc).__name__}: {exc}",
                "hint": "请将 MINE_QGIS_PYTHON 配置为可 import qgis.core 的 QGIS Python 启动程序",
            },
        )
        return 2

    app = None
    try:
        prefix = os.environ.get("QGIS_PREFIX_PATH")
        if prefix:
            try:
                QgsApplication.setPrefixPath(prefix, True)
            except Exception:
                pass
        app = QgsApplication([], False)
        app.initQgis()
        result = render_layout(payload)
        _write_result(result_path, result)
        return 0
    except Exception as exc:
        _write_result(
            result_path,
            {
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
                "traceback": traceback.format_exc(limit=12),
            },
        )
        return 3
    finally:
        try:
            QgsProject.instance().clear()
        except Exception:
            pass
        if app is not None:
            try:
                app.exitQgis()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
