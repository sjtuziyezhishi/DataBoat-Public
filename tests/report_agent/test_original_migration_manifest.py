import hashlib
import json
import xml.etree.ElementTree as ET

import pytest

from report_agent.reporting.original_migration import write_original_candidate


SOURCE = b'<WorkBook><TableDataMap><TableData name="a" class="DB"><Query>old</Query><Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>U8</DatabaseName></Connection></TableData></TableDataMap><Report name="original"/></WorkBook>'


def manifest(tmp_path, datasets=None):
    (tmp_path / 'original.cpt').write_bytes(SOURCE)
    (tmp_path / 'a.sql').write_text('SELECT x FROM dbo.U9', encoding='utf-8')
    data = {'source_cpt': 'original.cpt', 'source_sha256': hashlib.sha256(SOURCE).hexdigest(),
            'datasets': datasets if datasets is not None else [{'name': 'a', 'sql_file': 'a.sql', 'connection': 'U9'}]}
    path = tmp_path / 'manifest.json'
    path.write_text(json.dumps(data), encoding='utf-8')
    return path


def test_manifest_writes_original_pages_without_claiming_business_approval(tmp_path):
    path = manifest(tmp_path)
    result = write_original_candidate(path, tmp_path / 'candidate.cpt')
    root = ET.parse(tmp_path / 'candidate.cpt').getroot()
    assert root.find('./Report').get('name') == 'original'
    assert root.findtext('./TableDataMap/TableData/Query') == 'SELECT x FROM dbo.U9'
    assert (tmp_path / 'original.cpt').read_bytes() == SOURCE
    assert result['template_preserved'] is True
    assert result['business_validation'] == 'not_performed'
    assert result['human_approval'] == 'pending'


def test_manifest_rejects_partial_coverage_without_creating_candidate(tmp_path):
    path = manifest(tmp_path, [])
    with pytest.raises(ValueError, match='Incomplete'):
        write_original_candidate(path, tmp_path / 'candidate.cpt')
    assert not (tmp_path / 'candidate.cpt').exists()


def test_manifest_rejects_duplicate_dataset_names(tmp_path):
    row = {'name': 'a', 'sql_file': 'a.sql', 'connection': 'U9'}
    path = manifest(tmp_path, [row, row])
    with pytest.raises(ValueError, match='Duplicate'):
        write_original_candidate(path, tmp_path / 'candidate.cpt')


def test_manifest_rejects_changed_source_fingerprint(tmp_path):
    path = manifest(tmp_path)
    (tmp_path / 'original.cpt').write_bytes(SOURCE.replace(b'original', b'changed'))
    with pytest.raises(ValueError, match='fingerprint'):
        write_original_candidate(path, tmp_path / 'candidate.cpt')


def test_manifest_never_overwrites_source_or_existing_candidate(tmp_path):
    path = manifest(tmp_path)
    with pytest.raises(ValueError, match='overwrite'):
        write_original_candidate(path, tmp_path / 'original.cpt')
    (tmp_path / 'candidate.cpt').write_bytes(b'existing')
    with pytest.raises(ValueError, match='overwrite'):
        write_original_candidate(path, tmp_path / 'candidate.cpt')
    assert (tmp_path / 'candidate.cpt').read_bytes() == b'existing'
