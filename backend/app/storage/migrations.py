import sqlite3


def scrub_legacy_ocr(connection: sqlite3.Connection) -> None:
    """Remove raw OCR and arbitrary historical failure text before serving the UI."""
    version, = connection.execute("PRAGMA user_version").fetchone()
    if version >= 1:
        return

    connection.execute("PRAGMA secure_delete=ON")
    with connection:
        connection.execute("UPDATE mask_detections SET detected_text=NULL WHERE detected_text IS NOT NULL")
        connection.execute("""
            UPDATE mask_jobs
            SET error_message='Historical job error details removed.'
            WHERE error_message IS NOT NULL AND error_message NOT IN (
                'Job rejected by operator.', 'No instances resolved for processing.', 'No approved regions.'
            )
        """)
        connection.execute("""
            UPDATE mask_outputs
            SET error_message=CASE
                WHEN status IN ('validation_failed', 'validation_warning')
                    OR error_message LIKE 'Validation warning: %'
                THEN 'Historical post-masking validation details removed.'
                ELSE 'Historical output error details removed.'
            END
            WHERE error_message IS NOT NULL AND error_message NOT IN (
                'No masking regions needed.', 'No approved regions to mask.'
            )
        """)
        connection.execute("""
            UPDATE mask_audit_events
            SET payload_json=json_remove(payload_json, '$.detail', '$.error')
            WHERE json_valid(payload_json)
              AND (json_type(payload_json, '$.detail') IS NOT NULL OR json_type(payload_json, '$.error') IS NOT NULL)
        """)

    # Rewrite free pages and discard the old WAL before marking the migration complete.
    connection.execute("VACUUM")
    busy, _, _ = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    if busy:
        raise RuntimeError("Stop other database connections before upgrading PACS Perde.")
    with connection:
        connection.execute("PRAGMA user_version=1")
