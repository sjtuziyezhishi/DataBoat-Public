"""Bounded, inert XLSX intake. Examples are never database query results."""
import base64,hashlib,io,json,re,zipfile
from pathlib import Path,PurePosixPath
from xml.etree import ElementTree as ET

def _xml(raw):
 if b'\x00' in raw or b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():raise ValueError('XML entities are not allowed')
 try:return ET.fromstring(raw)
 except ET.ParseError as e:raise ValueError('Invalid workbook XML') from e

def _tag(e):return e.tag.rsplit('}',1)[-1]

def import_workbook(body,root):
 if not isinstance(body,dict) or set(body)-{'filename','content_base64','sheet'}:raise ValueError('Invalid import request')
 filename=body.get('filename','')
 if not isinstance(filename,str) or not 1<=len(filename)<=200 or '/' in filename or '\\' in filename or not filename.lower().endswith('.xlsx'):raise ValueError('请上传xlsx格式，不支持xls或宏工作簿')
 encoded=body.get('content_base64')
 if not isinstance(encoded,str) or len(encoded)>8_000_000:raise ValueError('Excel文件过大')
 try:raw=base64.b64decode(encoded,validate=True)
 except Exception as e:raise ValueError('Invalid workbook encoding') from e
 if not 0<len(raw)<=6_000_000:raise ValueError('Excel文件大小不符')
 try:z=zipfile.ZipFile(io.BytesIO(raw))
 except zipfile.BadZipFile as e:raise ValueError('Invalid XLSX archive') from e
 with z:
  entries=z.infolist()
  if len(entries)>500 or sum(e.file_size for e in entries)>24_000_000 or len({e.filename for e in entries})!=len(entries):raise ValueError('Excel展开预算超限')
  if any('vbaProject' in e.filename or PurePosixPath(e.filename).is_absolute() or '..' in PurePosixPath(e.filename).parts for e in entries):raise ValueError('Active or unsafe workbook')
  def read(name):
   try:return _xml(z.read(name))
   except KeyError as e:raise ValueError('Incomplete workbook') from e
  wb=read('xl/workbook.xml');rels=read('xl/_rels/workbook.xml.rels')
  targets={e.attrib.get('Id'):e.attrib.get('Target') for e in rels if e.attrib.get('TargetMode')!='External'}
  shared=[]
  if 'xl/sharedStrings.xml' in z.namelist():shared=[''.join(e.itertext()) for e in read('xl/sharedStrings.xml') if _tag(e)=='si']
  sheets=[]
  for sheet in wb.iter():
   if _tag(sheet)!='sheet':continue
   if len(sheets)>=10:raise ValueError('每次最多导入10个工作表')
   rid=next((v for k,v in sheet.attrib.items() if k.rsplit('}',1)[-1]=='id'),None);target=targets.get(rid)
   if not target or '..' in PurePosixPath(target).parts:raise ValueError('Invalid sheet relationship')
   name=target.lstrip('/') if target.startswith('/') else 'xl/'+target
   tree=read(name);rows={}
   for row in tree.iter():
    if _tag(row)!='row':continue
    number=int(row.attrib.get('r','0'))
    if number>101:continue
    values={}
    for cell in row:
     if _tag(cell)!='c':continue
     ref=cell.attrib.get('r','');m=re.fullmatch(r'([A-Z]{1,3})[0-9]+',ref)
     if not m:raise ValueError('Invalid cell address')
     col=0
     for char in m[1]:col=col*26+ord(char)-64
     v=next((e.text or '' for e in cell if _tag(e)=='v'),'')
     if cell.attrib.get('t')=='inlineStr':v=''.join(t.text or '' for t in cell.iter() if _tag(t)=='t')
     elif cell.attrib.get('t')=='s':
      try:v=shared[int(v)]
      except (ValueError,IndexError) as e:raise ValueError('Invalid shared string') from e
     if len(v)>2000:raise ValueError('单元格文字过长')
     values[col]=v
    rows[number]=values
   headers={c:v.strip() for c,v in sorted(rows.get(1,{}).items()) if v.strip()}
   if not headers:continue
   if len(headers)>30 or len(set(headers.values()))!=len(headers):raise ValueError('字段需唯一，每表最多30个字段')
   if any(len(v)>200 for v in headers.values()):raise ValueError('字段名过长')
   fields=[{'id':f'field_{i+1:03d}','label':label,'meaning':label} for i,label in enumerate(headers.values())]
   examples=[[values.get(c,'') for c in headers] for n,values in sorted(rows.items()) if n>1 and any(values.get(c,'') for c in headers)]
   sheets.append({'name':sheet.attrib.get('name','Sheet'),'fields':fields,'sample_rows':examples})
 if not sheets:raise ValueError('Excel第一行未读到字段')
 sha=hashlib.sha256(raw).hexdigest();result={'filename':filename,'sha256':sha,'sheets':sheets,'examples_are_results':False}
 directory=Path(root)/'imports';directory.mkdir(parents=True,exist_ok=True,mode=0o700)
 binary=directory/(sha+'.xlsx');metadata=directory/(sha+'.json')
 if not binary.exists():
  with binary.open('xb') as f:f.write(raw)
  binary.chmod(0o600)
 if not metadata.exists():
  with metadata.open('x',encoding='utf8') as f:json.dump(result,f,ensure_ascii=False)
  metadata.chmod(0o600)
 return result
