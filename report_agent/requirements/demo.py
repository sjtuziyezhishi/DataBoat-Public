"""Explicit synthetic demonstration with deterministic model fixtures and local SQL.

This never uses a model service or enterprise database and cannot establish a
corporate benchmark score or business acceptance.
"""
from decimal import Decimal
import json
from pathlib import Path
import sqlite3

import sqlglot
from sqlglot import exp

from report_agent.agents.codex_exec import CodexRuntimeResult
from report_agent.domain.artifacts import ModelUsage
from report_agent.evidence.index import EvidenceRecord, NormalizedEvidenceIndex
from .confirmation import ConfirmationStore
from .workflow import _write
from core.framework import run_html as run_job


class SyntheticModel:
    def invoke(self,stage,instructions,payload,schema):
        if stage=='requirements_plan':
            data={'projections':[{'field_id':'order_number','expression':'o.Code','type':'text'},
                                  {'field_id':'amount','expression':'o.Amount','type':'decimal'}],
                  'source':{'table':'dbo.Orders','alias':'o'},'joins':[],
                  'predicates':['o.Org = @org'],'group_by':[], 'order_by':[],
                  'distinct':False,'business_top':None,'pending':[]}
        else:
            data={'sql':'SELECT o.Code AS order_number, o.Amount AS amount FROM dbo.Orders AS o WHERE o.Org = @org',
                  'pending':[],'implemented_field_ids':['order_number','amount']}
        return CodexRuntimeResult(data,ModelUsage(stage,0,0,'synthetic-fixture-not-a-model'))


def build_demo(output,*,approve=False):
    output=Path(output).resolve();output.mkdir(parents=True,exist_ok=True)
    job_path=output/'job.json'
    if not job_path.exists():
        requirement={'schema_version':1,'report_id':'synthetic-orders','revision_id':'r1',
                     'title':'合成订单示范｜非企业报表','grain':'one row per order',
                     'fields':[{'id':'order_number','label':'订单号','meaning':'order code'},
                               {'id':'amount','label':'金额','meaning':'order amount'}],
                     'scope':{'organization':{'state':'confirmed','value':'DEMO'}},
                     'parameters':[{'name':'org','type':'text','default':'DEMO'}],'metrics':[]}
        _write(output/'requirement.json',requirement)
        columns=[{'name':'Code','type':'nvarchar'},{'name':'Org','type':'nvarchar'},
                 {'name':'Amount','type':'decimal(18,2)'}]
        resource={'database':'demo','schema':'dbo','table':'Orders','columns':columns,
                  'source_sha256':'a'*64,'provenance':'Explicit synthetic fixture'}
        _write(output/'runtime.json',{'source_id':'synthetic','database':'demo','resources':[resource]})
        table='schema:u9:table:dbo.Orders'
        records=[EvidenceRecord(table,'u9','Orders','订单 order', '', ('order','订单'),(),'a'*64)]
        for column in columns:
            records.append(EvidenceRecord('schema:u9:column:dbo.Orders.'+column['name'],'u9',column['name'],
                                          column['name'],table,('order','订单','amount'),(),'a'*64))
        NormalizedEvidenceIndex(1,tuple(records),{'u9':'a'*64},{}).save(output/'index.json')
        _write(job_path,{'requirement':'requirement.json','index':'index.json','runtime':'runtime.json',
                        'confirmation_db':'confirmations.sqlite','output':'runs','parameters':{'org':'DEMO'},
                        'scope_bindings':{'org':'organization'},
                        'max_rows':1000,'presentation':{'title':requirement['title'],
                        'columns':[{'name':'order_number','label':'订单号'},
                                   {'name':'amount','label':'金额','unit':'元','decimals':2}],
                        'charts':[{'kind':'bar','dimension':'order_number','metric':'amount'}]}})
    model=SyntheticModel()
    waiting=run_job(job_path,stage='prepare',client=model)
    if not approve:
        return {**waiting,'synthetic':True,'enterprise_database_accessed':False}
    candidate=json.loads(Path(waiting['candidate']).read_text(encoding='utf8'))
    store=ConfirmationStore(output/'confirmations.sqlite')
    for role in ['finance','it']:
        store.append_answer(candidate['report_id'],candidate['revision_id'],candidate['requirement_sha256'],
                            candidate['sha256'],'report-'+role,1,role,'SYSTEM_TEST_SYNTHETIC',
                            'accepted','仅用于本地合成演练，不能证明企业业务批准。',['report'],'demo-'+role)

    def fetch(sql,limit):
        # Schema/data writes are confined to a disposable local demonstration DB.
        with sqlite3.connect(':memory:') as db:
            db.execute('CREATE TABLE Orders(Code TEXT,Org TEXT,Amount TEXT)')
            db.executemany('INSERT INTO Orders VALUES(?,?,?)',[
                ('DEMO-001','DEMO','10000.00'),('DEMO-002','DEMO','2500.50'),('OTHER-ORG','OTHER','900.00')])
            db.execute('PRAGMA query_only=ON')
            tree=sqlglot.parse_one(sql,read='tsql')
            for table in tree.find_all(exp.Table):
                table.set('db',None);table.set('catalog',None)
            cursor=db.execute(tree.sql(dialect='sqlite'))
            names=[c[0] for c in cursor.description]
            rows=[dict(zip(names,row)) for row in cursor.fetchmany(limit)]
            for row in rows:row['amount']=Decimal(row['amount'])
            return rows

    result=run_job(job_path,client=model,fetch=fetch)
    return {**result,'synthetic':True,'enterprise_database_accessed':False}
