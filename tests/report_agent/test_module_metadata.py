import pytest
from report_agent.connectors.module_metadata import probe_module_definition


class Transport:
    def __init__(self,definition='SELECT 1',length=None):self.calls=[];self.definition=definition;self.length=length
    def preflight(self):return {'connected':True,'database':'warehouse'}
    def _preview(self,sql,limit):
        self.calls.append((sql,limit))
        value='0' if self.definition is None else '1'+self.definition
        length=-1 if self.definition is None else len(self.definition.encode('utf-16-le'))
        return {'data':{'columns':[{'columnName':n} for n in ['name','object_type','definition','definition_bytes']],
            'rows':[['F_GetEnumName','FN',value,str(length if self.length is None else self.length)]]}}


def test_captures_only_explicit_module_without_execution():
    t=Transport();r=probe_module_definition(t,database='warehouse',schema='dbo',name='F_GetEnumName')
    assert r['state']=='measured' and r['definition']=='SELECT 1'
    assert r['definition_executed'] is False and r['database_modified'] is False
    assert 'sys.sql_modules' in t.calls[0][0] and t.calls[0][1]==2


def test_hidden_definition_does_not_mean_module_absent():
    r=probe_module_definition(Transport(None),database='warehouse',schema='dbo',name='F_GetEnumName')
    assert r['state']=='unavailable' and r['reason']=='definition_not_visible'


@pytest.mark.parametrize('kwargs',[{'name':"x'; EXEC x--"},{'database':'other'},{'max_bytes':True}])
def test_rejects_invalid_target_before_read(kwargs):
    t=Transport();args={'database':'warehouse','schema':'dbo','name':'F_GetEnumName'};args.update(kwargs)
    with pytest.raises(ValueError):probe_module_definition(t,**args)
    assert not t.calls


def test_rejects_truncated_definition():
    with pytest.raises(ValueError,match='length'):
        probe_module_definition(Transport(length=999),database='warehouse',schema='dbo',name='F_GetEnumName')


@pytest.mark.parametrize('object_type', ['V', 'U'])
def test_view_metadata_is_read_without_authorizing_table_or_definition_execution(object_type):
    class ViewTransport(Transport):
        def _preview(self, sql, limit):
            packet = super()._preview(sql, limit)
            packet['data']['rows'][0][:2] = ['business_view', object_type]
            return packet

    t = ViewTransport('CREATE VIEW dbo.business_view AS SELECT 1 AS value')
    if object_type == 'U':
        with pytest.raises(ValueError, match='identity'):
            probe_module_definition(t, database='warehouse', schema='dbo', name='business_view')
    else:
        r = probe_module_definition(t, database='warehouse', schema='dbo', name='business_view')
        assert r['state'] == 'measured' and r['object_type'] == 'V'
        assert r['definition_executed'] is False and r['database_modified'] is False
        assert "'V'" in t.calls[0][0]
    assert len(t.calls) == 1
    assert 'CREATE VIEW' not in t.calls[0][0]


def test_explicit_metadata_database_keeps_actual_default_identity():
    t = Transport()
    r = probe_module_definition(t, database='u9', schema='dbo', name='F_GetEnumName',
                                approved_databases=['u9'])
    assert r['state'] == 'measured' and r['database'] == 'u9'
    assert r['identity']['database'] == 'warehouse'
    assert '[u9].sys.objects' in t.calls[0][0]
    assert '[u9].sys.sql_modules' in t.calls[0][0]


@pytest.mark.parametrize('approved', [True, 'u9', [], ['other'], ["u9]; DROP TABLE x--"]])
def test_cross_database_metadata_requires_finite_explicit_identifier_allowlist(approved):
    t = Transport()
    with pytest.raises(ValueError, match='approval'):
        probe_module_definition(t, database='u9', schema='dbo', name='F_GetEnumName',
                                approved_databases=approved)
    assert not t.calls
