import pytest
from report_agent.connectors.source_linked_schema import probe_linked_source_schema


class Transport:
 def __init__(self,rows=None):self.calls=[];self.rows=rows or [['dbo','items','VIEW']]
 def preflight(self):return {'connected':True,'database':'demo_legacy','profile_id':'source-demo_legacy'}
 def _preview(self,sql,limit):
  self.calls.append((sql,limit))
  if 'sys.servers' in sql:return {'data':{'columns':[{'columnName':k} for k in ['server_id','name','data_source','catalog']],'rows':[[1,'ERP-SOURCE','1192.0.2.1','0']]}}
  return {'data':{'columns':[{'columnName':k} for k in ['TABLE_SCHEMA','TABLE_NAME','TABLE_TYPE']],'rows':self.rows}}


def probe(t,**kwargs):return probe_linked_source_schema(t,server='ERP-SOURCE',database='legacy',table='items',approved_routes=[{'server':'ERP-SOURCE','database':'legacy','data_source':'192.0.2.1'}],**kwargs)


def test_one_exact_visible_namespace_with_fresh_route_proof():
 t=Transport();r=probe(t);assert r['resolved_schema']=='dbo';assert r['table']=='items';assert len(t.calls)==2
 assert t.calls[1][1]==2 and '[ERP-SOURCE].[legacy].INFORMATION_SCHEMA.TABLES' in t.calls[1][0]
 assert r['local_transport_identity']['database']=='demo_legacy' and r['qualified_target']['database']=='legacy'


@pytest.mark.parametrize('rows',[[['other','items','VIEW']],[['dbo','items','VIEW'],['other','items','VIEW']],[['dbo','elsewhere','VIEW']]])
def test_unknown_or_ambiguous_source_schema_fails(rows):
 with pytest.raises(ValueError):probe(Transport(rows))


def test_unapproved_route_rejects_before_remote_query():
 t=Transport()
 with pytest.raises(ValueError):probe_linked_source_schema(t,server='ERP-SOURCE',database='legacy',table='items',approved_routes=[])
 assert not t.calls
