import hashlib,json
import pytest
from report_agent.migration.source_metadata_contract import derive_source_contracts


def receipt():
    r={'state':'measured','complete':True,'database':'legacy','schema':'dbo','server':'ERP-TW',
       'tables':['Inventory'],'rows':[{'TABLE_NAME':'Inventory','COLUMN_NAME':n,'DATA_TYPE':'nvarchar','ORDINAL_POSITION':i}
          for i,n in enumerate(['cInvCode','cInvName'],1)]}
    r['capture_sha256']=hashlib.sha256(json.dumps(r,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()
    return r


def raw(sql):
    return ('<WorkBook><TableDataMap><TableData name="ds"><Connection><DatabaseName>erp-tw</DatabaseName></Connection><Query>'+sql+'</Query></TableData></TableDataMap></WorkBook>').encode()


def derive(sql,r=None):
    return derive_source_contracts(raw(sql),{'ds':{'receipt':r or receipt(),'connection_name':'erp-tw',
        'server':'ERP-TW','database':'legacy'}})


def test_star_contract_uses_captured_order_and_exact_source_fingerprints():
    source=raw('SELECT i.* FROM dbo.Inventory i')
    result=derive('SELECT i.* FROM dbo.Inventory i')[0]
    assert result['columns']==['cInvCode','cInvName']
    assert result['source_cpt_sha256']==hashlib.sha256(source).hexdigest()
    assert result['verified'] is True
    assert derive('SELECT cInvCode AS chosen FROM dbo.Inventory')[0]['columns']==['chosen']


@pytest.mark.parametrize('sql',['SELECT * FROM dbo.Other','SELECT bad FROM dbo.Inventory',
    'SELECT * INTO dbo.newtable FROM dbo.Inventory','DELETE FROM dbo.Inventory',
    'SELECT * FROM dbo.Inventory; SELECT 1','SELECT 1 FROM dbo.Inventory',
    'SELECT @x FROM dbo.Inventory','SELECT * FROM (SELECT 1 FROM dbo.Inventory) x'])
def test_unknown_or_mutating_source_has_no_verified_contract(sql):
    with pytest.raises(ValueError):derive(sql)


def test_tampered_or_wrong_connection_capture_is_not_verified():
    r=receipt();r['rows'][0]['COLUMN_NAME']='invented'
    with pytest.raises(ValueError):derive('SELECT * FROM dbo.Inventory',r)
    with pytest.raises(ValueError):derive_source_contracts(raw('SELECT * FROM dbo.Inventory'),
        {'ds':{'receipt':receipt(),'connection_name':'other','server':'ERP-TW','database':'legacy'}})
