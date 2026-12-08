"""Stage workbook with live available sources and native empty pending sources."""
from xml.dom import minidom
import xml.etree.ElementTree as ET
from .original_embedded_preview import build_original_embedded_preview


def build_hybrid_original_preview(source, native_datasets, sql_by_name, connection_by_name):
    if set(sql_by_name) != set(connection_by_name):
        raise ValueError('Every live dataset requires an explicit named connection')
    if not set(sql_by_name).issubset(native_datasets):
        raise ValueError('Unknown live dataset')
    # Native placeholders supply all names, including missing data without SQL.
    embedded = build_original_embedded_preview(source, native_datasets)
    old = minidom.parseString(source)
    new = minidom.parseString(embedded)
    original_map = next(n for n in old.documentElement.childNodes if n.nodeType == n.ELEMENT_NODE and n.tagName == 'TableDataMap')
    new_map = next(n for n in new.documentElement.childNodes if n.nodeType == n.ELEMENT_NODE and n.tagName == 'TableDataMap')
    originals = {n.getAttribute('name'): n for n in original_map.childNodes if n.nodeType == n.ELEMENT_NODE and n.tagName == 'TableData'}
    for node in list(new_map.childNodes):
        if node.nodeType != node.ELEMENT_NODE or node.tagName != 'TableData':
            continue
        name = node.getAttribute('name')
        if name not in sql_by_name:
            continue
        sql, connection = sql_by_name[name], connection_by_name[name]
        if not isinstance(sql, str) or not sql.strip() or not connection.strip():
            raise ValueError('Empty live SQL or connection')
        replacement = new.importNode(originals[name], True)
        query = next((x for x in replacement.childNodes if x.nodeType == x.ELEMENT_NODE and x.tagName == 'Query'), None)
        connections = replacement.getElementsByTagName('Connection')
        if query is None or len(connections) != 1 or connections[0].getAttribute('class') != 'com.fr.data.impl.NameDatabaseConnection':
            raise ValueError('Unsupported original SQL connection')
        database = connections[0].getElementsByTagName('DatabaseName')[0]
        for target, value in [(query, sql), (database, connection)]:
            while target.firstChild:
                target.removeChild(target.firstChild)
            if target is query:
                if ']]>' in value:
                    raise ValueError('Unsupported CDATA terminator in query')
                target.appendChild(new.createCDATASection(value))
            else:
                target.appendChild(new.createTextNode(value))
        new_map.replaceChild(replacement, node)
    start = embedded.index(b'<TableDataMap')
    end = embedded.index(b'</TableDataMap>', start) + len(b'</TableDataMap>')
    result = embedded[:start] + new_map.toxml(encoding='utf-8') + embedded[end:]
    root = ET.fromstring(result)
    for item in root.findall('./TableDataMap/TableData'):
        if item.get('name') not in sql_by_name and (item.find('.//Query') is not None or item.find('.//Connection') is not None):
            raise ValueError('Pending source must never connect to a database')
    return result
