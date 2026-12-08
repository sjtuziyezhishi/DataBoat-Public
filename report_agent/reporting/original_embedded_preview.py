"""Original-layout, fixed-result review preview, never a live migration claim."""
import xml.etree.ElementTree as ET
from copy import deepcopy
from .template_contract import validate_template_preserved, require_complete_dataset_coverage


def build_original_embedded_preview(source, native_datasets):
    validate_template_preserved(source, source)
    require_complete_dataset_coverage(source, set(native_datasets))
    root = ET.fromstring(source)
    old_map = root.find('TableDataMap')
    preserved = [ET.tostring(x) for x in root if x.tag != 'TableDataMap']
    new_map = ET.Element('TableDataMap', old_map.attrib)
    native_fragments = []
    for definition in old_map.findall('TableData'):
        name = definition.get('name')
        raw = native_datasets[name]
        if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
            raise ValueError('XML entities forbidden')
        start, end = raw.find(b'<TableDataMap'), raw.find(b'</TableDataMap>')
        if start < 0 or end < start:
            raise ValueError('Native dataset map missing')
        dataset_map = ET.fromstring(raw[start:end+len(b'</TableDataMap>')])
        nodes = dataset_map.findall('TableData')
        if len(nodes) != 1 or nodes[0].get('name') != name or nodes[0].get('class') != 'com.fr.data.impl.EmbeddedTableData':
            raise ValueError('Exact named native embedded dataset required')
        if nodes[0].find('.//Connection') is not None or nodes[0].find('.//Query') is not None:
            raise ValueError('Preview must contain no live SQL connections')
        new_map.append(deepcopy(nodes[0]))
        # The validated native map contains exactly one dataset. Preserve its
        # bytes, including CDATA and self-closing empty dataset representation.
        inner_start = raw.find(b'>', start) + 1
        native_fragments.append(raw[inner_start:end])
    position = list(root).index(old_map)
    root.remove(old_map); root.insert(position, new_map)
    assert [ET.tostring(x) for x in root if x.tag != 'TableDataMap'] == preserved
    # FineReport's compressed RowData reader requires the SDK's CDATA event.
    # XML equivalence is insufficient: ElementTree removes CDATA boundaries.
    map_start = source.find(b'<TableDataMap')
    map_open_end = source.find(b'>', map_start) + 1
    map_end = source.find(b'</TableDataMap>', map_open_end)
    if map_start < 0 or map_open_end == 0 or map_end < 0:
        raise ValueError('Source dataset map missing')
    return (source[:map_open_end] + b'\n'.join(native_fragments)
            + source[map_end:])
