"""Finite source-only evidence revisions with executor-owned physical measurements.

This module knows no evaluator, reference answer, credential, or report-specific
mapping. A model selects hypotheses; deterministic code captures complete schemas,
compiles probes, and freezes only the actual read-only observations.
"""
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import re
from pathlib import Path

from report_agent.agents.codex_stage import json_safe
from report_agent.agents.codex_exec import CodexExecClient
from report_agent.connectors.registered_catalog import _metadata_integer
from report_agent.connectors.preview_protocol import PreviewExecutionError,EvidenceTransportUnavailable
from report_agent.evidence.clues import semantic_terms
from report_agent.evidence.index import EvidenceRecord, NormalizedEvidenceIndex
from report_agent.evidence.path_loop import investigate_paths, catalog_fingerprint
from report_agent.evidence.path_freeze import freeze_paths
from report_agent.evidence.sample_feedback import freeze_sample_receipts
from report_agent.evidence.schema_scope import TABLE_PREFIX, COLUMN_PREFIX, model_record_catalog
from report_agent.execution.shared_validation import validate_evidenced_read_only_sql,validated_supporting_refs


def _object(properties):
    return {'type':'object','properties':properties,'required':list(properties),'additionalProperties':False}
def _array(items,maximum,minimum=0):return {'type':'array','items':items,'minItems':minimum,'maxItems':maximum}
_TEXT={'type':'string'}
_ON=_object({'left_alias':{'type':'string','enum':['r','j1','j2','j3'],
                'description':'Use root alias r or an EARLIER join alias j1..j3; never a future/current join alias.'},
    'left_column':{'type':'string','description':'Exact unqualified physical column of the table bound to left_alias; no alias prefix.'},
    'right_column':{'type':'string','description':'Exact unqualified physical column of this join target table; no alias prefix.'},
    'comparison':{'type':'string','enum':['native','text_exact']}})
_PROPOSAL=_object({'path_id':_TEXT,'purpose':_TEXT,
    'joins':_array(_object({'table':{'type':'string','description':'Exact captured dbo.table; executor automatically assigns j1,j2,j3,j4 in list order.'},
                           'on':_array(_ON,4,1)}),4,1),
    'value_alias':{'type':'string','enum':['j1','j2','j3','j4'],
                   'description':'Exactly the terminal join alias jN, where N equals the number of joins.'},
    'value_column':{'type':'string','description':'Exact unqualified captured physical value column in the LAST join table.'},
    'target_key':{'type':'string','description':'Exact unqualified captured physical key column in the LAST join table.'}})
_SCOPE=_object({'root_table':{'type':'string','description':'Exact captured dbo.table. Its fixed compiler alias is r.'},
    'entity_keys':_array({'type':'string','description':'Exact unqualified captured physical identity column in root_table.'},4,1),
    'filters':_array(_object({'column':_TEXT,'op':{'type':'string','enum':['=','<=','>=']},
                              'value':{'type':['string','integer','number']}}),8)})
FEEDBACK_DECISION_SCHEMA=_object({'action':{'type':'string','enum':['revise','pending','finish']},
    'tables':_array(_TEXT,20),'scope':{'anyOf':[_SCOPE,{'type':'null'}]},'proposals':_array(_PROPOSAL,3),
    'samples':_array(_object({'table':_TEXT,'columns':_array(_TEXT,8)}),3),
    'pending':_array(_TEXT,30),'rationale':_TEXT})

FEEDBACK_INSTRUCTIONS='''Investigate a source-only U8-to-U9 evidence gap, never produce a reference answer.
Return one structured decision. Choose action revise only to change or measure evidence; otherwise pending/finish.
For revise, tables is the COMPLETE desired physical table list for this round, at most20, selected EXACTLY from
frozen_inventory. You may replace irrelevant tables; do not invent names or silently truncate a table's columns.
Only whole physical field lists captured by the executor are facts. Existing dictionary/name matches are clues,
not verified joins/status definitions. Proposals and scope are explicitly model hypotheses; choose known columns
only. Scope fixes a root identity and optional source-supported date/org/predicate cohort before measurement.
Unknown business meaning, relationships and status semantics belong in pending, never invented NULL/zero facts.
Path probes measure cardinality, key coverage and fanout; they cannot establish business equivalence or approval.
PATH PROTOCOL: the scope.root_table has root alias r. Join entries receive aliases j1,j2,j3,j4 automatically
in list order; never invent t0/t1 aliases or provide your own aliases. For join1, on.left_alias MUST be r;
for joinN it MUST be r or an EARLIER j alias. on.left_column and on.right_column are EXACT UNQUALIFIED
physical names in those respective captured tables, never alias.column strings. value_alias MUST be the
terminal alias jN (one join=>j1,two=>j2). value_column AND target_key MUST be exact unqualified physical
columns in the LAST join table, not the root or an earlier table. Every joins/on/entity_keys list is nonempty.
prior_investigation contains previous proposals/errors as UNMEASURED history, not facts or approval;
correct protocol errors using this exact grammar, never assume a previous proposal was measured.
runtime_observations contains only actually sealed executor observations whose complete physical dependencies
are visible now; these bounded samples/structural measurements still do not approve business meaning.
Use samples for up to3 catalogue-known table/column profiles (<=8columns and10rows each), not coverage proof.
If columns for a desired new table are unknown, request its catalogue capture now and leave proposals empty;
the next isolated generation will receive its complete fields. Preserve every substantive gap in pending.
Do not request credentials, files, arbitrary SQL, cross-database objects, evaluator data or unbounded tool access.'''


def _sha(value):
    return hashlib.sha256(json.dumps(json_safe(value),ensure_ascii=False,sort_keys=True,
                                    separators=(',',':'),allow_nan=False).encode()).hexdigest()
def _write(path,value):
    Path(path).write_text(json.dumps(json_safe(value),ensure_ascii=False,sort_keys=True,indent=2,
                                    allow_nan=False)+'\n',encoding='utf8')
def _quote(value):return '['+value.replace(']',']]')+']'
def _literal(value):
    if isinstance(value,str):return "N'"+value.replace("'","''")+"'"
    if type(value) is int:return str(value)
    if type(value) is float and math.isfinite(value):return repr(value)
    raise ValueError('Finite scalar probe parameter required')
def _bind(sql,parameters):
    parts=sql.split('%s')
    if len(parts)!=len(parameters)+1:raise ValueError('Path probe parameter count mismatch')
    return parts[0]+''.join(_literal(value)+part for value,part in zip(parameters,parts[1:]))
_SAFE_PREVIEW_CATEGORIES=frozenset({
    'response_protocol_error','upstream_unclassified','sql_permission_denied',
    'sql_unknown_column','sql_unknown_object','preview_column_limit',
    'license_restriction','transport_unavailable'})
_SAFE_TRANSPORT_CODES=frozenset({'client_timeout','transport_failure'})


def _unknown_preview_diagnostic():
    return {'category':'unknown','upstream_code':None,
        'scope':'Allowlisted reported preview protocol labels only; not independently verified root cause'}


def _diagnostic_label_hash(value):
    # Unknown labels are never emitted. Malformed Unicode has no safe UTF-8
    # fingerprint here and must not replace the original transport exception.
    if type(value) is not str or len(value)>4096:return None
    try:return hashlib.sha256(value.encode('utf8')).hexdigest()
    except UnicodeError:return None


def _safe_preview_diagnostic(error):
    """Persist closed plain protocol labels, never active getters or messages."""
    value=_unknown_preview_diagnostic()
    # Subclasses can override attribute access, equality, hashing or encoding.
    # Only these exact executor-owned error classes have the known plain field.
    if type(error) not in (PreviewExecutionError,EvidenceTransportUnavailable):return value
    source=getattr(error,'diagnostic',None)
    # Reject subclass getters AND active keys before any dictionary lookup.
    if type(source) is not dict or any(type(key) is not str for key in source):return value
    category=source.get('category');code=source.get('upstream_code')
    if type(category) is str and category in _SAFE_PREVIEW_CATEGORIES:value['category']=category
    else:
        fingerprint=_diagnostic_label_hash(category)
        if fingerprint is not None:value['category_sha256']=fingerprint
    if type(code) is str and code in _SAFE_TRANSPORT_CODES:
        value['upstream_code']=code
    elif type(code) is int and -9223372036854775808<=code<=9223372036854775807:
        value['upstream_code']=str(code)
    elif (type(code) is str and re.fullmatch(r'-?[0-9]{1,19}',code)
            and -9223372036854775808<=int(code)<=9223372036854775807):
        value['upstream_code']=code
    else:
        fingerprint=_diagnostic_label_hash(code)
        if fingerprint is not None:value['upstream_code_sha256']=fingerprint
    # No error string, server_message, args, rows, raw diagnostic object or
    # arbitrary object repr is copied, even when a category/code is unknown.
    return value


def _check_source(value):
    if isinstance(value,dict):
        for key,item in value.items():
            if str(key).casefold() in {'credentials_file','password','credentials','evaluator_job','reference_cpt',
                    'reference_results','candidate_results','api_key','access_token','refresh_token'}:
                raise ValueError('Source-only evidence feedback input required')
            _check_source(item)
    elif isinstance(value,(list,tuple)):
        for item in value:_check_source(item)


def _index(inventory,columns):
    """Physical schema version changes when the selected complete schema changes."""
    fingerprint=_sha([inventory,columns]);records=[];kinds={};ordinals={}
    for table in inventory:
        name=table['TABLE_SCHEMA']+'.'+table['TABLE_NAME'];ref=TABLE_PREFIX+name
        records.append(EvidenceRecord(ref,'u9',name,name,'',tuple(semantic_terms(name)),(),fingerprint))
        kinds[ref]='view' if table.get('TABLE_TYPE')=='VIEW' else 'table'
        for column in columns[name]:
            field=column['COLUMN_NAME'];cref=COLUMN_PREFIX+name+'.'+field
            records.append(EvidenceRecord(cref,'u9',field,field+' ('+column['DATA_TYPE']+')',ref,
                                          tuple(semantic_terms(field)),(ref,),fingerprint))
            ordinals[cref]=column['ORDINAL_POSITION']
    return NormalizedEvidenceIndex(1,tuple(records),{'u9':fingerprint},{'origin':'live-u9-catalog',
        'live_schema_hash':fingerprint,'object_types':kinds,'column_ordinals':ordinals})


@dataclass(frozen=True)
class FeedbackRevision:
    index:NormalizedEvidenceIndex
    changed:bool
    decision:dict
    pending:tuple
    usages:tuple
    receipts:tuple
    usage_complete:bool=True
    queries_attempted:int=0
    @property
    def total_tokens(self):return sum(getattr(item,'total_tokens',0) for item in self.usages)


class EvidenceFeedbackService:
    """One bounded revision per call; the caller owns the <=2 revision policy.

    `transport` is the existing executor-owned readonly object, never in a model
    payload. `inventory` is a frozen administrator-captured name list. A revision
    atomically adopts a complete selected schema, or returns the prior index.
    """
    def __init__(self,client,inventory,transport,directory,*,table_budget=20,max_schema_records=5000,
                 retrieval_budget=40,max_probes=3,max_samples=3):
        for key,value,cap in [('table_budget',table_budget,20),('max_schema_records',max_schema_records,5000),
            ('retrieval_budget',retrieval_budget,40),('max_probes',max_probes,3),('max_samples',max_samples,3)]:
            minimum=0 if key in {'max_probes','max_samples'} else 1
            if type(value) is not int or not minimum<=value<=cap:raise ValueError('Finite evidence feedback limit required: '+key)
        if not isinstance(inventory,list) or not inventory:raise ValueError('Frozen catalogue name inventory required')
        self.inventory={}
        for row in inventory:
            if not isinstance(row,dict):raise ValueError('Frozen catalogue names required')
            schema,name=row.get('TABLE_SCHEMA'),row.get('TABLE_NAME')
            if schema!='dbo' or not isinstance(name,str) or not name or len(name)>128:continue
            identity=schema+'.'+name
            if identity in self.inventory:raise ValueError('Duplicate frozen catalogue name')
            self.inventory[identity]={key:row[key] for key in ['TABLE_SCHEMA','TABLE_NAME','TABLE_TYPE'] if key in row}
        if not self.inventory:raise ValueError('Frozen dbo catalogue names required')
        self.client=client;self.transport=transport;self.directory=Path(directory)
        self.table_budget=table_budget;self.max_schema_records=max_schema_records;self.retrieval_budget=retrieval_budget
        self.max_probes=max_probes;self.max_samples=max_samples
        self.inventory_hash=_sha(list(self.inventory.values()))

    def revise(self,index,*,source,rejection,revision):
        if type(revision) is not int or not 1<=revision<=2:raise ValueError('Evidence revision must be1..2')
        _check_source(source);_check_source(rejection)
        directory=self.directory/('revision-'+str(revision));directory.mkdir(parents=True,exist_ok=False)
        index.save(directory/'initial-index.json');_write(directory/'source.json',source);_write(directory/'rejection.json',rejection)
        _write(directory/'query-attempts.json',[])
        # Reuse only a complete, bounded family at the model boundary. An initial
        # report index may contain other datasets' families; those are not sent.
        records=[r for r in index.records if r.ref_id.startswith(TABLE_PREFIX)]
        hinted=set(source.get('active_schema_refs',()))
        owners=[r.ref_id for r in records if not hinted or r.ref_id in hinted]
        owners=owners[:self.table_budget]
        refs=[r.ref_id for r in index.records if r.ref_id in owners or r.parent_ref in owners]
        if len(refs)>self.max_schema_records:raise ValueError('Complete initial feedback schema exceeds record budget')
        catalog=model_record_catalog(index,refs) if refs else {}
        payload={'source':deepcopy(source),'rejection':deepcopy(rejection),'revision':revision,
            'input_index_hash':index.index_hash,'frozen_inventory':list(self.inventory),
            'inventory_sha256':self.inventory_hash,'schema_records':list(catalog.values()),
            'limits':{'tables':self.table_budget,'schema_records':self.max_schema_records,
                      'retrieval':self.retrieval_budget,'path_probes':self.max_probes,'samples':self.max_samples},
            'scope_policy':'model-proposed source population hypothesis; measured structure only, no business approval',
            'runtime_observations':self._visible_observations(index,refs),
            'prior_investigation':self._prior_investigation(index,source,revision)}
        # Apply the same lossless complete-table model presentation as generation,
        # then bound the ACTUAL model prompt. Never truncate physical columns.
        from report_agent.agents.base import DeterministicHardFailure
        try:prompt=CodexExecClient._build_prompt(FEEDBACK_INSTRUCTIONS,json_safe(payload))
        except DeterministicHardFailure as error:
            raise ValueError('Feedback input byte/character budget exceeded') from error
        if len(prompt)>1048576 or len(prompt.encode())>1048576:raise ValueError('Feedback input byte/character budget exceeded')
        _write(directory/'request.json',payload)
        current=index;decision={};pending=[];usages=[];receipts=[];usage_complete=False;reply_received=False
        try:
            reply=self.client.invoke('evidence_feedback',FEEDBACK_INSTRUCTIONS,payload,FEEDBACK_DECISION_SCHEMA)
            reply_received=True
            if reply.usage is not None:usages.append(reply.usage)
            usage_complete=reply.usage is not None and getattr(reply,'usage_complete',True) is True
            decision=deepcopy(reply.data);_write(directory/'decision.json',decision)
            self._validate_decision(decision)
            pending.extend(decision['pending'])
            if decision['action']=='revise':
                current=self._capture(decision['tables'],directory,receipts)
                # Schema recapture may produce a new version. Old samples are
                # retained in initial-index.json, never relabeled to a new hash.
                if current.source_hashes==index.source_hashes and current.records==index.records:
                    current=index
                current=self._samples(current,decision['samples'],directory,receipts)
                current=self._paths(current,decision,directory,receipts)
                investigation_file=directory/'path-investigation.json'
                if investigation_file.exists():
                    investigation=json.loads(investigation_file.read_text(encoding='utf8'))
                    for attempt in investigation['attempts']:
                        measured=attempt.get('result',{}).get('classification',{}).get('status','')
                        if attempt.get('status')=='failed' or measured and not measured.startswith('usable'):
                            pending.append({'kind':'unproved_path_hypothesis','owner':'framework_manager',
                                'requires_company_answer':False,'status':attempt.get('status'),
                                'error_type':attempt.get('error_type'),'classification':measured or None,
                                'scope':'Rejected or inconclusive measurement; no business relation is approved'})
            elif decision['proposals'] or decision['samples'] or decision['tables'] or decision['scope'] is not None:
                raise ValueError('Non-revision action cannot request execution')
        except Exception as error:
            failure_usages=tuple(getattr(error,'usages',()))
            if not failure_usages and getattr(error,'usage',None) is not None:failure_usages=(error.usage,)
            if not reply_received:usages.extend(failure_usages)
            else:usages.extend(u for u in failure_usages if all(u is not prior for prior in usages))
            if not reply_received:
                usage_complete=bool(failure_usages) and getattr(error,'usage_complete',True) is True
            elif getattr(error,'usage_complete',True) is False:
                usage_complete=False
            pending.append({'kind':'evidence_feedback_unavailable','owner':'framework_manager',
                'requires_company_answer':False,'error_type':type(error).__name__,
                'scope':'No failed hypothesis is a measured fact; prior evidence retained'})
            _write(directory/'failure.json',{'error_type':type(error).__name__,
                'rejected_artifact':decision,'exception_artifact':getattr(error,'artifact',None)})
            current=index
        query_attempts=json.loads((directory/'query-attempts.json').read_text(encoding='utf8'))
        result=FeedbackRevision(current,current.index_hash!=index.index_hash,decision,tuple(pending),tuple(usages),tuple(receipts),usage_complete,len(query_attempts))
        current.save(directory/'followup-index.json');_write(directory/'pending.json',pending)
        _write(directory/'receipts.json',receipts)
        artifact_hashes={name:hashlib.sha256((directory/name).read_bytes()).hexdigest()
            for name in ['source.json','decision.json','pending.json','followup-index.json','path-investigation.json','path-pending-guide.json']
            if (directory/name).is_file()}
        _write(directory/'result.json',{'revision':revision,'changed':result.changed,'input_index_hash':index.index_hash,
            'output_index_hash':current.index_hash,'source_sha256':_sha(source),'inventory_sha256':self.inventory_hash,
            'decision_sha256':_sha(decision),'receipt_sha256':_sha(receipts),'pending':pending,
            'total_tokens':result.total_tokens,'usages':usages,'usage_complete':result.usage_complete,
            'queries_attempted':result.queries_attempted,'artifact_sha256':artifact_hashes,'business_approved':False,
            'failed_measurements_relabelled_as_success':False})
        return result

    def _visible_observations(self,index,refs):
        bundle=index.config.get('runtime_observations')
        if not bundle:return None
        if (not isinstance(bundle,dict) or bundle.get('source_catalog_hash')!=index.source_hashes.get('u9')
                or bundle.get('source_bundle_hash')!=_sha({k:v for k,v in bundle.items() if k!='source_bundle_hash'})):
            raise ValueError('Actual sealed observation packet is required')
        valid=validated_supporting_refs(bundle,set(refs))
        observations=[deepcopy(item) for item in bundle.get('observations',()) if item.get('observation_id') in valid]
        projected={'version':bundle['version'],'source_catalog_hash':bundle['source_catalog_hash'],
            'observations':observations,'projection':{'policy':'captured-physical-dependency-subset',
                'original_source_bundle_hash':bundle['source_bundle_hash'],'original_packet_sha256':_sha(bundle),
                'omitted_observation_count':len(bundle.get('observations',()))-len(observations),
                'new_measurement_performed':False,'business_approved':False}}
        projected['source_bundle_hash']=_sha(projected)
        if validated_supporting_refs(projected,set(refs))!=valid:
            raise ValueError('Visible sealed observations failed dependency closure')
        return projected

    def _prior_investigation(self,index,source,revision):
        unavailable={'available':False,'evidence_status':'unmeasured_prior_hypotheses_and_attempt_history',
            'business_approved':False,'may_authorize_physical_identifiers':False}
        if revision==1:return {**unavailable,'reason':'first_revision_has_no_prior_history'}
        previous=self.directory/('revision-'+str(revision-1))
        if not previous.exists():return {**unavailable,'reason':'previous_revision_unavailable'}
        if previous.is_symlink():raise ValueError('Regular prior revision directory required')
        values={};hashes={}
        for name in ['result.json','source.json','followup-index.json','decision.json','pending.json',
                     'path-investigation.json','path-pending-guide.json']:
            path=previous/name
            if not path.exists():continue
            if path.is_symlink() or not path.is_file() or path.stat().st_size>64*1024*1024:
                raise ValueError('Bounded regular prior revision file required')
            raw=path.read_bytes();hashes[name]=hashlib.sha256(raw).hexdigest();values[name]=json.loads(raw.decode('utf8'))
        if not {'result.json','source.json','followup-index.json','pending.json'}<=set(values):
            return {**unavailable,'reason':'prior_revision_files_incomplete','file_sha256':hashes}
        result=values['result.json'];old_source=values['source.json']
        prior_index=NormalizedEvidenceIndex.from_dict(values['followup-index.json'])
        if result.get('output_index_hash')!=index.index_hash or prior_index.index_hash!=index.index_hash:
            raise ValueError('History previous output index differs from current index')
        if result.get('source_sha256')!=_sha(old_source):raise ValueError('Prior source context hash mismatch')
        for key in ['source_sql','source_sql_sha256','dataset_id','source_cpt_sha256','source_effective_parameters']:
            if key in old_source or key in source:
                if old_source.get(key)!=source.get(key):raise ValueError('Prior history source identity differs')
        decision=values.get('decision.json',{})
        if result.get('decision_sha256')!=_sha(decision) or result.get('pending')!=values['pending.json']:
            raise ValueError('Prior decision or pending hash binding mismatch')
        for name,digest in result.get('artifact_sha256',{}).items():
            if name in hashes and hashes[name]!=digest:raise ValueError('Prior revision artifact hash mismatch')
        attempts=[];investigation=values.get('path-investigation.json',{})
        for attempt in investigation.get('attempts',())[:self.max_probes]:
            item={key:deepcopy(attempt[key]) for key in ['action','status','error_type','error_code'] if key in attempt}
            if attempt.get('result',{}).get('classification'):
                item['prior_classification']=deepcopy(attempt['result']['classification'])
            item['is_new_fact']=False;attempts.append(item)
        history={'available':True,'revision':revision-1,'previous_output_index_hash':index.index_hash,
            'evidence_status':'unmeasured_prior_hypotheses_and_attempt_history','business_approved':False,
            'may_authorize_physical_identifiers':False,'file_sha256':hashes,
            'decision':{key:deepcopy(decision[key]) for key in ['action','tables','scope','proposals','samples','pending','rationale'] if key in decision},
            'path_attempts':attempts,'pending':deepcopy(values['pending.json'])}
        if len(json.dumps(json_safe(history),ensure_ascii=False).encode())>65536:
            return {**unavailable,'reason':'prior_history_exceeds_65536_byte_budget',
                'previous_output_index_hash':index.index_hash,'file_sha256':hashes}
        _check_source(history)
        return history

    def _validate_decision(self,value):
        if not isinstance(value,dict) or set(value)!=set(FEEDBACK_DECISION_SCHEMA['properties']):raise ValueError('Structured feedback decision required')
        if value['action'] not in {'revise','pending','finish'}:raise ValueError('Unknown feedback action')
        for key,cap in [('tables',self.table_budget),('proposals',self.max_probes),('samples',self.max_samples),('pending',30)]:
            if not isinstance(value[key],list) or len(value[key])>cap:raise ValueError('Feedback decision budget exceeded')
        if not isinstance(value['rationale'],str) or any(not isinstance(v,str) for v in value['pending']):raise ValueError('Structured feedback rationale required')
        names=value['tables']
        if any(not isinstance(name,str) or name not in self.inventory for name in names) or len(set(names))!=len(names):raise ValueError('Requested table outside frozen inventory')
        if value['action']=='revise' and not names:raise ValueError('Complete nonempty table selection required')
        if value['proposals'] and not isinstance(value['scope'],dict):raise ValueError('Fixed proposed path scope required')
        if isinstance(value['scope'],dict) and set(value['scope'])!={'root_table','entity_keys','filters'}:raise ValueError('Explicit source scope fields required')
        if isinstance(value['scope'],dict):
            scope=value['scope']
            if scope['root_table'] not in names or not isinstance(scope['entity_keys'],list) or not 1<=len(scope['entity_keys'])<=4:
                raise ValueError('Captured fixed root and one to four identity keys required')
            if not isinstance(scope['filters'],list) or len(scope['filters'])>8:raise ValueError('Fixed predicate budget exceeded')

    def _fetch(self,sql,limit,directory,*,kind):
        # Persist the attempt BEFORE transport invocation, including when the
        # transport fails before returning any independently usable evidence.
        path=directory/'query-attempts.json'
        attempts=json.loads(path.read_text(encoding='utf8'))
        event={'sql':sql,'query_sha256':hashlib.sha256(sql.encode()).hexdigest(),
            'max_rows':limit,'probe_kind':kind,'started_at':datetime.now(timezone.utc).isoformat(),
            'status':'in_flight','response_is_validated_evidence':False}
        attempts.append(event);_write(path,attempts)
        try:
            rows=self.transport.fetch(sql,limit)
            event['status']='response_received'
            if isinstance(rows,list):event['row_count']=len(rows)
            return rows
        except Exception as error:
            event.update(status='execution_failed',error_type=type(error).__name__)
            try:event['diagnostic']=_safe_preview_diagnostic(error)
            except Exception:event['diagnostic']=_unknown_preview_diagnostic()
            # Optional diagnostic enrichment must never replace the actual
            # exception or leave a finished query attempt marked in flight.
            raise
        finally:
            event['finished_at']=datetime.now(timezone.utc).isoformat()
            _write(path,attempts)

    def _capture(self,names,directory,receipts):
        tables=[];columns={};count=0
        for name in names:
            row=self.inventory[name];schema,table=row['TABLE_SCHEMA'],row['TABLE_NAME']
            sql=('SELECT TOP ('+str(self.max_schema_records+1)+') TABLE_SCHEMA,TABLE_NAME,COLUMN_NAME,DATA_TYPE,ORDINAL_POSITION '
                +'FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA='+_literal(schema)+' AND TABLE_NAME='+_literal(table)+' ORDER BY ORDINAL_POSITION')
            # Fixed INFORMATION_SCHEMA metadata template; transport performs its
            # normal immutable readonly AST/namespace gate before any execution.
            rows=self._fetch(sql,self.max_schema_records+1,directory,kind='complete_catalogue_capture')
            if not isinstance(rows,list) or not rows or len(rows)>self.max_schema_records:raise ValueError('Complete metadata sentinel reached')
            normalized=[]
            for value in rows:
                if (not isinstance(value,dict) or value.get('TABLE_SCHEMA')!=schema or value.get('TABLE_NAME')!=table
                    or not isinstance(value.get('COLUMN_NAME'),str) or not value['COLUMN_NAME']
                    or not isinstance(value.get('DATA_TYPE'),str) or not value['DATA_TYPE']):raise ValueError('Metadata identity changed')
                ordinal=_metadata_integer(value['ORDINAL_POSITION'],minimum=1,maximum=2147483647)
                normalized.append({**value,'ORDINAL_POSITION':ordinal})
            normalized.sort(key=lambda value:value['ORDINAL_POSITION'])
            if len({v['COLUMN_NAME'].casefold() for v in normalized})!=len(normalized) or len({v['ORDINAL_POSITION'] for v in normalized})!=len(normalized):
                raise ValueError('Complete unique physical schema required')
            count+=len(normalized)+1
            if count>self.max_schema_records:raise ValueError('Complete selected schema exceeds record budget')
            receipt={'status':'ok','probe_kind':'complete_catalogue_capture','sql':sql,'query_sha256':hashlib.sha256(sql.encode()).hexdigest(),
                'collected_at':datetime.now(timezone.utc).isoformat(),'rows':normalized,'table':name,'limit':self.max_schema_records+1}
            receipts.append(receipt);_write(directory/('catalog-'+_sha(name)[:12]+'.json'),receipt)
            tables.append(row);columns[name]=normalized
        index=_index(tables,columns)
        if hasattr(self.transport,'export_namespace_bindings'):
            index=self.transport.export_namespace_bindings(index)
        return index

    def _samples(self,index,samples,directory,receipts):
        available={r.ref_id for r in index.records};plans=[];actual=[]
        for sample in samples:
            if not isinstance(sample,dict) or set(sample)!={'table','columns'}:raise ValueError('Structured sample required')
            name=sample['table'];columns=sample['columns']
            if (not isinstance(name,str) or TABLE_PREFIX+name not in available or not isinstance(columns,list)
                or not 1<=len(columns)<=8 or len(set(columns))!=len(columns)
                or any(not isinstance(c,str) or COLUMN_PREFIX+name+'.'+c not in available for c in columns)):
                raise ValueError('Sample exceeds captured physical schema')
            sql='SELECT TOP (10) '+','.join(_quote(c) for c in columns)+' FROM '+'.'.join(_quote(p) for p in name.split('.'))
            refs=[TABLE_PREFIX+name]+[COLUMN_PREFIX+name+'.'+c for c in columns]
            validate_evidenced_read_only_sql(sql,10,'tsql',refs)
            rows=self._fetch(sql,10,directory,kind='bounded_sample')
            if not isinstance(rows,list) or len(rows)>10:raise ValueError('Sample row budget exceeded')
            receipt={'status':'ok','sql':sql,'query_sha256':hashlib.sha256(sql.encode()).hexdigest(),
                'collected_at':datetime.now(timezone.utc).isoformat(),'rows':rows}
            plan={'sql':sql,'schema_refs':refs,'max_rows':10,'scope':'Model-proposed catalogue-known bounded sample; no population coverage, status definition or business approval'}
            plans.append(plan);actual.append(receipt);receipts.append(receipt)
        return freeze_sample_receipts(index,plans,actual) if plans else index

    def _paths(self,index,decision,directory,receipts):
        proposals=decision['proposals']
        if not proposals:return index
        catalog={}
        for record in index.records:
            if record.ref_id.startswith(COLUMN_PREFIX):catalog.setdefault(record.parent_ref.removeprefix(TABLE_PREFIX),[]).append(record.name)
        scope=deepcopy(decision['scope'])
        if scope['root_table'] not in catalog:raise ValueError('Proposed root outside captured schema')
        def execute(compiled):
            sql=_bind(compiled['probe_sql'],compiled['parameters'])
            validate_evidenced_read_only_sql(sql,1,'tsql',compiled['schema_refs'])
            raw_rows=self._fetch(sql,1,directory,kind='structural_path')
            names={'entity_count','matched_entities','covered_entities','fanout_entities','ambiguous_entities',
                   'key_missing_entities','no_target_entities','blank_target_entities'}
            if not isinstance(raw_rows,list) or len(raw_rows)!=1 or not isinstance(raw_rows[0],dict) or set(raw_rows[0])!=names:
                raise ValueError('One actual complete path aggregate required')
            row={}
            for key,value in raw_rows[0].items():
                if isinstance(value,str):
                    if not re.fullmatch(r'(?:0|[1-9][0-9]{0,18})',value):raise ValueError('Canonical integer metric required')
                    value=int(value)
                if value is not None and (type(value) is not int or not 0<=value<=9223372036854775807):
                    raise ValueError('Nonnegative exact int64 metric required')
                row[key]=value
            if row['entity_count'] is None:raise ValueError('Actual entity count required')
            if row['entity_count']==0:row={key:0 if value is None else value for key,value in row.items()}
            rows=[row]
            receipt={'status':'ok','sql':compiled['probe_sql'],'query_sha256':compiled['query_sha256'],
                'parameters':compiled['parameters'],'executed_sql_sha256':hashlib.sha256(sql.encode()).hexdigest(),
                'collected_at':datetime.now(timezone.utc).isoformat(),'rows':rows,'raw_rows':raw_rows,
                'metric_normalization':'canonical nonnegative int64 text; empty-population SUM NULL becomes count0'}
            receipts.append(receipt);return rows[0]
        choices=iter([{'action':'probe','proposal':proposal} for proposal in proposals]+[{'action':'finish','conclusion':'Only actual structural measurements may be reused; business meaning remains pending'}])
        investigation=investigate_paths(lambda _:next(choices),{'execute':execute},
            {'catalog':catalog,'catalog_hash':index.source_hashes['u9'],'catalog_manifest':{n:catalog_fingerprint(c) for n,c in catalog.items()},
             'scope':scope},max_steps=len(proposals)+1,checkpoint=lambda value:_write(directory/'path-investigation.json',value))
        frozen,guide=freeze_paths(index,investigation,receipts,scope)
        guide['proposed_scope_is_business_approved']=False;_write(directory/'path-pending-guide.json',guide)
        # Public sample freezer also seals and validates the complete accumulated
        # observation packet. No path metrics or classifications are invented.
        # freeze_paths creates an observation container even for zero promoted
        # paths. Keep the already-valid catalogue/sample index in that case; an
        # unsealed empty container must not block the next generation attempt.
        return freeze_sample_receipts(frozen,[],[]) if investigation['paths'] else index
