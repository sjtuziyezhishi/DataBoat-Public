"""Build an AUXILIARY diagnostic CPT, never an original-template migration.

Dataset serialization is delegated to the installed FineReport SDK. Existing
native chart fragments and styles are reused; no database connections survive.
This intentionally replaces original pages and parameters. It MUST NOT be
used as evidence of template-preserving migration completion. Validate actual
migration outputs with reporting.template_contract instead.
"""
from copy import deepcopy
from decimal import Decimal, InvalidOperation
from xml.dom import minidom
from xml.parsers.expat import ExpatError


def _parse(data):
    if b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():raise ValueError('XML declarations forbidden')
    return minidom.parseString(data)


def _native_dataset(data):
    # FineReport XMLable streams may serialize TableDataMap and Report as
    # sibling document fragments. Import only the SDK dataset fragment.
    try:return _parse(data)
    except ExpatError:
        start=data.find(b'<TableDataMap');end=data.find(b'</TableDataMap>')
        if start<0 or end<start:raise ValueError('native dataset map missing')
        prefix=data[:start].strip()
        if prefix and not (prefix.startswith(b'<?xml ') and prefix.endswith(b'?>')):
            raise ValueError('unexpected native stream prefix')
        return _parse(data[start:end+len(b'</TableDataMap>')])


def _currency(value):
    return None if value is None or not str(value).strip() else str(value)


def _decimal(value):
    try:
        amount=Decimal(str(value))
        return amount if amount.is_finite() else None
    except (InvalidOperation,ValueError):return None


def embedded_input_xml(bundle,currency,dataset_name):
    doc=minidom.Document();root=doc.createElement('data');root.setAttribute('dataset',dataset_name);doc.appendChild(root)
    numeric={'years','months','dyear','dmonth','days','outstandingAmount','outstandingAmountRMB','iNatMoney'}|{'level'+str(i) for i in range(1,6)}|{'levelRMB'+str(i) for i in range(1,6)}
    for key in bundle['columns']:
        valid=all(row.get(key) is None or _decimal(row[key]) is not None for row in bundle['rows'] if _currency(row.get('cexchName'))==currency)
        element=doc.createElement('column');element.setAttribute('name',key);element.setAttribute('type','decimal' if key in numeric and valid else 'string');root.appendChild(element)
    for row in bundle['rows']:
        if _currency(row.get('cexchName'))!=currency:continue
        element=doc.createElement('row');root.appendChild(element)
        for key in bundle['columns']:
            value=doc.createElement('v');element.appendChild(value)
            if row.get(key) is None:value.setAttribute('null','true')
            else:value.appendChild(doc.createTextNode(str(row[key])))
    return doc.toxml(encoding='UTF-8')


def build_native_partial_cpt(template_xml,embedded_workbooks,bundle):
    doc=_parse(template_xml);root=doc.documentElement
    reports=[n for n in root.childNodes if n.nodeType==n.ELEMENT_NODE and n.tagName=='Report']
    maps=[n for n in root.childNodes if n.nodeType==n.ELEMENT_NODE and n.tagName=='TableDataMap']
    groups=bundle['currencies']
    names=['M1_'+str(i) for i in range(len(groups))]
    if len(reports)<2 or len(maps)!=1 or set(names)!=set(embedded_workbooks):raise ValueError('template and embedded datasets required')
    if bundle['scope_status']!='complete_bounded_result':raise ValueError('native full preview requires untruncated result')
    new_map=doc.createElement('TableDataMap')
    for name in names:
        data=embedded_workbooks[name]
        native=_native_dataset(data);tables=native.getElementsByTagName('TableData')
        if len(tables)!=1 or tables[0].getAttribute('name')!=name or tables[0].getAttribute('class')!='com.fr.data.impl.EmbeddedTableData':
            raise ValueError('only exact named native embedded datasets allowed')
        new_map.appendChild(doc.importNode(tables[0],True))
    root.replaceChild(new_map,maps[0]);base=reports[1]
    for report in reports:root.removeChild(report)
    for element in list(root.childNodes):
        if element.nodeType==element.ELEMENT_NODE and element.tagName in ['ReportParameterAttr','ReportWebAttr']:root.removeChild(element)

    def put_text(element,text):
        for child in list(element.childNodes):element.removeChild(child)
        element.appendChild(doc.createTextNode(str(text)))

    def cell(parent,col,row,value,style='3',span=1,number=False):
        element=doc.createElement('C');element.setAttribute('c',str(col));element.setAttribute('r',str(row));element.setAttribute('s',style)
        if span>1:element.setAttribute('cs',str(span))
        obj=doc.createElement('O');element.appendChild(obj)
        amount=_decimal(value) if number and value is not None else None
        if amount is not None:
            obj.setAttribute('t','XMLable');obj.setAttribute('class','com.fr.base.Formula')
            attrs=doc.createElement('Attributes');attrs.appendChild(doc.createTextNode('=ROUND('+format(amount,'f')+',2)'));obj.appendChild(attrs)
        else:obj.appendChild(doc.createTextNode('未核实' if value is None else str(value)))
        element.appendChild(doc.createElement('PrivilegeControl'));element.appendChild(doc.createElement('Expand'));parent.appendChild(element)
        return element

    def set_cell_text(report,col,row,text):
        element=next((c for c in report.getElementsByTagName('C') if c.getAttribute('c')==str(col) and c.getAttribute('r')==str(row)),None)
        if element is not None:put_text(element.getElementsByTagName('O')[0],text)

    def geometry(report,widths,heights=None,default_height=32):
        for tag,values,default in [('ColumnWidth',widths,100),('RowHeight',heights,default_height)]:
            if values is None:continue
            elements=[n for n in report.childNodes if n.nodeType==n.ELEMENT_NODE and n.tagName==tag]
            element=elements[0] if elements else doc.createElement(tag)
            if not elements:report.insertBefore(element,report.getElementsByTagName('CellElementList')[0])
            element.setAttribute('defaultValue',str(default*38100))
            put_text(element,','.join(str(v*38100) for v in values))

    def chart_definition(report,currency,unknown):
        definitions=report.getElementsByTagName('NormalReportDataDefinition')
        if not definitions:raise ValueError('native report chart definition missing')
        definition=definitions[0];series=definition.getElementsByTagName('Series')[0]
        old=series.getElementsByTagName('SeriesDefinition')
        if not old:raise ValueError('native series template missing')
        exemplar=old[0].cloneNode(True)
        for child in list(series.childNodes):series.removeChild(child)
        labels=['≤30天（含负值）','31–60天','61–90天','91–120天','120天以上']+(['未分类账龄'] if unknown else [])
        for i,label in enumerate(labels):
            item=exemplar.cloneNode(True)
            name=item.getElementsByTagName('SeriesName')[0].getElementsByTagName('Attributes')[0]
            value=item.getElementsByTagName('SeriesValue')[0].getElementsByTagName('Attributes')[0]
            put_text(name,'="'+label+'（万）"');put_text(value,'='+chr(ord('E')+i)+('10' if unknown else '11')+'/10000')
            series.appendChild(item)
        category=definition.getElementsByTagName('Category')[0].getElementsByTagName('Attributes')[0]
        put_text(category,'="'+currency.replace('"','""')+'"')

    # Currency overviews use the native chart, including unknown aging explicitly.
    for group in groups:
        currency=group['currency_display'];report=base.cloneNode(True);report.setAttribute('name',currency+'总览（含未知）')
        geometry(report,[80,90,100,150,130,130,130,130,130,150])
        cells=report.getElementsByTagName('C');container=cells[0].parentNode
        for element in list(cells):
            if element.getAttribute('r') not in ['0','1','7']:element.parentNode.removeChild(element)
            else:element.setAttribute('cs','10')
        set_cell_text(report,0,0,currency+'应收账龄｜包含未分类金额')
        set_cell_text(report,0,7,'截止2026-10-21｜已知五档＋未分类＝总额；业务口径待核实，待审核')
        headers=['币种','原记录数','日期未知行','总未收金额','≤30天（含负值）','31–60天','61–90天','91–120天','120天以上','未分类账龄']
        for i,label in enumerate(headers):cell(container,i,8,label,style='2')
        amount=group['amounts']['outstandingAmount'];unknown=sum(a['age_bucket'] is None for a in bundle['annotations'] if _currency(bundle['rows'][a['row_index']].get('cexchName'))==group['currency'])
        values=[currency,group['rows'],unknown,amount['total'],*amount['buckets'],amount['unknown_age']]
        for i,value in enumerate(values):cell(container,i,9,value,style='4' if i>=3 else '3',number=i>=3)
        chart_definition(report,currency,True);root.appendChild(report)
    # Detail sheets preserve native grouping, layout and per-customer amounts.
    for name,group in zip(names,groups):
        currency=group['currency_display'];report=base.cloneNode(True);report.setAttribute('name',currency+'客户明细')
        for element in report.getElementsByTagName('Attributes'):
            if element.hasAttribute('dsName'):element.setAttribute('dsName',name)
        set_cell_text(report,0,0,currency+'客户应收明细｜已知账龄占比')
        set_cell_text(report,0,7,'截止2026-10-21｜日期代理；本图不含未知账龄，完整金额见总览｜待审核')
        set_cell_text(report,4,8,'应收≤30天金额（含负值）')
        chart_definition(report,currency,False);root.appendChild(report)
    pending=base.cloneNode(True);pending.setAttribute('name','待核实明细')
    geometry(pending,[55,70,120,210,100,90,90,150,150,280],[36,28,10,32],default_height=48)
    cells=pending.getElementsByTagName('C');container=cells[0].parentNode
    for element in list(cells):element.parentNode.removeChild(element)
    cell(container,0,0,'M1 待核实记录｜不删除业务记录，不虚构日期、区域或金额',style='0',span=10)
    cell(container,0,1,'只读结果固定于2026-10-25；截止2026-10-21。内部核对不等于独立Review或人工批准。',style='1',span=10)
    headers=['原行号','币种','客户编码','客户','国家','区域','账龄天数','未收原币','折算RMB','待核实事项']
    for i,label in enumerate(headers):cell(container,i,3,label,style='2')
    flags={'unknown_age':'日期未知','unknown_region':'区域未维护','unknown_country':'国家未知','unverified_iNatMoney':'iNatMoney未取到值','negative_age':'负账龄待核实'}
    for index,annotation in enumerate(bundle['pending_rows'],4):
        row=bundle['rows'][annotation['row_index']]
        values=[annotation['row_index']+1,row.get('cexchName'),row.get('code'),row.get('name'),row.get('country') or '国家未知',annotation['region_display'],annotation['date_display'],row.get('outstandingAmount'),row.get('outstandingAmountRMB'),'；'.join(flags.get(f,f) for f in annotation['flags'])]
        for i,value in enumerate(values):cell(container,i,index,value,style='4' if i in [7,8] else '3',number=i in [7,8])
    root.appendChild(pending)
    result=doc.toxml(encoding='UTF-8')
    if b'DBTableData' in result or b'NameDatabaseConnection' in result:raise ValueError('live connection remained')
    return result
