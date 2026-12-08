"""Fail closed when a migration candidate replaces the original workbook UI."""
import xml.etree.ElementTree as ET
from copy import deepcopy


def validate_template_preserved(source: bytes, candidate: bytes, *, query_body_paths=()) -> None:
    for raw in (source, candidate):
        if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
            raise ValueError('XML declarations forbidden')
    old, new = ET.fromstring(source), ET.fromstring(candidate)
    for path in query_body_paths:
        if len(path) != 3 or any(type(i) is not int or i < 0 for i in path):
            raise ValueError('Query body scope must address a direct top-level Query')
        for root in (old, new):
            data_map = list(root)[path[0]]
            dataset = list(data_map)[path[1]]
            query = list(dataset)[path[2]]
            if data_map.tag != 'TableDataMap' or dataset.tag != 'TableData' or query.tag != 'Query':
                raise ValueError('Query body scope must address a direct top-level Query')
            for child in list(query): query.remove(child)
            query.text = '__MIGRATED_QUERY_BODY__'
    def contract(root):
        return [ET.tostring(node) for node in root if node.tag != 'TableDataMap']
    if old.tag != new.tag or old.attrib != new.attrib or contract(old) != contract(new):
        raise ValueError('Original workbook pages, layout, parameters or other template settings changed')
    def definitions(root):
        return [(n.get('name'), n.get('class')) for n in root.findall('./TableDataMap/TableData')]
    if definitions(old) != definitions(new):
        raise ValueError('Original dataset names, order or classes changed')
    def dataset_contract(root):
        maps = deepcopy(root.findall('./TableDataMap'))
        for data_map in maps:
            for node in data_map.findall('./TableData'):
                query = node.find('Query')
                if query is not None:
                    query.text = '__MIGRATED_QUERY__'
                    connection_name = node.find('./Connection/DatabaseName')
                    if connection_name is not None:
                        connection_name.text = '__TARGET_CONNECTION__'
        return [ET.tostring(node) for node in maps]
    if dataset_contract(old) != dataset_contract(new):
        raise ValueError('Dataset configuration changed outside SQL and target connection')


def require_complete_dataset_coverage(source: bytes, migrated_names: set[str]) -> None:
    root = ET.fromstring(source)
    required = {n.get('name') for n in root.findall('./TableDataMap/TableData') if n.find('Query') is not None}
    if required != migrated_names:
        raise ValueError('Incomplete migration coverage; missing=' + repr(sorted(required-migrated_names)) + '; extra=' + repr(sorted(migrated_names-required)))
