"""由 QGIS 自带 Python 执行。通过标准输入接收已校验的专题，输出到临时目录。"""
import json
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from qgis.core import (
    QgsApplication, QgsCoordinateReferenceSystem, QgsFeature, QgsGeometry, QgsLayoutExporter,
    QgsLayoutItemLabel, QgsLayoutItemMap, QgsLayoutPoint, QgsLayoutSize, QgsMarkerSymbol,
    QgsPalLayerSettings, QgsPointXY, QgsPrintLayout, QgsProject, QgsRectangle,
    QgsVectorLayer, QgsVectorLayerSimpleLabeling,
)


def render(payload):
    project = QgsProject.instance()
    crs = QgsCoordinateReferenceSystem()
    if not crs.createFromWkt('LOCAL_CS["Mine ENH",LOCAL_DATUM["Origin",0],UNIT["metre",1]]'):
        raise ValueError("工程坐标系不可用")
    project.setCrs(crs)
    points = payload["data"]["points"]
    layers = []
    for state, color in [("异常", "#d35e22"), ("观测", "#1877a8"), ("缺测", "#939aa2")]:
        layer = QgsVectorLayer("Point?field=label:string", state, "memory")
        layer.setCrs(crs)
        features = []
        for p in points:
            value = p["value"]
            category = "缺测" if value is None else "异常" if p["abnormal"] else "观测"
            if category != state:
                continue
            f = QgsFeature(layer.fields())
            f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(*p["pos"][:2])))
            f["label"] = p["id"] + " " + ("缺测" if value is None else f"{value:g}")
            features.append(f)
        if not features:
            continue
        layer.dataProvider().addFeatures(features)
        layer.updateExtents()
        layer.renderer().setSymbol(QgsMarkerSymbol.createSimple({"color": color, "size": "3"}))
        settings = QgsPalLayerSettings()
        settings.fieldName = "label"
        layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
        layer.setLabelsEnabled(True)
        project.addMapLayer(layer)
        layers.append(layer)

    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    frame = QgsLayoutItemMap(layout)
    layout.addLayoutItem(frame)
    frame.attemptMove(QgsLayoutPoint(10, 20))
    frame.attemptResize(QgsLayoutSize(277, 170))
    frame.setLayers(layers)
    frame.setFrameEnabled(True)
    xs, ys = zip(*(p["pos"][:2] for p in points))
    margin = max(1, max(xs) - min(xs), max(ys) - min(ys)) * 0.16
    frame.zoomToExtent(QgsRectangle(min(xs)-margin, min(ys)-margin, max(xs)+margin, max(ys)+margin))
    for y, text in [(5, payload["title"] + " · " + payload["data"]["unit"]),
                    (191, "局部米制坐标 · 上北右东    蓝色 观测    橙色 异常    灰色 缺测")]:
        label = QgsLayoutItemLabel(layout)
        label.setText(text)
        layout.addLayoutItem(label)
        label.attemptMove(QgsLayoutPoint(10, y))
        label.attemptResize(QgsLayoutSize(277, 12))
    exporter = QgsLayoutExporter(layout)
    settings = QgsLayoutExporter.ImageExportSettings()
    settings.dpi = 180
    if exporter.exportToImage(payload["png"], settings) != QgsLayoutExporter.Success:
        raise RuntimeError("PNG")
    if exporter.exportToPdf(payload["pdf"], QgsLayoutExporter.PdfExportSettings()) != QgsLayoutExporter.Success:
        raise RuntimeError("PDF")


if __name__ == "__main__":
    app = QgsApplication([], False)
    app.initQgis()
    try:
        render(json.loads(sys.stdin.buffer.read()))
    finally:
        app.exitQgis()
