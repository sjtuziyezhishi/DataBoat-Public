import hashlib
import pytest
from report_agent.migration.source_contract import apply_source_normalization


def fixture():
    original='SELECT code FROM old LEFT JOIN unused ON old.id=unused.id'
    source={'dataset_id':'d1','source_sql':original,'source_sql_sha256':hashlib.sha256(original.encode()).hexdigest(),'source_parameters':['dates','type']}
    contract={'original_sql_sha256':source['source_sql_sha256'],
              'normalized_sql':'SELECT code FROM old WHERE type=@type',
              'active_parameters':['type'],
              'equivalence_proof':{'static_basis':'unused left join to one grouped row per key',
                'comparisons':[{'original_rows':5,'normalized_rows':5,'original_only_rows':0,'normalized_only_rows':0,'receipt_sha256':'a'*64}]}}
    return source,contract


def test_normalization_preserves_original_identity_and_declared_template_parameters():
    source,contract=fixture();result=apply_source_normalization(source,contract)
    assert result['source_sql']==contract['normalized_sql']
    assert result['source_parameters']==['type']
    assert result['source_declared_parameters']==['dates','type']
    assert result['source_original_sql_sha256']==source['source_sql_sha256']
    assert source['source_sql']!=result['source_sql']


def test_different_original_sql_cannot_reuse_a_normalization():
    source,contract=fixture();contract['original_sql_sha256']='wrong'
    with pytest.raises(ValueError,match='source fingerprint'):apply_source_normalization(source,contract)


def test_unproven_or_different_results_cannot_be_normalized():
    source,contract=fixture();contract['equivalence_proof']['comparisons'][0]['original_only_rows']=1
    with pytest.raises(ValueError,match='equivalence'):apply_source_normalization(source,contract)


def test_normalization_cannot_add_a_runtime_parameter():
    source,contract=fixture();contract['active_parameters'].append('organization')
    with pytest.raises(ValueError,match='parameter'):apply_source_normalization(source,contract)
