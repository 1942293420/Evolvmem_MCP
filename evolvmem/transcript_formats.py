"""Explicit native format dispatch. Never guess a client from body text."""
from evolvmem.lan_sharing import LanError
CODEX_FORMAT='codex-jsonl'
DSH_FORMAT='dsh-session-jsonl-v1'
ANTIGRAVITY_FORMAT='antigravity-session-jsonl-v1'
SOURCE_FORMATS=(CODEX_FORMAT,DSH_FORMAT,ANTIGRAVITY_FORMAT)

def source_format(value=CODEX_FORMAT):
    if value not in SOURCE_FORMATS:raise LanError('unsupported_source_format')
    return value

def adapter_name(value=CODEX_FORMAT):
    fmt=source_format(value)
    if fmt==DSH_FORMAT:return 'dsh'
    if fmt==ANTIGRAVITY_FORMAT:return 'antigravity'
    return 'codex'

def parse_transcript(raw,session_id,format=CODEX_FORMAT):
    fmt=source_format(format)
    if fmt==DSH_FORMAT:
        from evolvmem.dsh_transcript import parse_transcript as parse
    elif fmt==ANTIGRAVITY_FORMAT:
        from evolvmem.antigravity_transcript import parse_transcript as parse
    else:
        from evolvmem.codex_transcript import parse_transcript as parse
    return parse(raw,session_id)

def workspace_details(rows,format=CODEX_FORMAT):
    fmt=source_format(format)
    if fmt==DSH_FORMAT:
        from evolvmem.dsh_transcript import workspace_details as details
    elif fmt==ANTIGRAVITY_FORMAT:
        from evolvmem.antigravity_transcript import workspace_details as details
    else:
        from evolvmem.codex_transcript import workspace_details as details
    return details(rows)
