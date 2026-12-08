import base64,io,zipfile
import pytest
from report_agent.portal.excel_import import import_workbook

def workbook(header='<c r="A1" t="inlineStr"><is><t>客户</t></is></c><c r="C1" t="inlineStr"><is><t>数量</t></is></c>',extra=''):
 b=io.BytesIO()
 with zipfile.ZipFile(b,'w') as z:
  z.writestr('xl/workbook.xml','<workbook xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="明细" r:id="r1"/></sheets></workbook>')
  z.writestr('xl/_rels/workbook.xml.rels','<Relationships><Relationship Id="r1" Target="worksheets/sheet1.xml"/></Relationships>')
  z.writestr('xl/worksheets/sheet1.xml','<worksheet><sheetData><row r="1">'+header+'</row>'+extra+'</sheetData></worksheet>')
 return {'filename':'需求.xlsx','content_base64':base64.b64encode(b.getvalue()).decode()}

def test_optional_examples_sparse_headers_and_fingerprint_storage(tmp_path):
 body=workbook();r=import_workbook(body,tmp_path)
 assert [f['label'] for f in r['sheets'][0]['fields']]==['客户','数量']
 assert r['sheets'][0]['sample_rows']==[]
 assert (tmp_path/'imports'/(r['sha256']+'.xlsx')).exists()
 assert import_workbook(body,tmp_path)==r

def test_examples_align_with_header_and_never_execute_formula(tmp_path):
 r=import_workbook(workbook(extra='<row r="2"><c r="A2" t="inlineStr"><is><t>A客户</t></is></c><c r="C2"><f>1+1</f></c></row>'),tmp_path)
 assert r['sheets'][0]['sample_rows']==[['A客户','']]

def test_duplicate_header_and_xml_entities_are_rejected(tmp_path):
 with pytest.raises(ValueError):import_workbook(workbook(header='<c r="A1" t="inlineStr"><is><t>A</t></is></c><c r="B1" t="inlineStr"><is><t>A</t></is></c>'),tmp_path)
 with pytest.raises(ValueError):import_workbook({'filename':'../../x.xlsx','content_base64':'x'},tmp_path)
