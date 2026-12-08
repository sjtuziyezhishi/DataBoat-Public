import pytest
from report_agent.connectors.source_mysql_metadata import probe_mysql_source_namespace, MYSQL_NAMESPACE_SQL


class Transport:
 config={'connection_name':'legacy'}
 def __init__(self,rows=None):self.calls=[];self.rows=rows
 def _preview(self,sql,limit):
  self.calls.append((sql,limit))
  return {'data':{'columns':[{'columnName':n} for n in ['current_database','server_hostname','server_port','product_version']],
                  'rows':self.rows if self.rows is not None else [['legacydb','dbhost','3306','8.0.36']]}}


def test_fixed_mysql_metadata_one_row_no_business_sql():
 t=Transport();r=probe_mysql_source_namespace(t,connection_name='legacy')
 assert t.calls==[(MYSQL_NAMESPACE_SQL,1)]
 assert r['database']=='legacydb' and r['port']==3306 and r['provider']=='mysql_compatible'
 assert r['business_rows_read']==0 and not r['database_modified']


def test_original_normalized_connection_required_before_probe():
 t=Transport()
 with pytest.raises(ValueError):probe_mysql_source_namespace(t,connection_name='other')
 assert t.calls==[]


@pytest.mark.parametrize('row',[[None,'host',3306,'8.0'],['db','host',0,'8.0'],['db','host','3306;DROP','8.0'],['db','host',3306,'unknown'],['db','',3306,'8.0']])
def test_unestablished_mysql_namespace_is_not_certified(row):
 with pytest.raises(ValueError):probe_mysql_source_namespace(Transport([row]),connection_name='legacy')


def test_extra_rows_do_not_establish_identity():
 with pytest.raises(ValueError):probe_mysql_source_namespace(Transport([['db','host',3306,'8.0']]*2),connection_name='legacy')


@pytest.mark.parametrize('changed',[
 'SELECT DATABASE() AS current_database, @@hostname AS server_hostname, @@port AS server_port, VERSION() AS product_version FROM business LIMIT 1',
 'SELECT DATABASE() AS current_database, @@hostname AS server_hostname, @@port AS server_port, VERSION() AS product_version LIMIT 2',
 'SELECT DATABASE() AS current_database, @@hostname AS server_hostname, @@port AS server_port, USER() AS product_version LIMIT 1'])
def test_compiler_drift_rejected_before_transport(monkeypatch,changed):
 import report_agent.connectors.source_mysql_metadata as module
 monkeypatch.setattr(module,'MYSQL_NAMESPACE_SQL',changed);t=Transport()
 with pytest.raises(ValueError):module.probe_mysql_source_namespace(t,connection_name='legacy')
 assert t.calls==[]


@pytest.mark.parametrize('trailing',['SELECT 2','DELETE FROM business','DROP TABLE business'])
def test_stacked_statements_rejected_before_preview(monkeypatch,trailing):
 import report_agent.connectors.source_mysql_metadata as module
 monkeypatch.setattr(module,'MYSQL_NAMESPACE_SQL',MYSQL_NAMESPACE_SQL+'; '+trailing);t=Transport()
 with pytest.raises(ValueError):module.probe_mysql_source_namespace(t,connection_name='legacy')
 assert t.calls==[]
