"""Tools used by the historical-case analysis plan."""
from __future__ import annotations

from html import escape
import json
import os
from pathlib import Path
import tempfile


def _structured(value):
    if not isinstance(value, dict):
        return {}
    nested = value.get("structured")
    return nested if isinstance(nested, dict) else value


def load_history_analysis_context(task_brief, brand_manual, survey_analysis, selected_case,
                                  match_score=None, match_reasons=None, designer_preferences=None):
    """Prepare source-grounded current-project and selected-case context for the LLM."""
    case = selected_case if isinstance(selected_case, dict) else {}
    metadata_keys = (
        "id", "name", "brand", "kind", "store_type", "area_m2", "area_display", "origin",
        "business_district", "location", "market", "project_stage", "style", "era", "materials",
        "spatial_expression", "description", "requirements", "tags", "notes", "task_brief",
        "brand_manual", "task_metadata", "brand_metadata", "review_conclusion", "borrowable_points",
        "limitations", "provenance",
    )
    card = {key: case[key] for key in metadata_keys if key in case}
    card["drawings"] = [
        {"name": Path(str(row.get("name") or "")).name, "category": row.get("category")}
        for row in case.get("_files", []) if isinstance(row, dict)
    ]
    return {
        "schema_version": "historical-case-analysis-context-v1",
        "current_project": {
            "task_brief": _structured(task_brief),
            "brand_manual": _structured(brand_manual),
            "survey_drawing_extraction": survey_analysis if isinstance(survey_analysis, dict) else {},
            "designer_preferences": designer_preferences if isinstance(designer_preferences, dict) else {},
        },
        "selected_historical_case": card,
        "retrieval": {
            "score_percent": int(round(float(match_score or 0))),
            "reasons": list(match_reasons or []),
            "warning": "检索分数只用于候选排序，不代表案例可直接复制、设计合规或施工可行。",
        },
        "evidence_policy": "每个判断只能引用以上输入中的字段、原文证据或图纸解析记录；未知项必须标未知。",
    }


def validate_history_case_analysis(report, context, max_items=20, max_text=2400):
    """Normalize the model report and flag unsupported or malformed conclusions."""
    report = report if isinstance(report, dict) else {}
    context = context if isinstance(context, dict) else {}
    allowed_status = {"analyzed", "insufficient_data", "analysis_unavailable"}
    allowed_comparability = {"高", "中", "低", "无法判断"}
    status = report.get("status") if report.get("status") in allowed_status else "insufficient_data"
    comparability = report.get("comparability") if report.get("comparability") in allowed_comparability else "无法判断"

    def clean_text(value, limit=max_text):
        return str(value or "").strip()[:limit]

    def clean_dict_rows(value, keys):
        rows = []
        if not isinstance(value, list):
            return rows
        for raw in value[:max_items]:
            if not isinstance(raw, dict):
                continue
            row = {key: clean_text(raw.get(key)) for key in keys}
            if any(row.values()):
                rows.append(row)
        return rows

    dimensions = clean_dict_rows(report.get("dimensions"),
        ("dimension", "current_project", "historical_case", "judgment"))
    # Evidence is retained only as concise strings and must refer to supplied context.
    context_text = json.dumps(context, ensure_ascii=False, default=str).casefold()
    validated_dimensions = []
    unsupported_evidence = 0
    for raw in report.get("dimensions", [])[:max_items] if isinstance(report.get("dimensions"), list) else []:
        if not isinstance(raw, dict):
            continue
        row = {key: clean_text(raw.get(key)) for key in
               ("dimension", "current_project", "historical_case", "judgment")}
        evidence = raw.get("evidence") if isinstance(raw.get("evidence"), list) else []
        evidence = [clean_text(item, 500) for item in evidence[:8] if clean_text(item, 500)]
        supported = [item for item in evidence if item.casefold() in context_text]
        unsupported_evidence += len(evidence) - len(supported)
        row["evidence"] = supported
        if any(row.get(key) for key in ("dimension", "current_project", "historical_case", "judgment")):
            validated_dimensions.append(row)

    borrowable = clean_dict_rows(report.get("borrowable_points"),
        ("point", "basis", "value_for_current_project", "adaptation"))
    validated_borrowable = []
    unsupported_borrowing = 0
    for item in borrowable:
        basis = item.get("basis", "")
        if not basis or basis.casefold() not in context_text:
            unsupported_borrowing += 1
            continue
        validated_borrowable.append(item)

    limitations = clean_dict_rows(report.get("limitations"), ("item", "impact", "confirm_with"))
    if unsupported_evidence or unsupported_borrowing:
        limitations.append({
            "item": "部分分析依据未能在已载入上下文中精确匹配",
            "impact": f"已移除 {unsupported_borrowing} 条缺少可核对案例依据的借鉴点；{unsupported_evidence} 条比较证据未通过精确核对。",
            "confirm_with": "设计师",
        })
        if comparability == "高":
            comparability = "中"

    conclusion = clean_text(report.get("conclusion"), 4000) or "资料不足，暂无法形成可借鉴结论。"
    return {
        "status": status,
        "comparability": comparability,
        "dimensions": validated_dimensions,
        "borrowable_points": validated_borrowable,
        "limitations": limitations,
        "conclusion": conclusion,
        "validation": {
            "schema_valid": True,
            "removed_unsupported_borrowable_points": unsupported_borrowing,
            "unmatched_evidence_count": unsupported_evidence,
        },
    }


def _font_name():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    from reportlab.pdfbase.ttfonts import TTFont

    candidates = []
    windir = Path(os.environ.get("WINDIR", r"C:\Windows"))
    candidates.extend(windir / "Fonts" / name for name in ("msyh.ttc", "simhei.ttf", "simsun.ttc", "Deng.ttf"))
    for index, path in enumerate(candidates):
        if not path.is_file():
            continue
        font_name = f"StoreDesignCJK{index}"
        try:
            kwargs = {"subfontIndex": 0} if path.suffix.lower() == ".ttc" else {}
            pdfmetrics.registerFont(TTFont(font_name, str(path), **kwargs))
            return font_name
        except Exception:
            continue
    try:
        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
        return "STSong-Light"
    except Exception as error:
        raise RuntimeError("无法找到可用的中文 PDF 字体。") from error


def generate_history_analysis_pdf(report, context, output_path, drawings_pdf=None):
    """Create a Chinese analysis report and append the matched case drawing PDF."""
    from pypdf import PdfReader, PdfWriter
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether,
    )

    report = report if isinstance(report, dict) else {}
    context = context if isinstance(context, dict) else {}
    project = context.get("current_project", {})
    card = context.get("selected_historical_case", {})
    retrieval = context.get("retrieval", {})
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    font = _font_name()

    styles = {
        "title": ParagraphStyle("StoreTitle", fontName=font, fontSize=20, leading=28,
                                 textColor=colors.HexColor("#173f34"), spaceAfter=8),
        "subtitle": ParagraphStyle("StoreSubtitle", fontName=font, fontSize=9, leading=15,
                                    textColor=colors.HexColor("#5f6d65"), spaceAfter=14),
        "h1": ParagraphStyle("StoreH1", fontName=font, fontSize=13, leading=19,
                             textColor=colors.HexColor("#173f34"), spaceBefore=12, spaceAfter=6),
        "body": ParagraphStyle("StoreBody", fontName=font, fontSize=9.5, leading=16,
                               alignment=TA_LEFT, wordWrap="CJK", spaceAfter=6),
        "small": ParagraphStyle("StoreSmall", fontName=font, fontSize=8, leading=13,
                                textColor=colors.HexColor("#65736b"), wordWrap="CJK", spaceAfter=5),
        "bullet": ParagraphStyle("StoreBullet", fontName=font, fontSize=9.2, leading=15,
                                  leftIndent=12, firstLineIndent=-9, wordWrap="CJK", spaceAfter=5),
    }

    def para(text, style="body"):
        text = escape(str(text or "未知")).replace("\n", "<br/>")
        return Paragraph(text, styles[style])

    story = [para("历史门店案例分析", "title")]
    title_line = (f"当前项目：{project.get('task_brief', {}).get('source_document') or '任务书'}　"
                  f"参考案例：{card.get('brand') or '未标品牌'} / {card.get('kind') or card.get('store_type') or '店型未知'}")
    story.extend([para(title_line, "subtitle")])
    summary_data = [
        [para("综合可比性", "small"), para(report.get("comparability", "无法判断"), "body"),
         para("检索匹配度", "small"), para(f"{retrieval.get('score_percent', 0)}%", "body")],
        [para("案例面积", "small"), para(card.get("area_display") or (f"{card.get('area_m2')} m²" if card.get("area_m2") else "未知"), "body"),
         para("案例来源", "small"), para(card.get("origin", "历史案例"), "body")],
    ]
    summary = Table(summary_data, colWidths=[25*mm, 56*mm, 25*mm, 50*mm])
    summary.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#edf2ec")),
        ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#edf2ec")),
        ("BOX", (0, 0), (-1, -1), .5, colors.HexColor("#d8dfd7")),
        ("INNERGRID", (0, 0), (-1, -1), .35, colors.HexColor("#d8dfd7")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.extend([summary, Spacer(1, 5*mm)])

    if report.get("status") == "analysis_unavailable":
        story.append(para(f"分析状态：未完成。{report.get('error') or '当前没有可用的模型分析结果。'}", "small"))

    story.append(para("结论", "h1"))
    story.append(para(report.get("conclusion") or "资料不足，暂无法形成可借鉴结论。"))
    dimensions = report.get("dimensions") if isinstance(report.get("dimensions"), list) else []
    if dimensions:
        story.append(para("可比性依据", "h1"))
        for item in dimensions:
            if not isinstance(item, dict):
                continue
            story.append(para(f"• {item.get('dimension', '比较维度')}：{item.get('judgment', '未知')}。"
                               f"当前项目：{item.get('current_project', '未知')}；历史案例：{item.get('historical_case', '未知')}。", "bullet"))
            for evidence in item.get("evidence", []) or []:
                story.append(para(f"依据：{evidence}", "small"))
    borrowable = report.get("borrowable_points") if isinstance(report.get("borrowable_points"), list) else []
    story.append(para("可借鉴做法", "h1"))
    if borrowable:
        for index, item in enumerate(borrowable, 1):
            if not isinstance(item, dict):
                continue
            block = [para(f"{index}. {item.get('point', '可借鉴做法')}", "body")]
            if item.get("basis"):
                block.append(para(f"依据：{item['basis']}", "small"))
            if item.get("value_for_current_project"):
                block.append(para(f"对当前项目的价值：{item['value_for_current_project']}", "small"))
            if item.get("adaptation"):
                block.append(para(f"适配方式：{item['adaptation']}", "small"))
            story.append(KeepTogether(block))
    else:
        story.append(para("没有足够的案例证据支持具体借鉴建议。"))
    limitations = report.get("limitations") if isinstance(report.get("limitations"), list) else []
    story.append(para("限制与待确认", "h1"))
    if limitations:
        for item in limitations:
            if isinstance(item, dict):
                story.append(para(f"• {item.get('item', '未知项')}：{item.get('impact', '影响待评估')}；"
                                   f"确认对象：{item.get('confirm_with', '待确认')}。", "bullet"))
    else:
        story.append(para("暂无单独列出的限制项。"))
    story.append(para("测绘信息与使用边界", "h1"))
    cad_drawings = (project.get("survey_drawing_extraction") or {}).get("drawings", [])
    story.append(para(f"当前输入测绘图解析 {len(cad_drawings)} 份；图纸封闭区域仍是候选边界，需设计师核验。"
                      "历史案例图纸随本报告附后；本报告不构成施工、结构、消防或机电审查结论。", "small"))

    def footer(canvas, document):
        canvas.saveState()
        width, _ = A4
        canvas.setStrokeColor(colors.HexColor("#d8dfd7"))
        canvas.line(18*mm, 14*mm, width-18*mm, 14*mm)
        canvas.setFont(font, 7.5)
        canvas.setFillColor(colors.HexColor("#758178"))
        canvas.drawString(18*mm, 9*mm, "历史案例分析 · 供设计师审阅")
        canvas.drawRightString(width-18*mm, 9*mm, f"第 {document.page} 页")
        canvas.restoreState()

    with tempfile.TemporaryDirectory(prefix="history-analysis-cover-") as temp_dir:
        cover_path = Path(temp_dir) / "analysis-cover.pdf"
        doc = SimpleDocTemplate(str(cover_path), pagesize=A4, rightMargin=18*mm,
                                leftMargin=18*mm, topMargin=17*mm, bottomMargin=20*mm,
                                title="历史门店案例分析", author="门店空间设计 Agent")
        doc.build(story, onFirstPage=footer, onLaterPages=footer)
        writer = PdfWriter()
        writer.append(str(cover_path))
        drawing_path = Path(drawings_pdf) if drawings_pdf else None
        if drawing_path and drawing_path.is_file():
            writer.append(str(drawing_path))
        writer.add_metadata({"/Title": "历史门店案例分析与图纸", "/Subject": "案例可比性、可借鉴点及历史案例图纸"})
        with output_path.open("wb") as stream:
            writer.write(stream)
    return {"path": str(output_path), "size_bytes": output_path.stat().st_size,
            "page_count": len(PdfReader(str(output_path)).pages),
            "includes_case_drawings": bool(drawings_pdf and Path(drawings_pdf).is_file())}

