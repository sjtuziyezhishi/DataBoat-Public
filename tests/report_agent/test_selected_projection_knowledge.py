"""Pure synthetic shared bindings: no SQLite, model, transport or business rows."""
from copy import deepcopy
import json

import pytest

from report_agent.knowledge.integration import attach_confirmed_knowledge
from report_agent.portal.resolution import POLICY, resolve_saved_selection
from report_agent.requirements.contracts import artifact_hash
from report_agent.requirements.generation import _candidate_view, compile_query_contract
from report_agent.requirements.selected_projection import projection_guidance_context, resolve_projection, direct_lineage
from tests.report_agent.test_selected_projection import inputs
from tests.report_agent.test_selected_projection_guidance import resolution_inputs, persisted_resolution


class MemoryKnowledgeStore:
    """Deterministic retrieval seam; it never opens or modifies a database."""
    def __init__(self, entries):
        self.entries = entries

    def retrieve(self, term, **context):
        return [deepcopy(entry) for entry in self.entries
            if entry['term']==term and entry['status']=='approved'
            and all(entry[key]==context[key] for key in ('source_id','organization','schema_sha256'))]

    def record_use(self, entries, used_at, scope, input_sha256):
        return {'entries':[{'entry_id':e['entry_id'],'version':e['version'],'sha256':e['sha256']} for e in entries],
            'used_at':used_at,'scope':scope,'input_sha256':input_sha256,'synthetic':True}


@pytest.fixture
def knowledge_inputs(resolution_inputs):
    requirement, candidate, job, root, calls = resolution_inputs
    runtime = json.loads((root/'runtime.json').read_text(encoding='utf8'))
    runtime['schema_sha256'] = 'a'*64
    (root/'runtime.json').write_text(json.dumps(runtime),encoding='utf8')
    entry = {'entry_id':'synthetic-date-rule','version':1,'term':'f2','kind':'term','role':'it',
        'reviewer':'SYNTHETIC curator','status':'approved','source_id':runtime['source_id'],
        'organization':'DEMO02','schema_sha256':'a'*64,'valid_from':'2026-01-01',
        'raw_feedback_refs':['synthetic:feedback:1'],'scope':['field:f2'],
        'content':{'rule':'Only orders dated on or after 2026-01-01'}}
    entry['sha256'] = artifact_hash(entry)
    store = MemoryKnowledgeStore([entry])
    return resolution_inputs, runtime, store, entry


def bind(values, candidate=None):
    original, runtime, store, entry = values
    requirement, plain, job, root, calls = original
    return attach_confirmed_knowledge(candidate or plain,requirement,runtime,store,'2026-11-25')


def cached_with_knowledge(values):
    original, runtime, store, entry = values
    requirement, candidate, job, root, calls = original
    saved = bind(values,persisted_resolution(original))
    # Reproduce a frozen deterministic artifact from before this repair. Its
    # technical plan is valid; the missing semantic dependency is the bug.
    saved['execution_resolution']['policy'] = POLICY
    saved['execution_resolution']['guidance_sha256'] = artifact_hash(projection_guidance_context(requirement,saved))
    saved['sha256'] = artifact_hash(saved)
    (root/'candidate.json').write_text(json.dumps(saved),encoding='utf8')
    return saved


def test_fresh_approved_binding_cannot_be_silently_ignored_by_plain_projection(knowledge_inputs):
    original, runtime, store, entry = knowledge_inputs
    requirement, candidate, job, root, calls = original
    bound = bind(knowledge_inputs)
    before = deepcopy(bound)
    assert len(bound['knowledge_entries'])==1
    assert resolve_projection(requirement,bound,runtime,inputs()[3]) is None
    assert bound == before
    visible = _candidate_view(bound)['knowledge_entries'][0]
    assert visible['content']['rule']==entry['content']['rule']
    assert visible['sha256']==entry['sha256']


def test_scoped_retrieval_excludes_unrelated_or_proposed_entries_without_disabling_plain_projection(knowledge_inputs):
    original, runtime, store, entry = knowledge_inputs
    requirement, candidate, job, root, calls = original
    for changes in [{'scope':['field:unrelated']},{'status':'proposed'},{'status':'revoked'}]:
        changed={**entry,**changes};changed['sha256']=artifact_hash(changed);store.entries=[changed]
        bound=bind(knowledge_inputs)
        assert bound['knowledge_entries']==[]
        assert resolve_projection(requirement,bound,runtime,inputs()[3])


@pytest.mark.parametrize('change',['version','content','withdrawal','context','retrieval_context','scope_bindings'])
def test_semantic_binding_changes_affect_deterministic_cache_fingerprint(knowledge_inputs,change):
    original, runtime, store, entry = knowledge_inputs
    requirement, candidate, job, root, calls = original
    first=bind(knowledge_inputs);second=deepcopy(first)
    if change=='version': second['knowledge_entries'][0]['version']=2
    elif change=='content': second['knowledge_entries'][0]['content']['rule']='A different date rule'
    elif change=='withdrawal': second['knowledge_entries']=[]
    elif change=='context': second['knowledge_context']['on_date']='2026-11-26'
    elif change=='retrieval_context': second['knowledge_retrieval_context']={'terms':['f2']}
    else: second['knowledge_scope_bindings']={'legacy:day':['field:f2']}
    assert artifact_hash(projection_guidance_context(requirement,first)) != artifact_hash(projection_guidance_context(requirement,second))


def test_even_matching_old_cache_with_approved_rules_defers_and_archives_instead_of_inventing_predicates(knowledge_inputs):
    original, runtime, store, entry = knowledge_inputs
    requirement, candidate, job, root, calls = original
    saved=cached_with_knowledge(knowledge_inputs);before=deepcopy(saved)
    assert resolve_saved_selection(job,requirement,saved,root,root) is False
    current=json.loads((root/'candidate.json').read_text(encoding='utf8'))
    assert 'query_contract' not in current and 'execution_resolution' not in current
    assert current['knowledge_entries']==before['knowledge_entries']
    assert current['selected_fields']==before['selected_fields']
    assert (root/'candidate-history'/(before['sha256']+'.json')).exists()
    assert saved==before


@pytest.mark.parametrize('change',['version','content'])
def test_fresh_updated_binding_invalidates_and_archives_old_deterministic_contract(knowledge_inputs,change):
    original, runtime, store, entry = knowledge_inputs
    requirement, candidate, job, root, calls = original
    saved=cached_with_knowledge(knowledge_inputs)
    changed=deepcopy(entry)
    if change=='version': changed['version']=2
    else: changed['content']['rule']='Only orders dated on or after 2026-02-01'
    changed['sha256']=artifact_hash(changed);store.entries=[changed]
    refreshed=bind(knowledge_inputs,saved);before=deepcopy(refreshed)
    assert resolve_saved_selection(job,requirement,refreshed,root,root) is False
    current=json.loads((root/'candidate.json').read_text(encoding='utf8'))
    assert current['knowledge_entries']==before['knowledge_entries']
    assert 'query_contract' not in current and 'execution_resolution' not in current
    assert current['selected_fields']==saved['selected_fields']
    assert (root/'candidate-history'/(before['sha256']+'.json')).exists()


def test_fresh_withdrawal_binding_gets_a_new_proof_without_rewriting_historical_candidate(knowledge_inputs):
    original, runtime, store, entry = knowledge_inputs
    requirement, candidate, job, root, calls = original
    saved=cached_with_knowledge(knowledge_inputs);historical=deepcopy(saved)
    store.entries=[]
    refreshed=bind(knowledge_inputs,saved)
    assert refreshed['knowledge_entries']==[]
    assert resolve_saved_selection(job,requirement,refreshed,root,root)
    assert len(calls)==2
    current=json.loads((root/'candidate.json').read_text(encoding='utf8'))
    proposal=json.loads((root/('planning-'+current['sha256']+'.json')).read_text(encoding='utf8'))
    assert proposal['execution_resolution']['guidance_sha256'] != saved['execution_resolution']['guidance_sha256']
    assert current['selected_fields']==saved['selected_fields']
    assert (root/'candidate-history'/(refreshed['sha256']+'.json')).exists()
    assert saved==historical and saved['knowledge_entries']==[entry]


def test_conflicting_fresh_binding_cannot_leave_an_old_deterministic_contract_active(knowledge_inputs):
    original, runtime, store, entry = knowledge_inputs
    requirement, candidate, job, root, calls = original
    saved=cached_with_knowledge(knowledge_inputs)
    second={**entry,'entry_id':'synthetic-conflict','content':{'rule':'Contradictory date rule'}}
    second['sha256']=artifact_hash(second);store.entries=[entry,second]
    refreshed=bind(knowledge_inputs,saved)
    assert refreshed['knowledge_conflicts'] and not refreshed['knowledge_entries']
    assert resolve_saved_selection(job,requirement,refreshed,root,root) is False
    current=json.loads((root/'candidate.json').read_text(encoding='utf8'))
    assert 'query_contract' not in current and 'execution_resolution' not in current
    assert current['knowledge_conflicts']==refreshed['knowledge_conflicts']


def planner_contract(values, *, fingerprinted=False):
    """Compile a synthetic planner-shaped contract; no model is called."""
    from report_agent.portal.relations import extract_relations
    original,runtime,store,entry=values
    requirement,candidate,job,root,calls=original
    bound=bind(values)
    definitions=inputs()[3]
    facts=extract_relations(definitions)
    allowed={('dbo.'+resource['table']).casefold() for resource in runtime['resources']}
    facts['edges']=[edge for edge in facts['edges'] if edge['left_table'].casefold() in allowed and edge['right_table'].casefold() in allowed]
    facts['scope_roles']=[role for role in facts['scope_roles'] if role['table'].casefold() in allowed]
    bound['technical_relationship_evidence']={'policy':POLICY,'relations':facts,'direct_view_lineage':direct_lineage(definitions)}
    if fingerprinted:
        bound['technical_relationship_evidence']['guidance_sha256']=artifact_hash(projection_guidance_context(requirement,bound))
    plain=resolve_projection(requirement,candidate,runtime,definitions)
    plan=deepcopy(plain['plan'])
    plan['predicates'].append("s.[Day] >= CAST('2026-01-01' AS date)")
    bound['sha256']=artifact_hash(bound)
    proposal=compile_query_contract(requirement,bound,runtime,plan,resolved_columns=plain['resolved_fields'])
    bound.update(query_contract=proposal['query_contract'],planning_pending=[])
    bound['sha256']=artifact_hash(bound)
    (root/'candidate.json').write_text(json.dumps(bound),encoding='utf8')
    return bound


@pytest.mark.parametrize('change',['version','content','legacy_binding'])
def test_fresh_binding_cannot_reuse_a_legacy_planner_contract_via_equal_technical_facts(knowledge_inputs,change):
    original,runtime,store,entry=knowledge_inputs
    requirement,candidate,job,root,calls=original
    saved=planner_contract(knowledge_inputs)
    changed=deepcopy(entry)
    if change=='version': changed['version']=2
    elif change=='content': changed['content']['rule']='Only orders dated on or after 2026-02-01'
    changed['sha256']=artifact_hash(changed);store.entries=[changed]
    refreshed=bind(knowledge_inputs,saved);before=deepcopy(refreshed)
    assert resolve_saved_selection(job,requirement,refreshed,root,root) is False
    current=json.loads((root/'candidate.json').read_text(encoding='utf8'))
    assert 'query_contract' not in current
    assert current['knowledge_entries']==refreshed['knowledge_entries']
    assert current['selected_fields']==saved['selected_fields']
    assert (root/'candidate-history'/(before['sha256']+'.json')).exists()


def test_conflicting_fresh_binding_invalidates_legacy_planner_contract_before_returning(knowledge_inputs):
    original,runtime,store,entry=knowledge_inputs
    requirement,candidate,job,root,calls=original
    saved=planner_contract(knowledge_inputs)
    second={**entry,'entry_id':'synthetic-conflict','content':{'rule':'Contradictory date rule'}}
    second['sha256']=artifact_hash(second);store.entries=[entry,second]
    refreshed=bind(knowledge_inputs,saved)
    assert resolve_saved_selection(job,requirement,refreshed,root,root) is False
    assert 'query_contract' not in json.loads((root/'candidate.json').read_text(encoding='utf8'))


def test_same_fingerprinted_planner_binding_keeps_contract_and_candidate_bytes(knowledge_inputs):
    original,runtime,store,entry=knowledge_inputs
    requirement,candidate,job,root,calls=original
    saved=planner_contract(knowledge_inputs,fingerprinted=True)
    before=(root/'candidate.json').read_bytes()
    assert resolve_saved_selection(job,requirement,saved,root,root) is False
    assert (root/'candidate.json').read_bytes()==before
    assert saved['query_contract']==json.loads(before)['query_contract']
