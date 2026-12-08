import sqlite3
import pytest
import sqlglot
from sqlglot import exp
from report_agent.migration.identity import label_missing_identity

SQL='SELECT legacy AS customer, currency, SUM(amount) AS balance FROM records GROUP BY legacy,currency ORDER BY currency'

def run(sql):
    db=sqlite3.connect(':memory:')
    db.execute('CREATE TABLE records(legacy TEXT,native TEXT,currency TEXT,amount INT)')
    db.executemany('INSERT INTO records VALUES(?,?,?,?)',[('', 'A','USD',10),('', 'B','USD',20),('known','C','USD',30),('known','C','USD',40)])
    # SQLite strings are Unicode but do not accept SQL Server's N prefix.
    tree=sqlglot.parse_one(sql,read='tsql').transform(lambda x:exp.Literal.string(x.this) if isinstance(x,exp.National) else x)
    try:return db.execute(tree.sql(dialect='sqlite')).fetchall()
    finally:db.close()

def test_blank_legacy_customers_do_not_merge_and_balances_are_preserved():
    fixed=label_missing_identity(SQL,output_name='customer',legacy_column='legacy',native_column='native',prefix='[native pending] ')
    before=run(SQL);after=run(fixed)
    assert len(before)==2 and len(after)==3
    assert set(after)=={('[native pending] A','USD',10),('[native pending] B','USD',20),('known','USD',70)}
    assert sum(x[2] for x in before)==sum(x[2] for x in after)==100

def test_prefix_is_literal_and_does_not_change_query_structure():
    prefix="native'; DELETE FROM records; -- "
    fixed=label_missing_identity(SQL,output_name='customer',legacy_column='legacy',native_column='native',prefix=prefix)
    assert any(row[0]==prefix+'A' for row in run(fixed))

def test_qualified_columns_and_unicode_label_preserve_group_identity():
    sql=SQL.replace('legacy','r.legacy').replace('FROM records','FROM records AS r')
    fixed=label_missing_identity(sql,output_name='customer',legacy_column='r.legacy',native_column='r.native',prefix='[待映射] ')
    assert ('[待映射] A','USD',10) in run(fixed)
    assert ('known','USD',70) in run(fixed)

def test_unknown_native_is_not_fabricated_and_known_spacing_is_preserved():
    sql="SELECT legacy AS customer, SUM(amount) AS balance FROM (SELECT ' ' AS legacy, NULL AS native, 1 AS amount UNION ALL SELECT ' known ' AS legacy, 'A' AS native, 2 AS amount) AS records GROUP BY legacy"
    fixed=label_missing_identity(sql,output_name='customer',legacy_column='legacy',native_column='native',prefix='[pending] ')
    tree=sqlglot.parse_one(fixed,read='tsql').transform(lambda x:exp.Literal.string(x.this) if isinstance(x,exp.National) else x)
    db=sqlite3.connect(':memory:')
    try:assert set(db.execute(tree.sql(dialect='sqlite')).fetchall())=={(None,1),(' known ',2)}
    finally:db.close()

@pytest.mark.parametrize('sql',[SQL.replace('legacy AS customer','native AS customer'),SQL.replace('GROUP BY legacy,currency','GROUP BY currency'),SQL+'; DELETE FROM records'])
def test_wrong_projection_group_or_extra_statement_is_rejected(sql):
    with pytest.raises(ValueError):label_missing_identity(sql,output_name='customer',legacy_column='legacy',native_column='native',prefix='native:')
