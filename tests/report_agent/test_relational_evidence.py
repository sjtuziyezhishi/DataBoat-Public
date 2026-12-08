import pytest
from report_agent.portal.relations import extract_relations,connect_tables

def test_view_relationships_come_from_scoped_equalities_not_same_names():
 rows=[{'object_name':'ExistingView','definition':'CREATE VIEW dbo.ExistingView AS SELECT p.DocNo,o.Code AS orgCode FROM dbo.Purchase p JOIN dbo.Line l ON l.Purchase=p.ID LEFT JOIN dbo.Warehouse w ON w.ID=l.Wh JOIN dbo.Organization o ON o.ID=p.Org'}]
 facts=extract_relations(rows)
 assert any(e['left_table']=='dbo.Line' and e['right_table']=='dbo.Purchase' for e in facts['edges'])
 connected=connect_tables(['dbo.Purchase','dbo.Warehouse'],facts['edges'])
 assert set(connected)=={'dbo.Purchase','dbo.Line','dbo.Warehouse'}
 assert 'dbo.Organization' not in connected
 assert connect_tables(['dbo.Purchase','dbo.Unknown'],facts['edges']) is None

def test_procedure_body_is_parsed_as_evidence_without_executing_writes():
 rows=[{'object_name':'Loader','definition':'CREATE PROCEDURE dbo.Loader AS BEGIN SET NOCOUNT ON; TRUNCATE TABLE dbo.[Output]; WITH x AS (SELECT l.ID,c.Price FROM dbo.Issue l JOIN dbo.Cost c ON c.Line=l.ID WHERE c.IsMain=1) INSERT dbo.[Output] SELECT ID FROM x; END'}]
 facts=extract_relations(rows)
 assert any({e['left_table'],e['right_table']}=={'dbo.Issue','dbo.Cost'} for e in facts['edges'])
 assert not any('Output' in e['left_table'] or 'Output' in e['right_table'] for e in facts['edges'])

def test_key_relationship_path_precedes_shorter_document_number_shortcut():
 def edge(a,ac,b,bc):return dict(left_table=a,left_column=ac,right_table=b,right_column=bc)
 edges=[edge('Header','ID','Line','Header'),edge('Line','ID','Ship','Line'),edge('Ship','Wh','Warehouse','ID'),
        edge('Header','DocNo','Pick','MoNo'),edge('Pick','Wh','Warehouse','ID')]
 assert set(connect_tables(['Header','Warehouse'],edges))=={'Header','Line','Ship','Warehouse'}
