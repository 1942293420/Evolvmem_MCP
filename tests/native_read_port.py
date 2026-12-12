'''Bounded native qualification graph derived from synthetic SQLite rows only.'''
import json


def native_rows(cursor, sql, params, row):
    raw = cursor.raw
    from evolvmem.pg_business_core.native_qualification_sql import BATCH, READ_CONTEXT
    if sql == READ_CONTEXT:
        return cursor.values([(1, 'native-v1', row['policy_epoch'], row['route_epoch'], 1)])
    if sql == BATCH:
        library, project, ids = params
        def records(table, condition, args):
            cur = raw.db.execute('SELECT * FROM '+table+' WHERE library_id=? AND '+condition,
                                 (library, *args))
            return [dict(zip((column[0] for column in cur.description), values)) for values in cur]
        graphs = []
        for ident in ids:
            items = records('context_items','project_id=? AND id=?',(project,ident))
            if not items: continue
            item = items[0]
            for key in ('tags','projects'): item[key] = json.loads(item[key])
            item['personal_general'] = bool(item['personal_general'])
            def related(table):
                return records(table,'project_id=? AND item_id=?',(project,ident))
            registry = records('context_project_registry','project_uuid=? AND project=?',(project,item['project']))
            registry = [dict(r,project_id=project) for r in registry]
            sources = [dict(s, qualification=None) for s in related('context_sources')]
            l1 = next((layer['content_hash'] for layer in related('context_layers') if layer['layer']=='l1'),None)
            graphs.append((ident, dict(item=item, item_l1_hash=l1, learning=[], decision=[],
                resolution=related('context_project_resolutions'), registry=registry,
                sources=sources, derivations=[], evidence=[], rollup=[])))
        return cursor.values(graphs)
