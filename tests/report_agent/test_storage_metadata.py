import pytest
from report_agent.connectors.registered_catalog import probe_registered_columns,_FIELDS

FIELDS=(*_FIELDS,'CHARACTER_MAXIMUM_LENGTH','DATETIME_PRECISION','COLLATION_NAME')
class Transport:
    def __init__(self,storage):self.storage=storage;self.calls=[]
    def preflight(self):return {'connected':True}
    def _preview(self,sql,limit):
        self.calls.append(sql)
        return {'data':{'columns':[{'columnName':k} for k in FIELDS],
            'rows':[['items','label','nvarchar','__METADATA_NULL__','__METADATA_NULL__','1','YES',*self.storage]]}}


def probe(t):return probe_registered_columns(t,'warehouse',['items'],['warehouse'],include_storage=True)


def test_storage_metadata_preserves_actual_sizes_precision_and_collation():
    row=probe(Transport(['-1','__METADATA_NULL__','1Chinese_PRC_CI_AS']))['rows'][0]
    assert row['CHARACTER_MAXIMUM_LENGTH']==-1 and row['DATETIME_PRECISION'] is None
    assert row['COLLATION_NAME']=='Chinese_PRC_CI_AS'


@pytest.mark.parametrize('storage',[
    ['-2','__METADATA_NULL__','0'],['true','__METADATA_NULL__','0'],
    ['50','8','0'],['50','7','x'],['50','7','1x;DROP']])
def test_storage_metadata_rejects_unknown_numeric_or_collation_values(storage):
    with pytest.raises(ValueError):probe(Transport(storage))
