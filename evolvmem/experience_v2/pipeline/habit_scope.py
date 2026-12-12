"""Read-only attribution for an otherwise unscoped personal habit observation.

Use an already established project, never a guessed folder name. This is not
a project assignment and must not change normal retrieval or archive access.
"""
from __future__ import annotations


def verified_projects(conn, archive_ids: list[int]) -> dict[int, str]:
    if not archive_ids:
        return {}
    # All keys are from this owner's filtered personal reader. Only the
    # single-archive block for the current, fully received upload qualifies.
    # Ambiguity, contradictory attribution or a withdrawal wins over recovery.
    rows = conn.execute(
        """SELECT a.id, min(u.project)
        FROM em_runtime.session_archives a
        JOIN em_runtime.lan_session_uploads u ON u.archive_id=a.id AND u.device_id=a.device_id
            AND u.sha256=a.payload_sha256 AND u.received_bytes=u.total_bytes AND u.total_bytes>0
        JOIN em_runtime.lan_session_heads h ON (h.device_id,h.session_id,h.sha256)=(u.device_id,u.session_id,u.sha256)
        JOIN em_runtime.context_project_registry r ON r.project=u.project AND r.status='active'
        JOIN em_history.blocks b ON b.device_id=u.device_id AND b.native_session_id=u.session_id
            AND b.adapter=a.adapter AND b.source_archive_ids='['||a.id::text||']'
        JOIN em_history.block_projects bp ON bp.block_id=b.block_id AND bp.project=u.project
            AND bp.evidence='live_sync'
        JOIN em_history.projects p ON p.project=u.project AND p.status='active'
        WHERE a.id=ANY(%s::bigint[]) AND a.state='available' AND a.project=''
          AND u.attribution_reason='' AND u.session_id<>'' AND u.device_id<>''
          AND u.declared_project IN ('',u.project)
          AND lower(trim(u.project)) NOT IN ('','general','codex','unknown','(unknown)','unbound','__unbound__')
          AND NOT EXISTS (SELECT 1 FROM em_runtime.archive_source_exclusions x WHERE x.archive_id=a.id)
          AND NOT EXISTS (SELECT 1 FROM em_runtime.lan_session_uploads other WHERE other.archive_id=a.id
              AND (other.device_id,other.session_id,other.sha256)<>(u.device_id,u.session_id,u.sha256))
          AND NOT EXISTS (SELECT 1 FROM em_history.block_projects other
              WHERE other.block_id=b.block_id AND other.project<>u.project)
          AND NOT EXISTS (SELECT 1 FROM em_history.blocks other WHERE other.block_id<>b.block_id
              AND other.device_id=b.device_id AND other.native_session_id=b.native_session_id
              AND other.adapter=b.adapter)
          AND NOT EXISTS (SELECT 1 FROM em_history.management_trash t WHERE
              (t.kind='project' AND coalesce(nullif(t.project,''),t.key)=u.project)
              OR (t.kind IN ('block','project_block') AND t.key IN (b.block_id,'archive:'||a.id::text)))
          AND NOT EXISTS (SELECT 1 FROM em_runtime.context_sources src
              JOIN em_runtime.context_items i ON i.id=src.item_id AND i.status='active'
              JOIN em_runtime.context_project_resolutions res ON res.item_id=i.id
              WHERE src.archive_id=a.id AND i.content_type='session_summary'
                AND (res.resolution_state IS DISTINCT FROM 'resolved'
                  OR res.resolved_project IS DISTINCT FROM u.project))
        GROUP BY a.id HAVING count(*)=1""",
        (archive_ids,),
    ).fetchall()
    return dict(rows)
