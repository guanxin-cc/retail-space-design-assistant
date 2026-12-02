"""SQLite-backed designer identity, project and long-term memory store.

Original documents and drawings remain on disk; SQLite stores ownership,
versions, workflow references and structured memory snapshots.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import secrets
import shutil
import sqlite3
import uuid
from pathlib import Path


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_name(value: str) -> str:
    name = Path(str(value or "file").replace("\\", "/")).name
    name = re.sub(r"[^\w.\-\u4e00-\u9fff]", "_", name).strip("._")
    return (name or "file")[:140]


class ProjectMemoryStore:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self.data_dir = self.root / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "project_memory.sqlite3"
        self.project_files_root = self.data_dir / "projects"
        self.project_files_root.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self):
        db = sqlite3.connect(self.db_path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def _initialize(self):
        with self._connect() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS designer_accounts (
                designer_id TEXT PRIMARY KEY,
                display_name TEXT NOT NULL DEFAULT '',
                active_project_id TEXT,
                status TEXT NOT NULL DEFAULT 'active',
                merged_into TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS channel_identities (
                channel TEXT NOT NULL,
                tenant_id TEXT NOT NULL DEFAULT '',
                external_user_id TEXT NOT NULL,
                designer_id TEXT NOT NULL REFERENCES designer_accounts(designer_id),
                created_at TEXT NOT NULL,
                linked_at TEXT NOT NULL,
                PRIMARY KEY(channel, tenant_id, external_user_id)
            );
            CREATE INDEX IF NOT EXISTS idx_channel_identity_designer
                ON channel_identities(designer_id);
            CREATE TABLE IF NOT EXISTS identity_pair_codes (
                code_hash TEXT PRIMARY KEY,
                designer_id TEXT NOT NULL REFERENCES designer_accounts(designer_id),
                expires_at TEXT NOT NULL,
                used_at TEXT,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS designer_preferences (
                designer_id TEXT PRIMARY KEY REFERENCES designer_accounts(designer_id),
                preferences_json TEXT NOT NULL,
                version INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS projects (
                project_id TEXT PRIMARY KEY,
                designer_id TEXT NOT NULL REFERENCES designer_accounts(designer_id),
                project_name TEXT NOT NULL DEFAULT '',
                brand TEXT NOT NULL DEFAULT '',
                store_type TEXT NOT NULL DEFAULT '',
                target_area_m2 REAL,
                identity_fingerprint TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_projects_owner ON projects(designer_id, updated_at);
            CREATE UNIQUE INDEX IF NOT EXISTS idx_project_identity
                ON projects(designer_id, identity_fingerprint);
            CREATE TABLE IF NOT EXISTS project_files (
                file_id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
                file_kind TEXT NOT NULL,
                filename TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                version INTEGER NOT NULL,
                relative_path TEXT NOT NULL,
                source_channel TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                UNIQUE(project_id, file_kind, sha256)
            );
            CREATE INDEX IF NOT EXISTS idx_project_files_project ON project_files(project_id, file_kind);
            CREATE TABLE IF NOT EXISTS project_memories (
                memory_id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
                memory_type TEXT NOT NULL,
                version INTEGER NOT NULL,
                status TEXT NOT NULL,
                source_file_ids_json TEXT NOT NULL DEFAULT '[]',
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(project_id, memory_type, version)
            );
            CREATE INDEX IF NOT EXISTS idx_project_memory_current
                ON project_memories(project_id, memory_type, status, version);
            CREATE TABLE IF NOT EXISTS project_runs (
                run_id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(project_id) ON DELETE CASCADE,
                workflow TEXT NOT NULL,
                case_id TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'running',
                created_at TEXT NOT NULL,
                finished_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_project_runs_project ON project_runs(project_id, created_at);
            CREATE TABLE IF NOT EXISTS llm_context_snapshots (
                snapshot_id TEXT PRIMARY KEY,
                designer_id TEXT NOT NULL REFERENCES designer_accounts(designer_id),
                channel TEXT NOT NULL DEFAULT '',
                workflow TEXT NOT NULL DEFAULT '',
                conversation_id TEXT NOT NULL DEFAULT '',
                project_id TEXT NOT NULL DEFAULT '',
                model TEXT NOT NULL DEFAULT '',
                messages_json TEXT NOT NULL,
                context_parts_json TEXT NOT NULL DEFAULT '{}',
                char_count INTEGER NOT NULL DEFAULT 0,
                estimated_tokens INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_llm_context_owner_time
                ON llm_context_snapshots(designer_id, created_at DESC);
            """)
            account_columns={row[1] for row in db.execute("PRAGMA table_info(designer_accounts)")}
            if "active_project_id" not in account_columns:
                db.execute("ALTER TABLE designer_accounts ADD COLUMN active_project_id TEXT")

    def record_llm_context(self, designer_id: str, messages: list[dict], metadata: dict | None = None,
                           model: str = "") -> dict | None:
        """Persist the exact prompt messages sent to an LLM, without credentials or response data."""
        designer_id = str(designer_id or "").strip()
        if not designer_id:
            return None
        metadata = metadata if isinstance(metadata, dict) else {}
        safe_messages = [
            {"role": str(item.get("role") or ""), "content": str(item.get("content") or "")}
            for item in (messages or []) if isinstance(item, dict)
        ]
        serialized = json.dumps(safe_messages, ensure_ascii=False)
        parts = metadata.get("context_parts") if isinstance(metadata.get("context_parts"), dict) else {}
        now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        snapshot_id = "ctx_" + uuid.uuid4().hex[:24]
        with self._connect() as db:
            if not db.execute("SELECT 1 FROM designer_accounts WHERE designer_id=? AND status='active'", (designer_id,)).fetchone():
                return None
            db.execute(
                "INSERT INTO llm_context_snapshots(snapshot_id,designer_id,channel,workflow,conversation_id,project_id,model,messages_json,context_parts_json,char_count,estimated_tokens,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (snapshot_id, designer_id, str(metadata.get("channel") or "")[:32],
                 str(metadata.get("workflow") or "")[:100], str(metadata.get("conversation_id") or "")[:200],
                 str(metadata.get("project_id") or "")[:80], str(model or "")[:100], serialized,
                 json.dumps(parts, ensure_ascii=False, default=str),
                 sum(len(item["content"]) for item in safe_messages),
                 sum(len(item["content"]) for item in safe_messages) // 4, now),
            )
            db.execute(
                "DELETE FROM llm_context_snapshots WHERE designer_id=? AND snapshot_id NOT IN "
                "(SELECT snapshot_id FROM llm_context_snapshots WHERE designer_id=? ORDER BY created_at DESC LIMIT 200)",
                (designer_id, designer_id),
            )
        return {"snapshot_id": snapshot_id, "created_at": now}

    def list_llm_contexts(self, designer_id: str, limit: int = 60) -> list[dict]:
        designer_id = str(designer_id or "").strip()
        if not designer_id:
            return []
        limit = max(1, min(int(limit), 200))
        with self._connect() as db:
            rows = db.execute(
                "WITH RECURSIVE linked(id) AS ("
                "SELECT ? UNION ALL SELECT a.designer_id FROM designer_accounts a "
                "JOIN linked l ON a.merged_into=l.id WHERE a.status='merged'"
                ") SELECT snapshot_id,channel,workflow,conversation_id,project_id,model,messages_json,context_parts_json,char_count,estimated_tokens,created_at "
                "FROM llm_context_snapshots WHERE designer_id IN (SELECT id FROM linked) ORDER BY created_at DESC LIMIT ?",
                (designer_id, limit),
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            for field in ("messages_json", "context_parts_json"):
                try:
                    item[field.removesuffix("_json")] = json.loads(item.pop(field))
                except (json.JSONDecodeError, TypeError):
                    item[field.removesuffix("_json")] = [] if field == "messages_json" else {}
            result.append(item)
        return result

    @staticmethod
    def _identity_key(channel: str, tenant_id: str, external_user_id: str):
        channel = str(channel or "").strip().lower()
        if channel not in {"web", "feishu", "wecom", "scheduler"}:
            raise ValueError("不支持的设计师身份渠道。")
        external_user_id = str(external_user_id or "").strip()
        if not external_user_id:
            raise ValueError("Gateway 未提供可用的渠道用户 ID。")
        return channel, str(tenant_id or "").strip(), external_user_id[:200]

    def resolve_designer_id(self, channel: str, external_user_id: str, tenant_id: str = "") -> str:
        key = self._identity_key(channel, tenant_id, external_user_id)
        now = _now()
        with self._connect() as db:
            row = db.execute("SELECT designer_id FROM channel_identities WHERE channel=? AND tenant_id=? AND external_user_id=?", key).fetchone()
            if row:
                return row["designer_id"]
            designer_id = "d_" + uuid.uuid4().hex[:24]
            db.execute("INSERT INTO designer_accounts(designer_id,created_at,updated_at) VALUES(?,?,?)", (designer_id, now, now))
            db.execute("INSERT INTO channel_identities(channel,tenant_id,external_user_id,designer_id,created_at,linked_at) VALUES(?,?,?,?,?,?)", (*key, designer_id, now, now))
            return designer_id

    def issue_pair_code(self, channel: str, external_user_id: str, tenant_id: str = "") -> dict:
        designer_id = self.resolve_designer_id(channel, external_user_id, tenant_id)
        code = secrets.token_urlsafe(9).replace("-", "A").replace("_", "B").upper()
        now = datetime.now(timezone.utc)
        with self._connect() as db:
            db.execute("INSERT INTO identity_pair_codes(code_hash,designer_id,expires_at,created_at) VALUES(?,?,?,?)",
                       (hashlib.sha256(code.encode()).hexdigest(), designer_id,
                        (now + timedelta(minutes=10)).isoformat(timespec="seconds"), now.isoformat(timespec="seconds")))
        return {"designer_id": designer_id, "code": code, "expires_in_seconds": 600}

    def bind_identity(self, channel: str, external_user_id: str, code: str, tenant_id: str = "") -> str:
        key = self._identity_key(channel, tenant_id, external_user_id)
        code_hash = hashlib.sha256(str(code or "").strip().upper().encode()).hexdigest()
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            pair = db.execute("SELECT designer_id,expires_at,used_at FROM identity_pair_codes WHERE code_hash=?", (code_hash,)).fetchone()
            if not pair or pair["used_at"] or pair["expires_at"] <= now:
                raise ValueError("绑定码无效、已使用或已过期，请重新生成。")
            target_id = pair["designer_id"]
            current = db.execute("SELECT designer_id FROM channel_identities WHERE channel=? AND tenant_id=? AND external_user_id=?", key).fetchone()
            source_id = current["designer_id"] if current else None
            if source_id and source_id != target_id:
                # The explicit one-time code is the user's instruction to merge these identities.
                conflicts = db.execute("SELECT p.project_id,p.identity_fingerprint FROM projects p JOIN projects t ON t.designer_id=? AND t.identity_fingerprint=p.identity_fingerprint WHERE p.designer_id=?", (target_id, source_id)).fetchall()
                for conflict in conflicts:
                    db.execute("UPDATE projects SET identity_fingerprint=? WHERE project_id=?",
                               (conflict["identity_fingerprint"] + ":linked:" + source_id, conflict["project_id"]))
                db.execute("UPDATE projects SET designer_id=?,updated_at=? WHERE designer_id=?", (target_id, now, source_id))
                source_pref = db.execute("SELECT preferences_json FROM designer_preferences WHERE designer_id=?", (source_id,)).fetchone()
                target_pref = db.execute("SELECT 1 FROM designer_preferences WHERE designer_id=?", (target_id,)).fetchone()
                if source_pref and not target_pref:
                    db.execute("UPDATE designer_preferences SET designer_id=?,updated_at=? WHERE designer_id=?", (target_id, now, source_id))
                db.execute("UPDATE channel_identities SET designer_id=?,linked_at=? WHERE designer_id=?", (target_id, now, source_id))
                source_active=db.execute("SELECT active_project_id FROM designer_accounts WHERE designer_id=?",(source_id,)).fetchone()
                target_active=db.execute("SELECT active_project_id FROM designer_accounts WHERE designer_id=?",(target_id,)).fetchone()
                if source_active and source_active["active_project_id"] and target_active and not target_active["active_project_id"]:
                    db.execute("UPDATE designer_accounts SET active_project_id=? WHERE designer_id=?",(source_active["active_project_id"],target_id))
                db.execute("UPDATE designer_accounts SET status='merged',merged_into=?,updated_at=? WHERE designer_id=?", (target_id, now, source_id))
            elif not source_id:
                db.execute("INSERT INTO designer_accounts(designer_id,created_at,updated_at) VALUES(?,?,?)", (target_id, now, now)) if not db.execute("SELECT 1 FROM designer_accounts WHERE designer_id=?", (target_id,)).fetchone() else None
                db.execute("INSERT INTO channel_identities(channel,tenant_id,external_user_id,designer_id,created_at,linked_at) VALUES(?,?,?,?,?,?)", (*key, target_id, now, now))
            db.execute("UPDATE identity_pair_codes SET used_at=? WHERE code_hash=?", (now, code_hash))
            db.commit()
        return target_id

    @staticmethod
    def _fingerprint(inputs: list[dict]) -> tuple[str, list[tuple[dict, str, bytes]]]:
        prepared = []
        for item in inputs or []:
            content = item.get("content")
            if not isinstance(content, bytes) or not content:
                continue
            digest = hashlib.sha256(content).hexdigest()
            prepared.append((item, digest, content))
        if not any(item.get("kind") == "survey" for item, _, _ in prepared):
            return "", prepared
        parts = sorted(f"{x.get('kind')}:{digest}" for x, digest, _ in prepared)
        return hashlib.sha256("\n".join(parts).encode()).hexdigest(), prepared

    def begin_project_run(self, designer_id: str, case_id: str, workflow: str,
                          inputs: list[dict], project_id: str = "", channel: str = "") -> dict | None:
        """Create/reuse a project only after the full brief/brand/survey set is present."""
        fingerprint, prepared = self._fingerprint(inputs)
        kinds = {item.get("kind") for item, _, _ in prepared}
        now = _now()
        with self._connect() as db:
            if project_id:
                project = db.execute("SELECT project_id FROM projects WHERE project_id=? AND designer_id=?", (project_id, designer_id)).fetchone()
                if not project:
                    raise ValueError("项目编号不存在或不属于当前设计师账号。")
                resolved_project = project_id
            elif fingerprint and {"brief", "brand", "survey"}.issubset(kinds):
                project = db.execute("SELECT project_id FROM projects WHERE designer_id=? AND identity_fingerprint=?", (designer_id, fingerprint)).fetchone()
                resolved_project = project["project_id"] if project else "p_" + uuid.uuid4().hex[:24]
                if not project:
                    db.execute("INSERT INTO projects(project_id,designer_id,identity_fingerprint,created_at,updated_at) VALUES(?,?,?,?,?)",
                               (resolved_project, designer_id, fingerprint, now, now))
            else:
                return None
            files_root = self.project_files_root / resolved_project / "source_files"
            files_root.mkdir(parents=True, exist_ok=True)
            file_ids = {"brief": [], "brand": [], "survey": []}
            for item, digest, content in prepared:
                kind = str(item.get("kind") or "other")
                existing = db.execute("SELECT file_id FROM project_files WHERE project_id=? AND file_kind=? AND sha256=?", (resolved_project, kind, digest)).fetchone()
                if existing:
                    file_ids.setdefault(kind, []).append(existing["file_id"])
                    continue
                version_row = db.execute("SELECT COALESCE(MAX(version),0) AS version FROM project_files WHERE project_id=? AND file_kind=?", (resolved_project, kind)).fetchone()
                version = int(version_row["version"] or 0) + 1
                filename = _safe_name(item.get("filename") or f"{kind}_{version}")
                relative = Path("source_files") / kind / f"v{version:03d}_{digest[:10]}_{filename}"
                target = (self.project_files_root / resolved_project / relative).resolve()
                if not target.is_relative_to((self.project_files_root / resolved_project).resolve()):
                    raise ValueError("输入文件名无效。")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
                file_id = "f_" + uuid.uuid4().hex[:24]
                db.execute("INSERT INTO project_files(file_id,project_id,file_kind,filename,sha256,version,relative_path,source_channel,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                           (file_id, resolved_project, kind, filename, digest, version, relative.as_posix(), channel, now))
                file_ids.setdefault(kind, []).append(file_id)
            run_id = "r_" + uuid.uuid4().hex[:24]
            db.execute("INSERT INTO project_runs(run_id,project_id,workflow,case_id,status,created_at) VALUES(?,?,?,?,?,?)",
                       (run_id, resolved_project, workflow, case_id, "running", now))
            db.execute("UPDATE projects SET updated_at=? WHERE project_id=?", (now, resolved_project))
            db.execute("UPDATE designer_accounts SET active_project_id=?,updated_at=? WHERE designer_id=?",(resolved_project,now,designer_id))
            return {"project_id": resolved_project, "run_id": run_id, "file_ids": file_ids,
                    "files_root": str(files_root), "identity_fingerprint": fingerprint}

    def update_project_profile(self, project_id: str, designer_id: str, **fields):
        allowed = {"project_name", "brand", "store_type", "target_area_m2"}
        updates = {key: fields[key] for key in allowed if key in fields and fields[key] is not None
                   and not (isinstance(fields[key], str) and not fields[key].strip())}
        if not updates: return
        updates["updated_at"] = _now()
        sql = "UPDATE projects SET " + ",".join(f"{key}=?" for key in updates) + " WHERE project_id=? AND designer_id=?"
        with self._connect() as db:
            db.execute(sql, (*updates.values(), project_id, designer_id))

    def save_memory(self, project_id: str, memory_type: str, payload: dict,
                    source_file_ids: list[str] | None = None, status: str = "extracted"):
        now = _now()
        with self._connect() as db:
            row = db.execute("SELECT COALESCE(MAX(version),0) AS version FROM project_memories WHERE project_id=? AND memory_type=?", (project_id, memory_type)).fetchone()
            version = int(row["version"] or 0) + 1
            db.execute("UPDATE project_memories SET status='superseded' WHERE project_id=? AND memory_type=? AND status!='superseded'", (project_id, memory_type))
            memory_id = "m_" + uuid.uuid4().hex[:24]
            db.execute("INSERT INTO project_memories(memory_id,project_id,memory_type,version,status,source_file_ids_json,payload_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
                       (memory_id, project_id, memory_type, version, status,
                        json.dumps(source_file_ids or [], ensure_ascii=False),
                        json.dumps(payload, ensure_ascii=False, default=str), now))
            return {"memory_id": memory_id, "version": version, "status": status}

    def finish_run(self, run_id: str, status: str):
        with self._connect() as db:
            db.execute("UPDATE project_runs SET status=?,finished_at=? WHERE run_id=?", (status, _now(), run_id))

    def list_projects(self, designer_id: str) -> list[dict]:
        with self._connect() as db:
            rows = db.execute("SELECT project_id,project_name,brand,store_type,target_area_m2,status,created_at,updated_at FROM projects WHERE designer_id=? ORDER BY updated_at DESC", (designer_id,)).fetchall()
            result = []
            active_row=db.execute("SELECT active_project_id FROM designer_accounts WHERE designer_id=?",(designer_id,)).fetchone()
            active_project_id=active_row["active_project_id"] if active_row else None
            for row in rows:
                item = dict(row)
                item["active"] = active_project_id == row["project_id"]
                item["files"] = [dict(file) for file in db.execute(
                    "SELECT file_kind,filename,sha256,version,created_at FROM project_files WHERE project_id=? ORDER BY file_kind,version DESC",
                    (row["project_id"],)).fetchall()]
                item["latest_memories"] = [dict(memory) for memory in db.execute(
                    "SELECT pm.memory_type,pm.version,pm.status,pm.created_at FROM project_memories pm WHERE pm.project_id=? AND pm.status!='superseded' AND pm.version=(SELECT MAX(latest.version) FROM project_memories latest WHERE latest.project_id=pm.project_id AND latest.memory_type=pm.memory_type AND latest.status!='superseded') ORDER BY pm.memory_type",
                    (row["project_id"],)).fetchall()]
                result.append(item)
            return result

    def get_project_memory_snapshot(self, designer_id: str, project_id: str) -> dict:
        with self._connect() as db:
            project=db.execute("SELECT project_id,project_name,brand,store_type,target_area_m2,status,created_at,updated_at FROM projects WHERE project_id=? AND designer_id=?",(project_id,designer_id)).fetchone()
            if not project:
                raise ValueError("项目编号不存在或不属于当前设计师账号。")
            memories=db.execute("SELECT memory_type,version,status,source_file_ids_json,payload_json,created_at FROM project_memories WHERE project_id=? AND status!='superseded' ORDER BY memory_type,version DESC",(project_id,)).fetchall()
            files=db.execute("SELECT file_id,file_kind,filename,sha256,version,relative_path,source_channel,created_at FROM project_files WHERE project_id=? ORDER BY file_kind,version DESC",(project_id,)).fetchall()
            runs=db.execute("SELECT run_id,workflow,case_id,status,created_at,finished_at FROM project_runs WHERE project_id=? ORDER BY created_at DESC",(project_id,)).fetchall()
        parsed=[]
        seen=set()
        for memory in memories:
            if memory["memory_type"] in seen: continue
            seen.add(memory["memory_type"])
            item=dict(memory)
            for field in ("source_file_ids_json","payload_json"):
                try:item[field.removesuffix("_json")]=json.loads(item.pop(field))
                except json.JSONDecodeError:item[field.removesuffix("_json")]=None
            parsed.append(item)
        return {"project":dict(project),"memories":parsed,"files":[dict(row) for row in files],"runs":[dict(row) for row in runs]}

    def get_active_project_id(self, designer_id: str) -> str:
        with self._connect() as db:
            row=db.execute("SELECT active_project_id FROM designer_accounts WHERE designer_id=?",(designer_id,)).fetchone()
        return str(row["active_project_id"] or "") if row else ""

    def set_active_project(self, designer_id: str, project_id: str = ""):
        project_id=str(project_id or "").strip()
        with self._connect() as db:
            if project_id and not db.execute("SELECT 1 FROM projects WHERE project_id=? AND designer_id=?",(project_id,designer_id)).fetchone():
                raise ValueError("项目编号不存在或不属于当前设计师账号。")
            db.execute("UPDATE designer_accounts SET active_project_id=?,updated_at=? WHERE designer_id=?",(project_id or None,_now(),designer_id))

    def get_preferences(self, designer_id: str) -> dict:
        with self._connect() as db:
            row = db.execute("SELECT preferences_json FROM designer_preferences WHERE designer_id=?", (designer_id,)).fetchone()
        if not row: return {}
        try:
            value = json.loads(row["preferences_json"])
            return value if isinstance(value, dict) else {}
        except json.JSONDecodeError:
            return {}

    def set_preferences(self, designer_id: str, preferences: dict):
        value = preferences if isinstance(preferences, dict) else {}
        payload = json.dumps(value, ensure_ascii=False)
        with self._connect() as db:
            db.execute("INSERT INTO designer_preferences(designer_id,preferences_json,version,updated_at) VALUES(?,?,1,?) "
                       "ON CONFLICT(designer_id) DO UPDATE SET preferences_json=excluded.preferences_json,version=designer_preferences.version+1,updated_at=excluded.updated_at",
                       (designer_id, payload, _now()))
