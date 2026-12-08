from report_agent.reporting.business_scope import inspect_business_scope


def test_disabled_cache_is_not_a_business_dependency():
    raw = b'''<WorkBook><TableDataMap><TableData name="unused"><Query>SELECT x FROM t</Query></TableData></TableDataMap>
    <Report name="sheet"><ColumnWidth defaultValue="10">10,0</ColumnWidth>
    <C c="0" r="0"><O t="DSColumn"><Attributes dsName="main" columnName="amount"/></O></C>
    <C c="1" r="0"><O t="DSColumn"><Attributes dsName="main" columnName="legacy"/></O></C>
    </Report><StrategyConfigs><StrategyConfig dsName="unused" enabled="false" activeInitiation="false"/></StrategyConfigs></WorkBook>'''
    scope = inspect_business_scope(raw)
    assert scope['fields'] == {'main': ['amount', 'legacy']}
    assert scope['visible_fields'] == {'main': ['amount']}
    assert scope['inactive_cache_datasets'] == ['unused']
    assert scope['hidden_bindings'][0]['field'] == 'legacy'
    assert scope['business_equivalence_verified'] is False


def test_lookup_condition_key_is_required_even_when_not_displayed():
    raw = b'''<WorkBook><Report name="sheet"><C c="0" r="0"><O t="DSColumn">
      <Attributes dsName="lookup" columnName="quantity"/>
      <Condition><CNAME>item</CNAME><SimpleDSColumn dsName="main" columnName="item"/></Condition>
    </O></C></Report></WorkBook>'''
    scope = inspect_business_scope(raw)
    assert scope['fields'] == {'lookup': ['item', 'quantity'], 'main': ['item']}
    assert any(x['kind'] == 'lookup_key' for x in scope['bindings'])


def test_visible_formula_references_rescue_hidden_data_and_unknowns_are_explicit():
    raw = b'''<WorkBook><Report name="sheet"><ColumnWidth defaultValue="10">10,0</ColumnWidth>
    <C c="0" r="0"><O t="F">=B1</O></C>
    <C c="1" r="0"><O t="DSColumn"><Attributes dsName="main" columnName="amount"/></O></C>
    </Report></WorkBook>'''
    scope = inspect_business_scope(raw)
    assert scope['fields'] == {'main': ['amount']}
    assert scope['hidden_bindings'][0]['referenced_by_formula'] is True
    dynamic = raw.replace(b'=B1', b'=INDIRECT("B" &amp; ROW())')
    result = inspect_business_scope(dynamic)
    assert result['fields'] == {'main': ['amount']}
    assert 'dynamic_cell_reference' in result['unresolved']


def test_active_cache_is_retained_and_query_text_does_not_count_as_formula():
    raw = b'''<WorkBook><TableDataMap><TableData name="main"><Query>SELECT INDIRECT FROM t</Query></TableData></TableDataMap>
    <StrategyConfig dsName="cached" enabled="true" activeInitiation="true"/></WorkBook>'''
    result = inspect_business_scope(raw)
    assert result['active_cache_datasets'] == ['cached']
    assert result['unresolved'] == []


def test_hidden_lookup_is_retained_until_dependency_review():
    raw = b'''<WorkBook><Report name="sheet"><ColumnWidth defaultValue="10">0</ColumnWidth>
    <C c="0" r="0"><O t="DSColumn"><Attributes dsName="lookup" columnName="quantity"/>
      <Condition><CNAME>item</CNAME><SimpleDSColumn dsName="main" columnName="item"/></Condition>
    </O></C></Report></WorkBook>'''
    scope = inspect_business_scope(raw)
    assert scope['fields'] == {'lookup': ['item', 'quantity'], 'main': ['item']}
    assert scope['visible_fields'] == {}


def test_native_finereport_xmlable_formula_references_hidden_cells():
    raw = b'''<WorkBook><Report name="sheet"><ColumnWidth defaultValue="10">10,0</ColumnWidth>
    <C c="0" r="0"><O t="XMLable" class="com.fr.base.Formula"><Attributes>=B1</Attributes></O></C>
    <C c="1" r="0"><O t="DSColumn"><Attributes dsName="main" columnName="amount"/></O></C>
    </Report></WorkBook>'''
    result = inspect_business_scope(raw)
    assert result['hidden_bindings'][0]['referenced_by_formula'] is True
