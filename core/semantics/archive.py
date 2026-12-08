"""Private SQLite backup and counts; observation contents never printed implicitly."""
import hashlib
import json
from pathlib import Path
import sqlite3


def _readonly(path):
    path=Path(path).resolve()
    if not path.is_file():raise FileNotFoundError(path)
    return sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)


def repository_stats(path):
    with _readonly(path) as db:
        integrity=db.execute('PRAGMA integrity_check').fetchone()[0]
        if integrity!='ok':raise ValueError('Semantic database integrity check failed')
        names={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        counts={}
        for table,key in [('confirmed_knowledge','entry_version_count'),('knowledge_observations','observation_count'),('knowledge_uses','use_receipt_count')]:
            counts[key]=db.execute('SELECT COUNT(*) FROM '+table).fetchone()[0] if table in names else 0
        states={}
        if 'confirmed_knowledge' in names:
            for (raw,) in db.execute('SELECT record FROM confirmed_knowledge k WHERE version=(SELECT MAX(version) FROM confirmed_knowledge v WHERE v.entry_id=k.entry_id)'):
                state=json.loads(raw)['status'];states[state]=states.get(state,0)+1
        if 'knowledge_definitions' in names:
            counts['business_definition_version_count']=db.execute('SELECT COUNT(*) FROM knowledge_definitions').fetchone()[0]
            definition_states={}
            for (raw,) in db.execute('SELECT record FROM knowledge_definitions k WHERE version=(SELECT MAX(version) FROM knowledge_definitions v WHERE v.entry_id=k.entry_id)'):
                state=json.loads(raw)['status'];definition_states[state]=definition_states.get(state,0)+1
            counts['business_definition_states']=definition_states
            counts['business_definition_retrieval_count']=db.execute('SELECT COUNT(*) FROM knowledge_definition_uses').fetchone()[0] if 'knowledge_definition_uses' in names else 0
    return dict(integrity=integrity,latest_states=states,**counts)


def backup_repository(source,output):
    """Consistent SQLite snapshot, exclusive target; never alters source or promotes rules."""
    output=Path(output).resolve();output.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    # Open source before reserving target, avoiding a misleading empty backup on missing source.
    with _readonly(source) as original:
        with output.open('xb'):pass
        output.chmod(0o600)
        with sqlite3.connect(output) as target:original.backup(target)
    return {**repository_stats(output),'sha256':hashlib.sha256(output.read_bytes()).hexdigest(),
            'automatic_approval':False,'database_modified':False}
