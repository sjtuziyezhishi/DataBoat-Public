import hashlib
import pytest
from report_agent.migration.generation_job import _source_contracts
from report_agent.reporting.template_output_scope import required_output_columns
from report_agent.orchestration.codex_factory import _validate_output_contract


def workbook(formula='',extra=''):
 return ('''<WorkBook><TableDataMap><TableData name="ds"><Query>SELECT * FROM Inventory</Query></TableData></TableDataMap>
 <Report name="sheet"><ColumnWidth defaultValue="10">10,0,0</ColumnWidth><CellElementList>
 <C c="0" r="0"><O t="DSColumn"><Attributes dsName="ds" columnName="Name"/></O></C>
 <C c="1" r="0"><O t="DSColumn"><Attributes dsName="ds" columnName="Old"/></O><Expand dir="0"/></C>
 <C c="2" r="0"><O t="DSColumn"><Attributes dsName="ds" columnName="Needed"/></O><Expand dir="0"/></C>
 </CellElementList>'''+formula+'</Report>'+extra+'</WorkBook>').encode()


def record(raw,fields=None,exclusions=None):
 r={'dataset_name':'ds','verified':True,'source_cpt_sha256':hashlib.sha256(raw).hexdigest(),
    'source_sql_sha256':hashlib.sha256(b'SELECT * FROM Inventory').hexdigest(),
    'columns':['Name','Old','Needed','UnusedPhysical']}
 if fields is not None:r['template_output_scope']={'kind':'template_used_business_fields_v1','required_fields':fields,'excluded_hidden_fields':exclusions or []}
 return r


def test_selected_template_contract_keeps_full_measured_source_and_strict_default():
 raw=workbook();r=record(raw,['Name','Old','Needed']);c=_source_contracts([r],raw)['ds']
 assert c['columns']==r['columns']
 assert required_output_columns(c)==['Name','Old','Needed']
 _validate_output_contract('SELECT * FROM Inventory','SELECT n AS Name,o AS Old,k AS Needed FROM target',source_columns=required_output_columns(c))
 strict=_source_contracts([record(raw)],raw)['ds']
 with pytest.raises(ValueError,match='missing source'):
  _validate_output_contract('SELECT * FROM Inventory','SELECT n AS Name,o AS Old,k AS Needed FROM target',source_columns=required_output_columns(strict))


def test_agent_payload_preserves_selected_template_scope_instead_of_full_physical_schema():
 from report_agent.orchestration.codex_factory import CodexAgentContext
 raw=workbook();contract=_source_contracts([record(raw,['Name','Old','Needed'])],raw)['ds']
 context=CodexAgentContext(report_id='r',source_mode='migration',target_system='U9',
     private_source={'source_sql':'SELECT * FROM Inventory','source_output_contract':contract})
 payload=context.to_dict(stage='monolithic')
 assert payload['evidence']['source_output_columns']==['Name','Old','Needed']
 from report_agent.reporting.partial_delivery import _pending_columns
 from types import SimpleNamespace
 assert _pending_columns(SimpleNamespace(source_sql='SELECT * FROM Inventory',name='ds'),
      {'field_references':[]},contract)==['Name','Old','Needed']


def test_explicit_hidden_exclusion_cannot_erase_formula_dependency():
 raw=workbook('<C c="0" r="1"><O t="Formula">C1</O></C>')
 r=record(raw,['Name','Needed'],[{'field':'Old','reason':'Administrator audited unused nonexpanding hidden cell.'}])
 c=_source_contracts([r],raw)['ds'];assert required_output_columns(c)==['Name','Needed']
 assert c['template_output_scope']['business_equivalence_verified'] is False
 r=record(raw,['Name','Old'],[{'field':'Needed','reason':'Attempt to drop consumed cell.'}])
 with pytest.raises(ValueError,match='referenced'):_source_contracts([r],raw)


@pytest.mark.parametrize('fields,excluded',[
 (['Name'],[]), (['Name','Old','Invented'],[]),
 (['Old','Needed'],[{'field':'Name','reason':'Visible field must stay.'}]),
 (['Name','Needed'],[{'field':'Old','reason':''}]),
])
def test_missing_invented_visible_and_unexplained_scope_changes_refuse(fields,excluded):
 raw=workbook()
 with pytest.raises(ValueError):_source_contracts([record(raw,fields,excluded)],raw)


def test_scripts_refuse_hidden_exclusion_and_source_fingerprint_still_binds():
 raw=workbook(extra='<JavaScript>consume("B1")</JavaScript>');r=record(raw,['Name','Needed'],[{'field':'Old','reason':'Not enough proof.'}])
 with pytest.raises(ValueError,match='(?i)unresolved'):_source_contracts([r],raw)
 raw=workbook();r=record(raw,['Name','Old','Needed']);r['source_cpt_sha256']='0'*64
 with pytest.raises(ValueError,match='exact CPT'):_source_contracts([r],raw)


def test_procedural_source_template_requirements_are_not_a_schema_certificate():
 raw=workbook().replace(b'SELECT * FROM Inventory',b'EXEC source_program @document')
 r=record(raw,['Name','Old','Needed']);r.update(requirements_only=True,verified=False,columns=[])
 r['source_sql_sha256']=hashlib.sha256(b'EXEC source_program @document').hexdigest()
 c=_source_contracts([r],raw)['ds']
 assert c['verified'] is False and c['columns']==[]
 assert c['template_output_scope']['source_output_interface_verified'] is False
 _validate_output_contract('EXEC source_program @document',
     'SELECT n AS Name,o AS Old,k AS Needed FROM target',source_columns=required_output_columns(c))
 with pytest.raises(ValueError,match='missing source'):
  _validate_output_contract('EXEC source_program @document',
     'SELECT n AS Name,o AS Old FROM target',source_columns=required_output_columns(c))
 r['verified']=True
 with pytest.raises(ValueError,match='without claiming source schema'):_source_contracts([r],raw)


def test_requirements_only_cannot_invent_source_columns_or_skip_dynamic_review():
 raw=workbook();r=record(raw,['Name','Old','Needed']);r.update(requirements_only=True,verified=False)
 with pytest.raises(ValueError,match='without claiming source schema'):_source_contracts([r],raw)
 raw=workbook(extra='<JavaScript>consume("B1")</JavaScript>')
 r=record(raw,['Name','Old','Needed']);r.update(requirements_only=True,verified=False,columns=[])
 with pytest.raises(ValueError,match='Unresolved'):_source_contracts([r],raw)
