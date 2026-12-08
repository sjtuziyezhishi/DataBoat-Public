import xml.etree.ElementTree as ET
import pytest
from report_agent.reporting.original_migration import build_original_migration
from report_agent.reporting.template_contract import validate_template_preserved

SOURCE=b'''<WorkBook><TableDataMap><TableData name="a" class="DB"><Query>old</Query><Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>U8</DatabaseName></Connection><Parameters><P name="date"/></Parameters></TableData></TableDataMap><Report name="original"><Cell formula="a.x"/></Report><ReportParameterAttr><P name="date"/></ReportParameterAttr></WorkBook>'''

def test_replaces_only_query_and_connection():
    out=build_original_migration(SOURCE,{'a':'SELECT x FROM dbo.U9'},{'a':'U9'})
    validate_template_preserved(SOURCE,out)
    root=ET.fromstring(out)
    assert root.findtext('./TableDataMap/TableData/Query')=='SELECT x FROM dbo.U9'
    assert root.findtext('./TableDataMap/TableData/Connection/DatabaseName')=='U9'
    assert ET.tostring(root.find('./TableDataMap/TableData/Parameters'))==ET.tostring(ET.fromstring(SOURCE).find('./TableDataMap/TableData/Parameters'))

def test_rejects_incomplete_sql_coverage():
    with pytest.raises(ValueError,match='Incomplete'):build_original_migration(SOURCE,{}, {})

def test_rejects_missing_target_connection():
    with pytest.raises(ValueError,match='explicit'):build_original_migration(SOURCE,{'a':'SELECT 1'}, {})

def test_rejects_changed_original_page():
    with pytest.raises(ValueError,match='template settings'):validate_template_preserved(SOURCE,SOURCE.replace(b'name="original"',b'name="replacement"'))

def test_rejects_changed_parameter_contract():
    with pytest.raises(ValueError,match='template settings'):validate_template_preserved(SOURCE,SOURCE.replace(b'<ReportParameterAttr>',b'<ReportParameterAttr changed="yes">'))


def test_rejects_changed_dataset_parameter():
    with pytest.raises(ValueError, match='Dataset configuration'):
        validate_template_preserved(SOURCE, SOURCE.replace(b'<P name="date"/>', b'<P name="other"/>', 1))


def test_rejects_changed_workbook_type():
    with pytest.raises(ValueError, match='template settings'):
        validate_template_preserved(SOURCE, SOURCE.replace(b'WorkBook', b'OtherBook'))
