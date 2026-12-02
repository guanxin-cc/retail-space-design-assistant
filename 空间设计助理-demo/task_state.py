"""Durable task plans, checkpoints, evidence, and compact agent context."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import tempfile


CONTEXT_BUDGET_TOKENS = 12000
COMPACT_AT_RATIO = 0.75


PLANS = {
    "deepening": [
        "校验任务书、品牌手册和测绘图输入",
        "提取需求、品牌规则和来源证据",
        "核对需求并匹配场地资料",
        "生成平面、立面和材料表 DXF/PDF",
        "校验成果并整理可下载文件",
        "返回结果和设计师待确认项",
    ],
    "history_search": [
        "校验任务书、品牌手册和测绘图输入",
        "解析测绘图并提取当前场地事实",
        "结构化任务书与品牌手册并保留证据",
        "检索并选中最相似历史案例",
        "加载当前项目与选中案例到分析上下文",
        "分析可借鉴做法、适配方式和限制",
        "生成分析报告与案例图纸 PDF",
        "通过当前渠道返回报告和图纸文件",
    ],
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _elapsed_ms(started_at, completed_at) -> int | None:
    if not started_at or not completed_at:
        return None
    try:
        start=datetime.fromisoformat(str(started_at).replace("Z", "+00:00"))
        end=datetime.fromisoformat(str(completed_at).replace("Z", "+00:00"))
        return max(0, int((end-start).total_seconds()*1000))
    except (TypeError,ValueError,OverflowError):
        return None


def _json_size_tokens(value) -> int:
    raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    # Conservative operational estimate for mixed Chinese/English state, not provider token counting.
    return max(1, len(raw))


def _dedupe(values):
    result, seen = [], set()
    for value in values:
        key = json.dumps(value, ensure_ascii=False, sort_keys=True) if not isinstance(value, str) else value
        if key not in seen:
            seen.add(key)
            result.append(value)
    return result


class TaskState:
    """One JSON checkpoint per run; bulky tool outputs live in referenced files."""

    def __init__(self, case_dir: Path, task_id: str, workflow: str, gateway_event=None, input_files=None,
                 designer_preferences=None):
        self.case_dir = Path(case_dir)
        self.task_id = str(task_id)
        self.path = self.case_dir / "task_state.json"
        self.details_dir = self.case_dir / "task_details"
        self.details_dir.mkdir(parents=True, exist_ok=True)
        plan = PLANS.get(workflow, PLANS["deepening"])
        self.state = {
            "schema_version": 1,
            "task_id": self.task_id,
            "workflow": workflow,
            "status": "running",
            "created_at": _now(),
            "updated_at": _now(),
            "gateway_event": gateway_event or {},
            "input_files": input_files or [],
            "designer_preferences": designer_preferences if isinstance(designer_preferences, dict) else {},
            "plan": [
                {"step": index + 1, "task_id": self.task_id, "title": title, "status": "pending",
                 "started_at": None, "completed_at": None, "duration_ms": None}
                for index, title in enumerate(plan)
            ],
            "current_step": 0,
            "confirmed_requirements": [],
            "confirmed_requirement_basis": "源自任务书/品牌手册的明确内容；不代表设计师已审核通过。",
            "drawing_facts": {},
            "evidence": [],
            "open_questions": [],
            "tool_results": [],
            "artifact_refs": [],
            "activity_log": [],
            "context_compaction": {"count": 0, "compacted_events": 0, "budget_tokens": CONTEXT_BUDGET_TOKENS},
            "context_summary": {},
            "estimated_context_tokens": 0,
            "error": None,
        }
        self._refresh_summary()
        self._save()

    @classmethod
    def resume(cls, path: Path):
        """Reopen a task checkpoint without replacing its existing plan/state."""
        obj = cls.__new__(cls)
        obj.path = Path(path)
        obj.case_dir = obj.path.parent
        obj.task_id = obj.case_dir.name
        obj.details_dir = obj.case_dir / "task_details"
        obj.details_dir.mkdir(parents=True, exist_ok=True)
        obj.state = json.loads(obj.path.read_text(encoding="utf-8"))
        return obj

    def _save(self):
        self.state["updated_at"] = _now()
        self._compact_if_needed()
        self._refresh_summary()
        self.case_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix="task-state-", suffix=".tmp", dir=str(self.case_dir))
        try:
            with open(fd, "w", encoding="utf-8", newline="\n", closefd=True) as stream:
                json.dump(self.state, stream, ensure_ascii=False, indent=2)
                stream.flush()
            Path(tmp_name).replace(self.path)
        finally:
            Path(tmp_name).unlink(missing_ok=True)

    def _core_context(self):
        return {
            "task_id": self.task_id,
            "status": self.state.get("status"),
            "plan": [{"step": s["step"], "title": s["title"], "status": s["status"]} for s in self.state["plan"]],
            "confirmed_requirements": self.state["confirmed_requirements"],
            "designer_preferences": self.state.get("designer_preferences", {}),
            "extracted_labels": self.state.get("extracted_labels", {}),
            "drawing_facts": self.state["drawing_facts"],
            "evidence": self.state["evidence"],
            "open_questions": self.state["open_questions"],
            "artifact_refs": self.state["artifact_refs"],
            "channel_delivery": self.state.get("channel_delivery", {}),
            "tool_result_refs": [
                {"tool": item["tool"], "status": item["status"], "details_ref": item["details_ref"]}
                for item in self.state["tool_results"]
            ],
        }

    def _refresh_summary(self):
        self.state["context_summary"] = self._core_context()
        estimate_payload = {
            "summary": self.state["context_summary"],
            "recent_activity": self.state.get("activity_log", [])[-20:],
        }
        self.state["estimated_context_tokens"] = _json_size_tokens(estimate_payload)

    def _compact_if_needed(self):
        self._refresh_summary()
        limit = int(self.state.get("context_compaction", {}).get("budget_tokens", CONTEXT_BUDGET_TOKENS))
        threshold = int(limit * COMPACT_AT_RATIO)
        if self.state["estimated_context_tokens"] <= threshold:
            return
        events = self.state.get("activity_log", [])
        keep = 12
        if len(events) > keep:
            old, recent = events[:-keep], events[-keep:]
            titles = []
            for event in old:
                title = event.get("title") or event.get("message") or ""
                if title and (not titles or titles[-1] != title):
                    titles.append(title[:100])
            compaction = self.state.setdefault("context_compaction", {})
            compaction["count"] = int(compaction.get("count", 0)) + 1
            compaction["compacted_events"] = int(compaction.get("compacted_events", 0)) + len(old)
            previous = compaction.get("activity_digest", [])
            compaction["activity_digest"] = (previous + titles)[-30:]
            self.state["activity_log"] = recent
            # Facts, evidence, open questions, plan, and detail-file references are never discarded.
            self._refresh_summary()

    def context_for_agent(self) -> dict:
        """Build the next model context and drop old progress history after compaction."""
        self._refresh_summary()
        result = {
            "summary": self.state["context_summary"],
            "context_budget_tokens": self.state.get("context_compaction", {}).get("budget_tokens"),
        }
        if not self.state.get("context_compaction", {}).get("count"):
            result["recent_activity"] = self.state.get("activity_log", [])[-8:]
        return result

    def update_progress(self, event: dict):
        percent = event.get("percent")
        try:
            percent = float(percent)
        except (TypeError, ValueError):
            percent = None
        workflow = self.state.get("workflow")
        if percent is None:
            stage = max(0, int(event.get("step") or 1) - 1)
        elif workflow == "history_search":
            stage = (0 if percent <= 4 else 1 if percent <= 10 else 2 if percent <= 34
                     else 3 if percent <= 39 else 4 if percent <= 49 else 5 if percent <= 69
                     else 6 if percent <= 89 else 7 if percent < 100 else 7)
        else:
            stage = 0 if percent <= 4 else 1 if percent <= 34 else 2 if percent <= 39 else 3 if percent <= 93 else 4 if percent < 100 else 5
        stage = min(stage, len(self.state["plan"]) - 1)
        now = _now()
        for index, item in enumerate(self.state["plan"]):
            if index < stage and item["status"] != "completed":
                item.update({"status": "completed", "completed_at": now,
                             "duration_ms": _elapsed_ms(item.get("started_at"),now),"task_id":self.task_id})
            elif index == stage and item["status"] == "pending":
                item.update({"status": "in_progress", "started_at": now,"task_id":self.task_id})
        if event.get("status") == "completed" and self.state["plan"][stage]["status"] != "completed":
            item=self.state["plan"][stage]
            item.update({"status": "completed", "completed_at": now,
                         "duration_ms": _elapsed_ms(item.get("started_at"),now),"task_id":self.task_id})
        self.state["current_step"] = stage + 1
        self.state["activity_log"].append({
            "at": now,
            "task_id": self.task_id,
            "step": stage + 1,
            "title": str(event.get("title") or "").strip()[:120],
            "message": str(event.get("message") or "").strip()[:300],
            "percent": percent,
            "status": str(event.get("status") or "in_progress"),
            "step_duration_ms": self.state["plan"][stage].get("duration_ms"),
        })
        self._save()

    @staticmethod
    def _collect_evidence(value, source_name, field=""):
        evidence = []
        if isinstance(value, dict):
            quote = value.get("source_quote") or value.get("source_location")
            if quote and str(quote).strip().lower() not in {"null", "none"}:
                evidence.append({
                    "source": source_name,
                    "field": str(value.get("field") or field or "来源"),
                    "quote_or_location": str(quote)[:300],
                })
            for key, child in value.items():
                child_field = str(child.get("field") or key) if isinstance(child, dict) else key
                evidence.extend(TaskState._collect_evidence(child, source_name, str(child_field)))
        elif isinstance(value, list):
            for index, child in enumerate(value):
                evidence.extend(TaskState._collect_evidence(child, source_name, field or str(index)))
        return evidence

    def update_extraction(self, brief: dict, brand: dict, labels: dict | None = None):
        brief_data = brief.get("structured", brief) if isinstance(brief, dict) else {}
        brand_data = brand.get("structured", brand) if isinstance(brand, dict) else {}
        requirements = []
        for source, data in (("任务书", brief_data), ("品牌手册", brand_data)):
            if not isinstance(data, dict):
                continue
            for item in data.get("requirements", []):
                if isinstance(item, dict) and item.get("value") not in (None, "", "null"):
                    requirements.append({"source": source, **item})
        self.state["confirmed_requirements"] = _dedupe(requirements)
        self.state["evidence"] = _dedupe(
            self._collect_evidence(brief_data, "任务书") + self._collect_evidence(brand_data, "品牌手册")
        )
        questions = []
        for data in (brief, brand):
            if isinstance(data, dict):
                questions.extend(data.get("missing", []))
                questions.extend(
                    conflict for conflict in data.get("conflicts", [])
                    if isinstance(conflict, dict) and conflict.get("disposition") == "待确认"
                )
                structured = data.get("structured", data)
                if isinstance(structured, dict):
                    questions.extend(structured.get("missing_requirements", []))
                    questions.extend(
                        conflict for conflict in structured.get("conflicts", [])
                        if isinstance(conflict, dict) and conflict.get("disposition") == "待确认"
                    )
        self.state["open_questions"] = _dedupe(questions)
        if labels is not None:
            self.state["extracted_labels"] = labels
        self._save()

    def update_drawing_facts(self, survey_files: list, drawing_result: dict):
        facts = {
            "input_dxf_files": [Path(str(item.get("name") or "")).name for item in survey_files if item.get("name")],
            "area_m2": drawing_result.get("area_m2"),
            "input_count": drawing_result.get("input_count"),
            "input_drawings": drawing_result.get("input_drawings", []),
            "drawing_results": drawing_result.get("drawing_results", []),
            "boundary_candidates": drawing_result.get("boundary_candidates", []),
        }
        self.state["drawing_facts"] = facts
        self._save()

    def record_tool_result(self, tool: str, details, status="completed", summary="") -> str:
        safe_name = re.sub(r"[^A-Za-z0-9_-]+", "_", tool).strip("_") or "tool"
        filename = f"{len(self.state['tool_results']) + 1:02d}_{safe_name}.json"
        detail_path = self.details_dir / filename
        detail_path.write_text(json.dumps(details, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        reference = f"/api/tasks/{self.task_id}/details/{filename}"
        self.state["tool_results"].append({
            "tool": tool,
            "status": status,
            "summary": summary[:500],
            "details_ref": reference,
            "details_file": (Path("task_details") / filename).as_posix(),
            "recorded_at": _now(),
        })
        if reference not in self.state["artifact_refs"]:
            self.state["artifact_refs"].append(reference)
        self._save()
        return reference

    def read_tool_result(self, details_ref: str):
        """Load one previously stored tool result by its task-local reference."""
        filename = Path(str(details_ref).split("?", 1)[0]).name
        if not re.fullmatch(r"\d{2}_[A-Za-z0-9_-]+\.json", filename):
            raise ValueError("工具结果引用无效。")
        detail_path = (self.details_dir / filename).resolve()
        if not detail_path.is_relative_to(self.details_dir.resolve()) or not detail_path.is_file():
            raise FileNotFoundError("找不到此工具结果详情。")
        return json.loads(detail_path.read_text(encoding="utf-8"))

    def add_artifact(self, path: str | Path, kind: str):
        value = {"kind": kind, "path": Path(path).as_posix()}
        if value not in self.state["artifact_refs"]:
            self.state["artifact_refs"].append(value)
        self._save()

    def record_channel_delivery(self, channel: str, status: str, files=None, error=""):
        """Checkpoint whether the Gateway actually delivered the prepared artifacts."""
        now = _now()
        successful = status == "completed"
        self.state["channel_delivery"] = {
            "channel": str(channel or "unknown"),
            "status": "completed" if successful else "failed",
            "files": list(files or []),
            "error": str(error or "")[:800] or None,
            "recorded_at": now,
        }
        if self.state.get("plan"):
            last = self.state["plan"][-1]
            if not last.get("started_at"):
                last["started_at"]=now
            last.update({"status": "completed" if successful else "failed",
                         "completed_at": now,"duration_ms":_elapsed_ms(last.get("started_at"),now),
                         "task_id":self.task_id,"delivery": self.state["channel_delivery"]})
            self.state["current_step"] = len(self.state["plan"])
        self.state["status"] = "completed" if successful else "delivery_failed"
        self.state["error"] = str(error or "")[:1000] or None
        self.state["finished_at"] = now
        self.state["duration_ms"] = _elapsed_ms(self.state.get("created_at"),now)
        self._save()

    def finish(self, status="completed", error=None):
        self.state["status"] = status
        self.state["error"] = str(error)[:1000] if error else None
        self.state["finished_at"] = _now() if status in ("completed","failed","delivery_failed") else None
        self.state["duration_ms"] = _elapsed_ms(self.state.get("created_at"),self.state["finished_at"])
        if status == "completed":
            now = self.state["finished_at"]
            for item in self.state["plan"]:
                if item["status"] != "completed":
                    if not item.get("started_at"):
                        item["duration_ms"] = None
                    else:
                        item["duration_ms"] = _elapsed_ms(item.get("started_at"),now)
                    item.update({"status": "completed", "completed_at": now,"task_id":self.task_id})
            self.state["current_step"] = len(self.state["plan"])
        elif status == "failed" and self.state.get("current_step"):
            index = min(int(self.state["current_step"]) - 1, len(self.state["plan"]) - 1)
            item=self.state["plan"][index]
            item.update({"status": "failed", "completed_at": self.state["finished_at"],
                         "duration_ms":_elapsed_ms(item.get("started_at"),self.state["finished_at"]),
                         "task_id":self.task_id})
        self._save()
