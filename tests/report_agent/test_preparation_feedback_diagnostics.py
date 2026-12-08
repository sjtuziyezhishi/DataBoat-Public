"""Safe future probe diagnostics retain protocol labels without leaking payloads."""
import json,hashlib
from types import SimpleNamespace as N
import pytest

from report_agent.connectors.preview_protocol import PreviewExecutionError,EvidenceTransportUnavailable,parse_preview_packet
from report_agent.evidence.preparation_feedback import EvidenceFeedbackService


def attempt(tmp_path,error,kind='bounded_sample'):
    def fetch(sql,limit):raise error
    service=EvidenceFeedbackService(N(),[{'TABLE_SCHEMA':'dbo','TABLE_NAME':'items','TABLE_TYPE':'BASE TABLE'}],N(fetch=fetch),tmp_path)
    directory=tmp_path/'revision-1';directory.mkdir();(directory/'query-attempts.json').write_text('[]')
    with pytest.raises(type(error)) as caught:
        service._fetch('SELECT TOP (1) id FROM dbo.items',1,directory,kind=kind)
    assert caught.value is error
    path=directory/'query-attempts.json';return json.loads(path.read_text())[0],path.read_text()

@pytest.mark.parametrize('category',['response_protocol_error','upstream_unclassified','sql_permission_denied',
    'sql_unknown_column','sql_unknown_object','preview_column_limit','license_restriction'])
def test_known_preview_protocol_labels_and_numeric_codes_are_retained(tmp_path,category):
    record,raw=attempt(tmp_path,PreviewExecutionError(category,code='11300000',message='SENSITIVE_SERVER_SENTINEL'))
    assert record['status']=='execution_failed' and record['error_type']=='PreviewExecutionError'
    assert record['diagnostic']['category']==category and record['diagnostic']['upstream_code']=='11300000'
    assert 'SENSITIVE_SERVER_SENTINEL' not in raw and 'server_message' not in raw

@pytest.mark.parametrize('code',['client_timeout','transport_failure'])
def test_known_transport_codes_are_retained_without_message_or_guess(tmp_path,code):
    record,raw=attempt(tmp_path,EvidenceTransportUnavailable('SENSITIVE_TRANSPORT_SENTINEL',code=code))
    assert record['diagnostic']['category']=='transport_unavailable'
    assert record['diagnostic']['upstream_code']==code
    assert 'SENSITIVE_TRANSPORT_SENTINEL' not in raw


def test_raw_message_or_permission_number_never_reclassifies_unknown_failure(tmp_path):
    record,raw=attempt(tmp_path,PreviewExecutionError('upstream_unclassified',code=229,
        message='permission denied for SENSITIVE_TABLE_SENTINEL, password=SENSITIVE_PASSWORD_SENTINEL'))
    assert record['diagnostic']['category']=='upstream_unclassified'
    assert record['diagnostic']['upstream_code']=='229'
    assert 'SENSITIVE_' not in raw


def test_unknown_category_and_code_are_hash_only_not_model_visible_text(tmp_path):
    category='SENSITIVE_CATEGORY_SENTINEL';code='SENSITIVE_CODE_SENTINEL'
    record,raw=attempt(tmp_path,PreviewExecutionError(category,code=code,message='SENSITIVE_SERVER_SENTINEL'))
    diagnostic=record['diagnostic']
    assert diagnostic['category']=='unknown' and diagnostic['upstream_code'] is None
    assert diagnostic['category_sha256']==hashlib.sha256(category.encode()).hexdigest()
    assert diagnostic['upstream_code_sha256']==hashlib.sha256(code.encode()).hexdigest()
    assert 'SENSITIVE_' not in raw


def test_arbitrary_exception_diagnostic_claims_are_not_trusted(tmp_path):
    error=RuntimeError('SENSITIVE_EXCEPTION_SENTINEL')
    error.diagnostic={'category':'sql_permission_denied','upstream_code':229,'server_message':'SENSITIVE_ROW_SENTINEL'}
    record,raw=attempt(tmp_path,error)
    assert record['diagnostic']['category']=='unknown' and record['diagnostic']['upstream_code'] is None
    assert 'SENSITIVE_' not in raw and 'sql_permission_denied' not in raw

@pytest.mark.parametrize('code',[True,False,float('nan'),'SENSITIVE_CODE_SENTINEL'*10,{'password':'SENSITIVE_NESTED_SENTINEL'}])
def test_nonfinite_or_unexpected_transport_codes_never_serialize_contents(tmp_path,code):
    record,raw=attempt(tmp_path,EvidenceTransportUnavailable('SENSITIVE_EXCEPTION_SENTINEL',code=code))
    assert record['diagnostic']['upstream_code'] is None
    assert 'SENSITIVE_' not in raw and 'password' not in raw and 'NaN' not in raw

@pytest.mark.parametrize('kind',['complete_catalogue_capture','bounded_sample','structural_path'])
def test_each_probe_family_uses_the_same_redacted_diagnostic_boundary(tmp_path,kind):
    try:parse_preview_packet({'errorCode':'21300070','message':'SENSITIVE_SERVER_SENTINEL'},1)
    except PreviewExecutionError as error:record,raw=attempt(tmp_path,error,kind)
    assert record['probe_kind']==kind and record['diagnostic']['category']=='preview_column_limit'
    assert record['diagnostic']['upstream_code']=='21300070'
    assert record['response_is_validated_evidence'] is False
    assert 'SENSITIVE_SERVER_SENTINEL' not in raw

@pytest.mark.parametrize('code',[0,-2147467259,'08001','9223372036854775807'])
def test_bounded_numeric_protocol_codes_preserve_exact_text(tmp_path,code):
    record,_=attempt(tmp_path,EvidenceTransportUnavailable(code=code))
    assert record['diagnostic']['upstream_code']==str(code)


def test_unknown_diagnostic_objects_are_not_stringified_or_serialized(tmp_path):
    class ForbiddenRepr:
        def __str__(self):pytest.fail('Never stringify arbitrary diagnostic objects')
        def __repr__(self):pytest.fail('Never repr arbitrary diagnostic objects')
    error=PreviewExecutionError('response_protocol_error')
    error.diagnostic={'category':{'credential':'SENSITIVE_DIAGNOSTIC_SENTINEL'},'upstream_code':ForbiddenRepr(),
                      'server_message':'SENSITIVE_SERVER_SENTINEL'}
    record,raw=attempt(tmp_path,error)
    assert record['diagnostic']['category']=='unknown' and record['diagnostic']['upstream_code'] is None
    assert 'SENSITIVE_' not in raw and 'credential' not in raw


def test_exception_subclass_diagnostic_getter_is_never_executed(tmp_path):
    accessed=[]
    class GetterError(PreviewExecutionError):
        def __getattribute__(self,name):
            if name=='diagnostic':
                accessed.append(True)
                raise ValueError('SENSITIVE_GETTER_SENTINEL')
            return super().__getattribute__(name)
    error=GetterError('response_protocol_error')
    record,raw=attempt(tmp_path,error)
    assert accessed==[] and record['status']=='execution_failed'
    assert record['diagnostic']['category']=='unknown' and 'SENSITIVE_' not in raw
    assert record['finished_at']


def test_diagnostic_dict_subclass_getter_is_never_executed(tmp_path):
    accessed=[]
    class GetterDict(dict):
        def get(self,*args):
            accessed.append(True)
            raise ValueError('SENSITIVE_DICT_SENTINEL')
    error=PreviewExecutionError('response_protocol_error');error.diagnostic=GetterDict(category='sql_permission_denied')
    record,raw=attempt(tmp_path,error)
    assert accessed==[] and record['status']=='execution_failed'
    assert record['diagnostic']['category']=='unknown' and 'SENSITIVE_' not in raw


@pytest.mark.parametrize('field,allowed',[('category','sql_permission_denied'),('upstream_code','client_timeout')])
def test_string_subclass_cannot_forge_allowlist_membership_and_leak_contents(tmp_path,field,allowed):
    accessed=[]
    class ForgedString(str):
        def __hash__(self):accessed.append('hash');return hash(allowed)
        def __eq__(self,other):accessed.append('eq');return True
        def encode(self,*args,**kwargs):accessed.append('encode');raise ValueError('Never encode subclass')
    error=PreviewExecutionError('response_protocol_error')
    error.diagnostic={'category':'response_protocol_error','upstream_code':None,field:ForgedString('SENSITIVE_FORGED_SENTINEL')}
    record,raw=attempt(tmp_path,error)
    assert accessed==[] and 'SENSITIVE_FORGED_SENTINEL' not in raw
    assert record['diagnostic'][field] == ('unknown' if field=='category' else None)


@pytest.mark.parametrize('field',['category','upstream_code'])
def test_unencodable_unknown_label_does_not_mask_original_error(tmp_path,field):
    error=PreviewExecutionError('response_protocol_error')
    error.diagnostic={'category':'response_protocol_error','upstream_code':None,field:'\ud800'}
    record,raw=attempt(tmp_path,error)
    assert record['status']=='execution_failed' and record['finished_at']
    assert record['diagnostic'][field] == ('unknown' if field=='category' else None)
    assert '\\ud800' not in raw and record['diagnostic'].get(field+'_sha256') is None


def test_plain_dict_with_active_nonbuiltin_key_is_not_queried(tmp_path):
    accessed=[]
    class ActiveKey:
        def __hash__(self):return hash('category')
        def __eq__(self,other):
            accessed.append(True)
            raise ValueError('SENSITIVE_ACTIVE_KEY_SENTINEL')
    error=PreviewExecutionError('response_protocol_error');error.diagnostic={ActiveKey():'SENSITIVE_VALUE_SENTINEL'}
    record,raw=attempt(tmp_path,error)
    assert accessed==[] and record['diagnostic']['category']=='unknown'
    assert 'SENSITIVE_' not in raw


def test_diagnostic_enrichment_failure_cannot_mask_original_transport_failure(tmp_path,monkeypatch):
    def fail(*args):raise ValueError('SENSITIVE_ENRICHMENT_SENTINEL')
    monkeypatch.setattr('report_agent.evidence.preparation_feedback._safe_preview_diagnostic',fail)
    record,raw=attempt(tmp_path,EvidenceTransportUnavailable('SENSITIVE_ORIGINAL_SENTINEL'))
    assert record['status']=='execution_failed' and record['finished_at']
    assert record['diagnostic']['category']=='unknown' and 'SENSITIVE_' not in raw
