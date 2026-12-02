"""Central registration of the application's callable tools.

Some mature workflow implementations still live in server.py because they
share its existing request/configuration services. They are injected here as
implementations; callers only use the stable tools.call_tool interface.
"""
from __future__ import annotations

from . import register_tool


TOOL_DEFINITIONS = (
    ("extract_project_documents", "brief_and_brand", "提取任务书与品牌手册，保留类别字段和原文证据。"),
    ("read_survey_drawings", "survey_dxf", "解析测绘 DXF 的图层、尺寸、标签和闭合区域候选。"),
    ("search_history_case", "history_search", "按品牌、店型、面积及分类文本检索最相似历史案例。"),
    ("package_history_case_exports", "history_exports", "打包选中案例 DXF，并将平面/立面图纸转换为中间 PDF。"),
    ("deepen_store_drawings", "deepening", "基于测绘图、任务书和品牌手册生成深化图纸。"),
    ("load_history_analysis_context", "history_context", "整理当前项目提取结果、测绘事实、匹配案例卡和来源为分析上下文。"),
    ("validate_history_case_analysis", "history_validation", "校验分析结构与证据引用，剔除无法从已载入上下文核对的借鉴结论。"),
    ("generate_history_analysis_pdf", "history_pdf", "生成案例分析说明并附加历史案例图纸 PDF。"),
)


def register_project_tools(implementations):
    """Register the named project tools from a mapping of implementations."""
    missing = [key for _, key, _ in TOOL_DEFINITIONS if not callable(implementations.get(key))]
    if missing:
        raise ValueError("缺少项目工具实现：" + ", ".join(missing))
    for name, key, description in TOOL_DEFINITIONS:
        register_tool(name, implementations[key], description)

