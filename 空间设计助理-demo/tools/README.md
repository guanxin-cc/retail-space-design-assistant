# Agent Tool Layer

`tools` is the common entry point for callable project tools. `tools/project_tools.py` owns the central tool definitions and registration; workflow code calls `call_tool(name, **arguments)` and records returned data through `TaskState.record_tool_result`; later LLM steps receive those stored results as explicit context. A few mature implementations remain in `server.py` and are injected into this package as adapters so they can continue using existing request and configuration services.

## Registered tools

| Tool | Implementation | Purpose |
|---|---|---|
| `extract_project_documents` | `server.extract_with_llm` | Structure the project brief and brand manual. |
| `read_survey_drawings` | `server.analyze_uploaded_surveys` | Parse measurement DXFs and return drawing facts. |
| `search_history_case` | `tools.history_retrieval.closest_history_case` | Rank usable archived cases. |
| `package_history_case_exports` | `server.prepare_history_match_exports` | Package the selected case DXFs and convert its drawings to an intermediate PDF. |
| `deepen_store_drawings` | `server.generate_drawing_bundle` | Generate editable plan/elevation/material drawings. |
| `load_history_analysis_context` | `tools.history_case.load_history_analysis_context` | Assemble current-project facts and the selected case card as model context. |
| `validate_history_case_analysis` | `tools.history_case.validate_history_case_analysis` | Normalize the analysis schema and remove borrowable claims whose evidence cannot be matched to the loaded context. |
| `generate_history_analysis_pdf` | `tools.history_case.generate_history_analysis_pdf` | Render the analysis and append the selected case drawing pages. |

The Gateway remains outside the Agent tool registry. It authenticates channel users, receives messages, and sends results. In particular, Feishu file upload/send is a channel delivery action, not an analysis tool.

## Historical-case sequence

`search_history_case` → `package_history_case_exports` → `load_history_analysis_context` → LLM analysis using `skills/historical-case-analysis/SKILL.md` → `validate_history_case_analysis` → `generate_history_analysis_pdf` → Gateway delivers the resulting PDF.

Each tool result is written to the task's `task_details/` directory and referenced in `task_state.json` so the next step can inspect the evidence rather than relying on hidden in-memory state.
