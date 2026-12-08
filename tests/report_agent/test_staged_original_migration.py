import xml.etree.ElementTree as ET
import pytest
from report_agent.reporting.original_migration import build_staged_original_migration


def test_missing_source_is_isolated_without_blocking_available_query():
    source=b'<WorkBook><TableDataMap><TableData name="available" class="sql"><Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>old</DatabaseName></Connection><Query>SELECT 1</Query></TableData><TableData name="missing" class="sql"><Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>old</DatabaseName></Connection><Query>SELECT * FROM old_unknown</Query></TableData></TableDataMap><Report name="original"/></WorkBook>'
    result=build_staged_original_migration(source,{'available':'SELECT 2'},{'available':'u9'},['missing'])
    root=ET.fromstring(result)
    nodes=root.findall('./TableDataMap/TableData')
    assert nodes[0].findtext('Query')=='SELECT 2'
    assert nodes[1].findtext('./Connection/DatabaseName')=='__PENDING_REVIEW_DO_NOT_CONNECT__'
    assert root.find('Report').get('name')=='original'
    with pytest.raises(ValueError):
        build_staged_original_migration(source,{'available':'SELECT 2'},{'available':'u9'},[])
