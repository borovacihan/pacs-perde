import sqlite3
import json
from datetime import datetime
from typing import Optional, List, Dict, Any
from backend.app.config import DATABASE_PATH
from backend.app.storage.migrations import scrub_legacy_ocr

def get_db_connection():
    conn = sqlite3.connect(DATABASE_PATH, timeout=30.0)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = get_db_connection()
    cursor = conn.cursor()

    # 1. Create mask_jobs table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS mask_jobs (
        id TEXT PRIMARY KEY,
        status TEXT NOT NULL,
        mode TEXT NOT NULL,
        profile TEXT NOT NULL,
        created_at TEXT NOT NULL,
        started_at TEXT,
        finished_at TEXT,
        requested_by TEXT,
        resource_type TEXT NOT NULL,
        resource_ids_json TEXT NOT NULL,
        total_instances INTEGER DEFAULT 0,
        processed_instances INTEGER DEFAULT 0,
        masked_regions INTEGER DEFAULT 0,
        failed_instances INTEGER DEFAULT 0,
        review_required INTEGER DEFAULT 0,
        error_message TEXT
    );
    """)

    # 2. Create mask_detections table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS mask_detections (
        id TEXT PRIMARY KEY,
        job_id TEXT NOT NULL,
        instance_id TEXT NOT NULL,
        frame_index INTEGER DEFAULT 0,
        image_width INTEGER NOT NULL,
        image_height INTEGER NOT NULL,
        origin_x INTEGER NOT NULL,
        origin_y INTEGER NOT NULL,
        end_x INTEGER NOT NULL,
        end_y INTEGER NOT NULL,
        detected_text TEXT,
        confidence REAL,
        reason TEXT NOT NULL,
        approved INTEGER DEFAULT 0,
        applied INTEGER DEFAULT 0,
        FOREIGN KEY(job_id) REFERENCES mask_jobs(id)
    );
    """)

    # 3. Create mask_outputs table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS mask_outputs (
        id TEXT PRIMARY KEY,
        job_id TEXT NOT NULL,
        source_resource_id TEXT NOT NULL,
        output_resource_id TEXT,
        output_path TEXT,
        validated_instances_json TEXT,
        status TEXT NOT NULL,
        error_message TEXT,
        FOREIGN KEY(job_id) REFERENCES mask_jobs(id)
    );
    """)

    # Existing rows have no validated lineage and stay ineligible for export.
    columns = {row["name"] for row in cursor.execute("PRAGMA table_info(mask_outputs)")}
    if "validated_instances_json" not in columns:
        cursor.execute("ALTER TABLE mask_outputs ADD COLUMN validated_instances_json TEXT")

    # 4. Create mask_audit_events table
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS mask_audit_events (
        id TEXT PRIMARY KEY,
        job_id TEXT NOT NULL,
        event_type TEXT NOT NULL,
        actor TEXT,
        resource_id TEXT,
        payload_json TEXT,
        created_at TEXT NOT NULL,
        FOREIGN KEY(job_id) REFERENCES mask_jobs(id)
    );
    """)

    conn.commit()
    try:
        scrub_legacy_ocr(conn)
    finally:
        conn.close()

def log_audit_event(job_id: str, event_type: str, actor: str, resource_id: Optional[str] = None, payload: Optional[dict] = None):
    import uuid
    conn = get_db_connection()
    cursor = conn.cursor()
    event_id = str(uuid.uuid4())
    created_at = datetime.utcnow().isoformat() + "Z"
    payload_json = json.dumps(payload) if payload else None
    
    cursor.execute("""
        INSERT INTO mask_audit_events (id, job_id, event_type, actor, resource_id, payload_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (event_id, job_id, event_type, actor, resource_id, payload_json, created_at))
    conn.commit()
    conn.close()

# Job CRUD Helpers
def create_job_record(job_id: str, mode: str, profile: str, resource_type: str, resource_ids: list, requested_by: Optional[str] = None):
    conn = get_db_connection()
    cursor = conn.cursor()
    created_at = datetime.utcnow().isoformat() + "Z"
    cursor.execute("""
        INSERT INTO mask_jobs (
            id, status, mode, profile, created_at, requested_by, resource_type, resource_ids_json,
            total_instances, processed_instances, masked_regions, failed_instances, review_required
        ) VALUES (?, 'queued', ?, ?, ?, ?, ?, ?, 0, 0, 0, 0, 0)
    """, (job_id, mode, profile, created_at, requested_by, resource_type, json.dumps(resource_ids)))
    conn.commit()
    conn.close()
    log_audit_event(job_id, "created", requested_by or "system", resource_type, {"resource_ids": resource_ids})

def start_job_record(job_id: str, total_instances: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    started_at = datetime.utcnow().isoformat() + "Z"
    cursor.execute("""
        UPDATE mask_jobs
        SET status = 'running', started_at = ?, total_instances = ?
        WHERE id = ?
    """, (started_at, total_instances, job_id))
    conn.commit()
    conn.close()
    log_audit_event(job_id, "started", "system", None, {"total_instances": total_instances})

def update_job_progress(job_id: str, processed_instances: int, masked_regions: int, failed_instances: int, review_required: int):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        UPDATE mask_jobs
        SET processed_instances = ?, masked_regions = ?, failed_instances = ?, review_required = ?
        WHERE id = ?
    """, (processed_instances, masked_regions, failed_instances, review_required, job_id))
    conn.commit()
    conn.close()

def complete_job_record(job_id: str, status: str = "completed", error_message: Optional[str] = None):
    conn = get_db_connection()
    cursor = conn.cursor()
    finished_at = datetime.utcnow().isoformat() + "Z"
    cursor.execute("""
        UPDATE mask_jobs
        SET status = ?, finished_at = ?, error_message = ?
        WHERE id = ?
    """, (status, finished_at, error_message, job_id))
    conn.commit()
    conn.close()
    event_type_by_status = {
        "completed": "finalized",
        "failed": "failed",
        "review_required": "review_required",
        "running": "started",
        "queued": "queued",
    }
    log_audit_event(job_id, event_type_by_status.get(status, status), "system", None, {"status": status, "error": error_message})

def set_job_status(job_id: str, status: str, error_message: Optional[str] = None):
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("""
        UPDATE mask_jobs
        SET status = ?, finished_at = NULL, error_message = ?
        WHERE id = ?
    """, (status, error_message, job_id))
    conn.commit()
    conn.close()
    log_audit_event(job_id, status, "system", None, {"status": status, "error": error_message})

# Detection & Output Helpers
def insert_detection(job_id: str, instance_id: str, frame_index: int, image_width: int, image_height: int,
                     origin_x: int, origin_y: int, end_x: int, end_y: int, detected_text: Optional[str],
                     confidence: Optional[float], reason: str, approved: int = 0, applied: int = 0) -> str:
    # Keep the old argument for callers while writing only geometry and confidence.
    import uuid
    conn = get_db_connection()
    cursor = conn.cursor()
    det_id = str(uuid.uuid4())
    cursor.execute("""
        INSERT INTO mask_detections (
            id, job_id, instance_id, frame_index, image_width, image_height,
            origin_x, origin_y, end_x, end_y, confidence, reason, approved, applied
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (det_id, job_id, instance_id, frame_index, image_width, image_height,
          origin_x, origin_y, end_x, end_y, confidence, reason, approved, applied))
    conn.commit()
    conn.close()
    return det_id

def insert_output(job_id: str, source_resource_id: str, output_resource_id: Optional[str] = None,
                  output_path: Optional[str] = None, status: str = "success", error_message: Optional[str] = None,
                  *, validated_instances: Optional[Dict[str, str]] = None):
    import uuid
    conn = get_db_connection()
    cursor = conn.cursor()
    out_id = str(uuid.uuid4())
    cursor.execute("""
        INSERT INTO mask_outputs (
            id, job_id, source_resource_id, output_resource_id, output_path, status, error_message,
            validated_instances_json
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        out_id, job_id, source_resource_id, output_resource_id, output_path, status, error_message,
        json.dumps(validated_instances, sort_keys=True) if validated_instances else None,
    ))
    conn.commit()
    conn.close()

# Query Helpers
def get_job_record(job_id: str) -> Optional[dict]:
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM mask_jobs WHERE id = ?", (job_id,))
    row = cursor.fetchone()
    conn.close()
    if row:
        d = dict(row)
        d["resource_ids"] = json.loads(d.pop("resource_ids_json"))
        return d
    return None

def get_all_jobs() -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM mask_jobs ORDER BY created_at DESC")
    rows = cursor.fetchall()
    conn.close()
    
    res = []
    for row in rows:
        d = dict(row)
        d["resource_ids"] = json.loads(d.pop("resource_ids_json"))
        res.append(d)
    return res


def get_job_detections(job_id: str) -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM mask_detections WHERE job_id = ?", (job_id,))
    rows = cursor.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_job_outputs(job_id: str) -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM mask_outputs WHERE job_id = ?", (job_id,))
    rows = cursor.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def get_validated_output_instances(job_id: str) -> Dict[str, str]:
    """Return the exact derived instances and checksums validated for a finished job."""
    conn = get_db_connection()
    try:
        rows = conn.execute("""
            SELECT o.source_resource_id, o.output_resource_id,
                   o.validated_instances_json, j.resource_ids_json
            FROM mask_outputs AS o
            JOIN mask_jobs AS j ON j.id = o.job_id
            WHERE o.job_id = ? AND j.status = 'completed'
              AND o.status = 'success' AND o.error_message IS NULL
              AND o.output_resource_id IS NOT NULL AND o.output_resource_id != o.source_resource_id
              AND o.validated_instances_json IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM mask_outputs AS newer
                  WHERE newer.job_id = o.job_id AND newer.source_resource_id = o.source_resource_id
                    AND newer.rowid > o.rowid
              )
            ORDER BY o.rowid
        """, (job_id,)).fetchall()
    finally:
        conn.close()

    validated_instances = {}
    for row in rows:
        try:
            sources = json.loads(row["resource_ids_json"])
            derived = json.loads(row["validated_instances_json"])
        except (TypeError, ValueError):
            continue
        if (
            not isinstance(sources, list) or row["source_resource_id"] not in sources
            or row["output_resource_id"] in sources
            or not isinstance(derived, dict) or not derived
            or any(not isinstance(instance_id, str) or not instance_id or instance_id in sources
                   or not isinstance(digest, str) or len(digest) != 64
                   or any(char not in "0123456789abcdef" for char in digest)
                   for instance_id, digest in derived.items())
            or any(instance_id in validated_instances and validated_instances[instance_id] != digest
                   for instance_id, digest in derived.items())
        ):
            continue
        validated_instances.update(derived)
    return validated_instances


def get_audit_events(job_id: str) -> List[Dict[str, Any]]:
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM mask_audit_events WHERE job_id = ? ORDER BY created_at ASC", (job_id,))
    rows = cursor.fetchall()
    conn.close()
    return [dict(r) for r in rows]

def clear_job_history() -> Dict[str, int]:
    """
    Clears local queue/history tables only. This intentionally does not delete
    any Orthanc resources that were produced by completed masking jobs.
    """
    conn = get_db_connection()
    cursor = conn.cursor()
    counts = {}
    for table in ("mask_audit_events", "mask_outputs", "mask_detections", "mask_jobs"):
        cursor.execute(f"SELECT COUNT(*) AS count FROM {table}")
        counts[table] = int(cursor.fetchone()["count"])
        cursor.execute(f"DELETE FROM {table}")
    conn.commit()
    conn.close()
    return counts

def update_job_detection_approvals(job_id: str, approvals: List[tuple[str, bool]]):
    if not approvals:
        return

    conn = get_db_connection()
    try:
        with conn:
            conn.executemany(
                "UPDATE mask_detections SET approved = ? WHERE id = ? AND job_id = ?",
                ((int(approved), detection_id, job_id) for detection_id, approved in approvals),
            )
    finally:
        conn.close()

def mark_detections_applied(job_id: str, detection_ids: List[str]):
    if not detection_ids:
        return
    conn = get_db_connection()
    cursor = conn.cursor()
    placeholders = ",".join("?" for _ in detection_ids)
    cursor.execute(
        f"UPDATE mask_detections SET applied = 1 WHERE job_id = ? AND id IN ({placeholders})",
        [job_id, *detection_ids]
    )
    conn.commit()
    conn.close()

def get_detection(detection_id: str) -> Optional[dict]:
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM mask_detections WHERE id = ?", (detection_id,))
    row = cursor.fetchone()
    conn.close()
    return dict(row) if row else None

def delete_detection_record(detection_id: str, job_id: str) -> bool:
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM mask_detections WHERE id = ? AND job_id = ?", (detection_id, job_id))
    changes = conn.total_changes
    conn.commit()
    conn.close()
    return changes > 0

def delete_job_records(job_id: str) -> bool:
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM mask_audit_events WHERE job_id = ?", (job_id,))
    cursor.execute("DELETE FROM mask_outputs WHERE job_id = ?", (job_id,))
    cursor.execute("DELETE FROM mask_detections WHERE job_id = ?", (job_id,))
    cursor.execute("DELETE FROM mask_jobs WHERE id = ?", (job_id,))
    changes = conn.total_changes
    conn.commit()
    conn.close()
    return changes > 0


