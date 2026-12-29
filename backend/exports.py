"""专题制图及简报。只消费已校验的当期成果。"""
import json
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any, Literal

from .topics import Topic, Snapshot
from .qa import facts

LOGGER = logging.getLogger(__name__)
_RENDER_LOCK = threading.Lock()
Kind = Literal["map", "report", "report_map"]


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


def _valid_pdf(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            return handle.read(5) == b"%PDF-" and path.stat().st_size > 1024
    except OSError:
        return False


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


def _qgis(data: Snapshot, title: str, base: Path) -> list[Path]:
    launcher = os.getenv("MINE_QGIS_PYTHON")
    if not launcher:
        return []
    try:
        with tempfile.TemporaryDirectory() as tmp:
            png, pdf = Path(tmp) / "map.png", Path(tmp) / "map.pdf"
            payload = dict(data=data.model_dump(), title=title, png=str(png), pdf=str(pdf))
            worker = Path(__file__).with_name("qgis_worker.py")
            subprocess.run(
                [launcher, str(worker)], input=json.dumps(payload).encode(),
                capture_output=True, check=True, timeout=120,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if not _valid_pdf(pdf) or not png.read_bytes().startswith(b"\x89PNG"):
                raise ValueError("QGIS output")
            return [Path(shutil.copyfile(src, base.with_suffix(src.suffix))) for src in (png, pdf)]
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        LOGGER.warning("QGIS 不可用，改用 Matplotlib (%s)", type(exc).__name__)
        return []


def _matplotlib(data: Snapshot, title: str, base: Path) -> list[Path]:
    files = []
    import matplotlib as mpl
    from matplotlib.figure import Figure

    with _RENDER_LOCK, mpl.rc_context({
        "font.family": _matplotlib_font_family(mpl), "axes.unicode_minus": False,
        "text.parse_math": False,
    }):
        fig = Figure(figsize=(9, 6), layout="constrained")
        ax = fig.subplots()
        ax.set(title=title, xlabel="东 E (m)", ylabel="北 N (m)", aspect="equal")
        ax.grid(alpha=0.2)
        valid = [p for p in data.points if p.value is not None]
        missing = [p for p in data.points if p.value is None]
        if valid:
            layer = ax.scatter(*zip(*(p.pos[:2] for p in valid)), c=[p.value for p in valid],
                               cmap="viridis", edgecolors="black", linewidths=0.4)
            fig.colorbar(layer, ax=ax, label=data.unit)
        if missing:
            ax.scatter(*zip(*(p.pos[:2] for p in missing)), marker="x", color="gray", label="缺测")
            ax.legend()
        if len(data.points) <= 20:
            for p in data.points:
                ax.annotate(p.id, p.pos[:2], xytext=(5, 5), textcoords="offset points")
        for suffix in (".png", ".pdf"):
            path = base.with_suffix(suffix)
            fig.savefig(path, dpi=180)
            files.append(path)
    return files


def export_files(topic: Topic, data: Snapshot, kind: Kind, output: Path) -> list[Path]:
    base = output / f"{topic.id}_{kind}_{data.epoch}_{uuid.uuid4().hex}"
    title = ("[模拟] " if data.demo else "") + f"{topic.name} · {data.epoch}"
    files = []
    if kind in ("map", "report_map"):
        files = _qgis(data, title, base) or _matplotlib(data, title, base)
    if kind != "map":
        from docx import Document
        from docx.shared import Cm

        doc = Document()
        doc.add_heading(title, 0)
        doc.add_paragraph(f"来源 · {data.source}\n算法 · {data.algorithm}\n维护组 · {topic.owner}")
        for line in facts(data).values():
            doc.add_paragraph(line)
        if files:
            doc.add_picture(str(files[0]), width=Cm(15))
        path = base.with_name(base.name + "_report.docx")
        doc.save(path)
        files.append(path)
        if pdf := _convert_docx_to_pdf(path, output):
            files.append(pdf)
    return files
