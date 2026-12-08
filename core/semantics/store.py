"""Append-only knowledge versions; no database or model access."""
import json
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path
from .terms import matches_term, validate_term_metadata
from .validation import canonical_json as _json, fingerprint as _sha, nonempty_text as _text, sha256_text as _fingerprint


class KnowledgeStore:
    def __init__(self,path,readonly=False):
        if type(readonly) is not bool:
            raise ValueError('readonly must be boolean')
        self.path=str(path)
        self.readonly=readonly
        if readonly:
            with self._connect():
                pass
            return
        Path(path).parent.mkdir(parents=True,exist_ok=True)
        with self._connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS confirmed_knowledge (entry_id TEXT NOT NULL, version INTEGER NOT NULL, payload TEXT NOT NULL, record TEXT NOT NULL, PRIMARY KEY(entry_id,version))')
            db.execute('CREATE TABLE IF NOT EXISTS knowledge_uses (sha256 TEXT PRIMARY KEY, record TEXT NOT NULL)')

    def _connect(self):
        if self.readonly:
            path=Path(self.path).resolve()
            if not path.is_file():
                raise FileNotFoundError(path)
            return sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)
        return sqlite3.connect(self.path)

    def put(self,entry):
        return self.put_many([entry])[0]

    @staticmethod
    def _validate_entry(entry):
        """Prepare every payload before opening the atomic write transaction."""
        if not isinstance(entry,dict):
            raise ValueError('Knowledge entry must be an object')
        value=json.loads(_json(entry))
        for key in ('entry_id','term','source_id','organization','reviewer'):
            _text(value.get(key),key)
        _fingerprint(value.get('schema_sha256'))
        if value.get('role') not in {'finance','it'}:
            raise ValueError('Human role required')
        if value.get('status') not in {'approved','proposed','conflicted','rejected','revoked','superseded'}:
            raise ValueError('Explicit confirmation status required')
        if value.get('kind') not in {'mapping','join','formula','negative_fact','term'}:
            raise ValueError('Unsupported knowledge kind')
        version=value.get('version')
        if type(version) is not int or version<1:
            raise ValueError('Positive version required')
        for key in ('raw_feedback_refs','scope'):
            if not isinstance(value.get(key),list) or not value[key] or any(not isinstance(s,str) or not s.strip() for s in value[key]):
                raise ValueError(f'{key} required')
        start=date.fromisoformat(value['valid_from'])
        if value.get('valid_until') and date.fromisoformat(value['valid_until'])<start:
            raise ValueError('Invalid validity interval')
        validate_term_metadata(value.get('content'))
        value.pop('sha256',None)
        value.pop('created_at',None)
        return value,_json(value)

    def put_many(self,entries,*,expected_heads=None,observation_pins=None):
        """Atomically append a fully validated list, returning records in input order.

        Identical versions replay their original records. Optional heads and exact
        observation TEXT pins are checked after BEGIN IMMEDIATE, before appending,
        so an adoption cannot race a concurrent withdrawal or changed source.
        """
        if self.readonly:
            raise PermissionError('Knowledge store is readonly')
        if not isinstance(entries,list):
            raise ValueError('Knowledge entries must be an explicit list')
        prepared=[self._validate_entry(entry) for entry in entries]
        heads={} if expected_heads is None else dict(expected_heads) if isinstance(expected_heads,dict) else None
        pins={} if observation_pins is None else dict(observation_pins) if isinstance(observation_pins,dict) else None
        if heads is None or pins is None:
            raise ValueError('Expected heads and observation pins must be objects')
        for entry_id,expected in heads.items():
            _text(entry_id,'entry_id')
            if expected is not None:
                _fingerprint(expected)
        for observation_sha,original in pins.items():
            _fingerprint(observation_sha)
            _text(original,'observation record')
        records=[]
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            for entry_id,expected in heads.items():
                head=db.execute('SELECT record FROM confirmed_knowledge WHERE entry_id=? ORDER BY version DESC LIMIT 1',(entry_id,)).fetchone()
                actual=json.loads(head[0]) if head else None
                if actual is not None and actual.get('sha256')!=_sha({k:v for k,v in actual.items() if k not in {'sha256','created_at'}}):
                    raise ValueError('Knowledge head fingerprint mismatch')
                if (actual['sha256'] if actual else None)!=expected:
                    raise ValueError('Knowledge head changed before atomic append')
            if pins and not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_observations'").fetchone():
                raise ValueError('Pinned observation is unavailable')
            for observation_sha,original in pins.items():
                stored=db.execute('SELECT record FROM knowledge_observations WHERE sha256=?',(observation_sha,)).fetchone()
                if not stored or stored[0]!=original:
                    raise ValueError('Pinned observation changed before atomic append')
            for value,encoded in prepared:
                version=value['version']
                prior=db.execute('SELECT payload,record FROM confirmed_knowledge WHERE entry_id=? AND version=?',(value['entry_id'],version)).fetchone()
                if prior:
                    if prior[0]!=encoded:
                        raise ValueError('Knowledge version is immutable')
                    records.append(json.loads(prior[1]))
                    continue
                maximum=db.execute('SELECT MAX(version) FROM confirmed_knowledge WHERE entry_id=?',(value['entry_id'],)).fetchone()[0]
                if maximum is not None and version<=maximum:
                    raise ValueError('Knowledge versions must increase')
                record=dict(value,sha256=_sha(value),created_at=datetime.now(timezone.utc).isoformat())
                db.execute('INSERT INTO confirmed_knowledge VALUES(?,?,?,?)',(value['entry_id'],version,encoded,_json(record)))
                records.append(record)
        return records

    def history(self,entry_id):
        with self._connect() as db:
            return [json.loads(r[0]) for r in db.execute('SELECT record FROM confirmed_knowledge WHERE entry_id=? ORDER BY version',(entry_id,))]

    def retrieve(self,term,source_id,organization,schema_sha256,on_date):
        when=date.fromisoformat(on_date)
        with self._connect() as db:
            rows=db.execute('SELECT k.record FROM confirmed_knowledge k WHERE version=(SELECT MAX(version) FROM confirmed_knowledge v WHERE v.entry_id=k.entry_id)').fetchall()
        latest=[json.loads(r[0]) for r in rows]
        for record in latest:
            if record.get('sha256') != _sha({k:v for k,v in record.items() if k not in {'sha256','created_at'}}):
                raise ValueError('Knowledge entry fingerprint mismatch')
        applicable=[r for r in latest if r['status']=='approved'
            and (r['source_id'],r['organization'],r['schema_sha256'])==(source_id,organization,schema_sha256)
            and date.fromisoformat(r['valid_from'])<=when
            and (not r.get('valid_until') or when<=date.fromisoformat(r['valid_until']))]
        by_id={r['entry_id']:r for r in applicable}
        superseded=set()
        for replacement in applicable:
            target_id=replacement.get('supersedes')
            original=by_id.get(target_id) if isinstance(target_id,str) else None
            if original and replacement['term']==original['term'] and replacement['kind']==original['kind'] and set(replacement['scope'])==set(original['scope']):
                superseded.add(original['entry_id'])
        return [r for r in applicable if r['entry_id'] not in superseded and matches_term(r,term)]

    def record_use(self,entries,used_at,scope,input_sha256):
        """Persist a deterministic receipt of the exact versions a caller used."""
        if self.readonly:
            raise PermissionError('Knowledge store is readonly')
        _text(used_at,'used_at')
        _fingerprint(input_sha256)
        if not isinstance(scope,list) or not scope:
            raise ValueError('Explicit use scope required')
        for entry in entries:
            history=self.history(entry['entry_id'])
            if not history or history[-1]!=entry or entry['status']!='approved':
                raise ValueError('Only stored approved entries may be used')
        receipt=dict(schema_version=1,entries=[{'entry_id':e['entry_id'],'version':e['version'],'sha256':e['sha256']} for e in entries], used_at=used_at,scope=scope,input_sha256=input_sha256)
        receipt['sha256']=_sha(receipt)
        with self._connect() as db:
            db.execute('INSERT OR IGNORE INTO knowledge_uses VALUES(?,?)',(receipt['sha256'],_json(receipt)))
        return receipt
