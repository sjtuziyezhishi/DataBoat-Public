import xml.etree.ElementTree as ET
import pytest
from report_agent.reporting.hybrid_original_preview import build_hybrid_original_preview


def test_live_source_and_missing_native_source_preserve_original_pages():
    source=b'<WorkBook><TableDataMap>'+b''.join(b'<TableData name="'+n+b'" class="sql"><Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>old</DatabaseName></Connection><Query>SELECT 1</Query></TableData>' for n in [b'a',b'b'])+b'</TableDataMap><Report name="original"/></WorkBook>'
    native={n:b'<TableDataMap><TableData name="'+n.encode()+b'" class="com.fr.data.impl.EmbeddedTableData"><RowData><![CDATA[encoded<>&]]></RowData></TableData></TableDataMap>' for n in ['a','b']}
    result=build_hybrid_original_preview(source,native,{'a':'SELECT 2 WHERE 1 < 2'},{'a':'u9'})
    r=ET.fromstring(result);nodes=r.findall('./TableDataMap/TableData')
    assert b'<![CDATA[SELECT 2 WHERE 1 < 2]]>' in result
    assert nodes[0].findtext('Query')=='SELECT 2 WHERE 1 < 2'
    assert nodes[0].findtext('./Connection/DatabaseName')=='u9'
    assert nodes[1].find('Query') is None
    assert b'<![CDATA[encoded<>&]]>' in result
    assert result.endswith(b'<Report name="original"/></WorkBook>')
    with pytest.raises(ValueError):build_hybrid_original_preview(source,native,{'a':'SELECT 2'},{})
