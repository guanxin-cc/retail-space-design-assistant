#!/usr/bin/env python3
r"""Batch-render DXF drawings to one vector PDF per DXF file.

Requires ezdxf's drawing add-on and PyMuPDF:
    python -m pip install -r requirements.txt

Examples:
    python dxf_to_pdf.py --input .\runs\final_5 --output .\runs\final_5_pdf
    python dxf_to_pdf.py --input .\plan.dxf .\elevation.dxf --output .\pdf
"""
from __future__ import annotations

import argparse
import ctypes
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any


PAPER_MM = {
    "A4": (210.0, 297.0),
    "A3": (297.0, 420.0),
    "A2": (420.0, 594.0),
    "A1": (594.0, 841.0),
}


def simplify_chinese(text: str) -> str:
    if not text:
        return text
    try:
        mapper = ctypes.windll.kernel32.LCMapStringEx
        flags = 0x02000000  # LCMAP_SIMPLIFIED_CHINESE
        required = mapper("zh-CN", flags, text, len(text), None, 0, None, None, 0)
        if required:
            buffer = ctypes.create_unicode_buffer(required)
            written = mapper("zh-CN", flags, text, len(text), buffer, required, None, None, 0)
            if written:
                return buffer.value
    except (AttributeError, OSError, TypeError):
        pass
    table = str.maketrans("單標識圖紙設計師試間門線動區與後牆無為現場數據復核材質說明總長寬高櫃體", "单标识图纸设计师试间门线动区与后墙无为现场数据复核材质说明总长宽高柜体")
    return text.translate(table)


def simplify_dxf_text(doc: Any) -> None:
    seen: set[int] = set()
    for drawing in list(doc.layouts) + list(doc.blocks):
        if id(drawing) in seen:
            continue
        seen.add(id(drawing))
        for entity in drawing:
            if entity.dxftype() in {"TEXT", "MTEXT", "ATTRIB", "ATTDEF"}:
                value = entity.dxf.get("text", "")
                normalized = simplify_chinese(value)
                if normalized != value:
                    entity.dxf.text = normalized


def apply_cjk_font_fallback(doc: Any) -> int:
    """Use an installed CJK font for DXF text that contains Chinese glyphs.

    ezdxf's default replacement for common SHX fonts is a Latin-only font,
    which renders Chinese as empty square glyphs in PDF. Remap only affected
    text entities so Latin-only CAD annotations keep their original typeface.
    """
    from ezdxf.fonts import fonts

    simplify_dxf_text(doc)

    candidates = ("simhei.ttf", "msyh.ttc", "simsun.ttc", "Deng.ttf")
    font_name = next((name for name in candidates if fonts.font_manager.has_font(name)), None)
    if font_name is None:
        raise RuntimeError(
            "未找到可用的中文字体（黑体/微软雅黑/宋体/等线），无法保证 PDF 中文显示。"
        )

    style_name = "ZH-CJK-FALLBACK"
    if style_name in doc.styles:
        style = doc.styles.get(style_name)
        style.dxf.font = font_name
    else:
        style = doc.styles.new(style_name, dxfattribs={"font": font_name})

    cjk = __import__("re").compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
    changed = 0
    seen_layouts: set[int] = set()
    layouts = list(doc.layouts) + list(doc.blocks)
    for drawing in layouts:
        identity = id(drawing)
        if identity in seen_layouts:
            continue
        seen_layouts.add(identity)
        for entity in drawing:
            if entity.dxftype() not in {"TEXT", "MTEXT", "ATTRIB", "ATTDEF"}:
                continue
            text = entity.dxf.get("text", "")
            if cjk.search(text):
                entity.dxf.style = style_name
                changed += 1
    return changed


def collect_dxf_files(inputs: list[Path]) -> list[Path]:
    """Collect explicit DXF files and recursively scan any input directories."""
    found: dict[str, Path] = {}
    for path in inputs:
        path = path.expanduser().resolve()
        if not path.exists():
            raise FileNotFoundError(f"输入路径不存在：{path}")
        if path.is_file():
            if path.suffix.lower() != ".dxf":
                raise ValueError(f"输入文件不是 DXF：{path}")
            found[str(path).casefold()] = path
        elif path.is_dir():
            for candidate in path.rglob("*"):
                if candidate.is_file() and candidate.suffix.lower() == ".dxf":
                    found[str(candidate.resolve()).casefold()] = candidate.resolve()
    return sorted(found.values(), key=lambda p: str(p).casefold())


def select_layout(doc: Any, requested: str):
    """Choose modelspace by default; select the first non-empty layout in auto mode if needed."""
    model = doc.modelspace()
    if requested.casefold() == "modelspace":
        return model
    if requested.casefold() != "auto":
        for candidate in doc.layouts:
            if candidate.name.casefold() == requested.casefold():
                return candidate
        names = ", ".join(layout.name for layout in doc.layouts)
        raise ValueError(f"找不到布局“{requested}”。可用布局：{names}")
    if len(model):
        return model
    for candidate in doc.layouts:
        if candidate.name.casefold() != "model" and len(candidate):
            return candidate
    raise ValueError("模型空间和图纸布局均为空。")


def output_path_for(source: Path, input_roots: list[Path], output_root: Path) -> Path:
    """Mirror folder inputs under output_root, keeping same-name files distinct."""
    roots = [p.resolve() for p in input_roots if p.is_dir()]
    for root in sorted(roots, key=lambda p: len(p.parts), reverse=True):
        try:
            relative = source.resolve().relative_to(root)
            return output_root / relative.with_suffix(".pdf")
        except ValueError:
            pass
    return output_root / f"{source.parent.name}_{source.stem}.pdf"


def render_dxf(source: Path, destination: Path, *, layout_name: str, page_size: str,
               orientation: str, color_mode: str, margin_mm: float) -> dict[str, Any]:
    try:
        import ezdxf
        from ezdxf import bbox
        from ezdxf.addons.drawing import Frontend, RenderContext, config, layout, pymupdf
    except ImportError as exc:
        raise RuntimeError(
            "缺少 DXF 转 PDF 组件。请在交付包目录运行：python -m pip install -r requirements.txt"
        ) from exc

    doc = ezdxf.readfile(source)
    cjk_text_count = apply_cjk_font_fallback(doc)
    drawing_layout = select_layout(doc, layout_name)
    extents = bbox.extents(drawing_layout, fast=True)
    if not extents.has_data:
        raise ValueError(f"布局“{drawing_layout.name}”没有可渲染的几何对象。")

    width_mm, height_mm = PAPER_MM[page_size]
    if orientation == "auto":
        if float(extents.size.x) >= float(extents.size.y):
            width_mm, height_mm = max(width_mm, height_mm), min(width_mm, height_mm)
        else:
            width_mm, height_mm = min(width_mm, height_mm), max(width_mm, height_mm)
    elif orientation == "landscape":
        width_mm, height_mm = max(width_mm, height_mm), min(width_mm, height_mm)
    else:
        width_mm, height_mm = min(width_mm, height_mm), max(width_mm, height_mm)

    context = RenderContext(doc)
    backend = pymupdf.PyMuPdfBackend()
    color_policy = config.ColorPolicy.BLACK if color_mode == "monochrome" else config.ColorPolicy.COLOR
    render_config = config.Configuration(
        background_policy=config.BackgroundPolicy.WHITE,
        color_policy=color_policy,
    )
    Frontend(context, backend, config=render_config).draw_layout(drawing_layout)
    page = layout.Page(
        width_mm,
        height_mm,
        layout.Units.mm,
        margins=layout.Margins.all(margin_mm),
    )
    pdf_bytes = backend.get_pdf_bytes(page)
    if not pdf_bytes or not pdf_bytes.startswith(b"%PDF"):
        raise RuntimeError("DXF 渲染器未返回有效 PDF 数据。")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(pdf_bytes)
    return {
        "source": str(source),
        "pdf": str(destination),
        "layout": drawing_layout.name,
        "page_size": page_size,
        "orientation": orientation,
        "color_mode": color_mode,
        "cjk_text_entities": cjk_text_count,
        "status": "success",
    }


def convert_dxf_files(files: list[Path], output_root: Path, *, layout_name: str = "auto",
                      page_size: str = "A3", orientation: str = "auto",
                      color_mode: str = "monochrome", margin_mm: float = 10.0,
                      overwrite: bool = False) -> list[dict[str, Any]]:
    """Render an explicit ordered list of DXFs; reusable by the website backend."""
    output_root = output_root.expanduser().resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    for source in files:
        source = source.expanduser().resolve()
        destination = output_root / f"{source.stem}.pdf"
        if destination.exists() and not overwrite:
            results.append({"source": str(source), "pdf": str(destination), "status": "skipped",
                            "error": "目标 PDF 已存在；如需覆盖请启用 overwrite。"})
            continue
        try:
            results.append(render_dxf(source, destination, layout_name=layout_name,
                                      page_size=page_size, orientation=orientation,
                                      color_mode=color_mode, margin_mm=margin_mm))
        except Exception as exc:
            results.append({"source": str(source), "pdf": str(destination), "status": "failed",
                            "error": f"{type(exc).__name__}: {exc}"})
    (output_root / "conversion_report.json").write_text(json.dumps({
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "input_count": len(files),
        "success_count": sum(r["status"] == "success" for r in results),
        "skipped_count": sum(r["status"] == "skipped" for r in results),
        "failed_count": sum(r["status"] == "failed" for r in results),
        "results": results,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return results


def main() -> int:
    parser = argparse.ArgumentParser(
        description="将多个 DXF 批量转换为单独的矢量 PDF；每个 DXF 输出一个 PDF。"
    )
    parser.add_argument("--input", nargs="+", type=Path, required=True,
                        help="一个或多个 DXF 文件/文件夹；文件夹会递归查找 DXF")
    parser.add_argument("--output", type=Path, default=Path("pdf_output"),
                        help="PDF 输出目录（默认：当前目录下 pdf_output）")
    parser.add_argument("--layout", default="auto",
                        help="布局名称、modelspace 或 auto（默认：auto；有模型空间内容时优先模型空间）")
    parser.add_argument("--page-size", choices=tuple(PAPER_MM), default="A3",
                        help="纸张大小：A4/A3/A2/A1（默认：A3）")
    parser.add_argument("--orientation", choices=("auto", "landscape", "portrait"), default="auto",
                        help="纸张方向（默认：根据图纸范围自动选择）")
    parser.add_argument("--color-mode", choices=("monochrome", "color"), default="monochrome",
                        help="黑白工程图或保留 CAD 颜色（默认：黑白）")
    parser.add_argument("--margin-mm", type=float, default=10.0,
                        help="页面留白，单位 mm（默认：10；范围 0–100）")
    parser.add_argument("--overwrite", action="store_true", help="覆盖已存在的同名 PDF")
    args = parser.parse_args()

    if not 0 <= args.margin_mm <= 100:
        parser.error("--margin-mm 必须在 0 到 100 之间。")
    try:
        files = collect_dxf_files(args.input)
    except (FileNotFoundError, ValueError) as exc:
        parser.error(str(exc))
    if not files:
        parser.error("输入路径中没有找到 DXF 文件。")

    output_root = args.output.expanduser().resolve()
    input_roots = [p.expanduser().resolve() for p in args.input]
    # Keep the CLI's folder-mirroring behavior while sharing rendering logic.
    results: list[dict[str, Any]] = []
    for source in files:
        destination = output_path_for(source, input_roots, output_root)
        if destination.exists() and not args.overwrite:
            results.append({"source": str(source), "pdf": str(destination), "status": "skipped",
                            "error": "目标 PDF 已存在；如需覆盖请加 --overwrite。"})
            print(f"跳过（文件已存在）：{destination}")
            continue
        try:
            item = render_dxf(source, destination, layout_name=args.layout,
                              page_size=args.page_size, orientation=args.orientation,
                              color_mode=args.color_mode, margin_mm=args.margin_mm)
            results.append(item)
            print(f"已生成：{destination}")
        except Exception as exc:
            results.append({"source": str(source), "pdf": str(destination), "status": "failed",
                            "error": f"{type(exc).__name__}: {exc}"})
            print(f"转换失败：{source}\n  {type(exc).__name__}: {exc}", file=sys.stderr)
    output_root.mkdir(parents=True, exist_ok=True)
    report_path = output_root / "conversion_report.json"
    report_path.write_text(json.dumps({
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "input_count": len(files),
        "success_count": sum(r["status"] == "success" for r in results),
        "skipped_count": sum(r["status"] == "skipped" for r in results),
        "failed_count": sum(r["status"] == "failed" for r in results),
        "results": results,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n转换报告：{report_path}")
    return 1 if any(r["status"] == "failed" for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
