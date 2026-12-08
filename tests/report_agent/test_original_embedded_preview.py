import pytest
import xml.etree.ElementTree as ET
from report_agent.reporting.original_embedded_preview import build_original_embedded_preview


def test_original_pages_preserved_and_live_sql_removed():
    source=b'<WorkBook><TableDataMap><TableData name="a" class="sql"><Query>SELECT 1</Query></TableData></TableDataMap><Report name="original"><C value="kept"/></Report></WorkBook>'
    native=b'<TableDataMap><TableData name="a" class="com.fr.data.impl.EmbeddedTableData"/></TableDataMap>'
    result=build_original_embedded_preview(source,{'a':native})
    assert ET.tostring(ET.fromstring(result).find('Report'))==ET.tostring(ET.fromstring(source).find('Report'))
    assert b'SELECT' not in result
    with pytest.raises(ValueError):build_original_embedded_preview(source,{})


def test_native_compressed_cdata_preserved_byte_for_byte():
    source=b'<WorkBook><TableDataMap><TableData name="a" class="sql"><Query>SELECT 1</Query></TableData></TableDataMap><Report name="original"/></WorkBook>'
    fragment=b'<TableData name="a" class="com.fr.data.impl.EmbeddedTableData"><RowData><![CDATA[abc<>&compressed]]></RowData></TableData>'
    result=build_original_embedded_preview(source,{'a':b'<TableDataMap>'+fragment+b'</TableDataMap>'})
    assert fragment in result
