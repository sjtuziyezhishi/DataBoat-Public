import tempfile
import unittest
from pathlib import Path

from report_agent.ingestion.cpt_dependencies import audit_cpt_dependencies


class CPTDependencyTests(unittest.TestCase):
    def audit(self, xml):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "report.cpt"
            source.write_text(xml, encoding="utf-8")
            return audit_cpt_dependencies(source)

    def test_explicit_field_bindings_keep_page_scope_without_query_leakage(self):
        result = self.audit('''<WorkBook><TableDataMap><TableData name="main"><Query>SELECT private FROM T</Query><Attributes dsName="secret" columnName="hidden"/></TableData></TableDataMap><Report name="Page A"><Attributes dsName="main" columnName="Amount"/></Report><ReportParameterAttr><Attributes dsName="main" columnName="code"/></ReportParameterAttr><Report name="Page B"><Attributes dsName="missing" columnName="value"/></Report></WorkBook>''')
        self.assertEqual(result['field_references'], [
            {'name':'main','column_name':'Amount','scope':'sheet','sheet_name':'Page A','resolution':'resolved'},
            {'name':'main','column_name':'code','scope':'parameters','sheet_name':'','resolution':'resolved'},
            {'name':'missing','column_name':'value','scope':'sheet','sheet_name':'Page B','resolution':'missing'},
        ])
        self.assertNotIn('private', str(result))
        self.assertNotIn('hidden', str(result))

    def test_definitions_and_named_references_are_separate(self):
        result = self.audit("""<WorkBook><TableDataMap>
          <TableData name="main" class="com.fr.data.impl.DBTableData"><Query>SELECT secret FROM T</Query></TableData>
          <TableData name="choices" class="com.fr.data.impl.MemTableData"/>
          </TableDataMap><Report name="Page A"><Attributes dsName="main" columnName="total"/>
          <OneValueCDDefinition><TableData class="com.fr.data.impl.NameTableData"><Name>choices</Name></TableData></OneValueCDDefinition>
          </Report></WorkBook>""")
        self.assertEqual(result["definition_count"], 2)
        self.assertEqual(result["sql_definition_count"], 1)
        self.assertEqual(result["named_reference_count"], 1)
        self.assertEqual(result["definitions"][0]["direct_sheet_names"], ["Page A"])
        self.assertEqual(result["definitions"][1]["direct_sheet_names"], ["Page A"])
        self.assertNotIn("SELECT secret", str(result))
        self.assertNotIn("not_referenced", str(result))

    def test_parameter_references_and_unresolved_names_are_explicit(self):
        result = self.audit("""<WorkBook><TableDataMap><TableData name="main"><Query>SELECT 1</Query></TableData></TableDataMap>
          <ReportParameterAttr><TableDataDictAttr><TableData class="com.fr.data.impl.NameTableData"><Name>missing</Name></TableData></TableDataDictAttr></ReportParameterAttr>
          </WorkBook>""")
        self.assertEqual(result["unresolved_reference_names"], ["missing"])
        self.assertEqual(result["references"][0]["scope"], "parameters")

    def test_definition_ids_keep_legacy_ordinals_despite_nested_references(self):
        result = self.audit('<WorkBook><TableDataMap><TableData name="main"><Query>SELECT 1</Query></TableData><TableData name="wrapper"><TableData class="com.fr.data.impl.NameTableData"><Name>main</Name></TableData></TableData><TableData name="last"><Query>SELECT 2</Query></TableData></TableDataMap></WorkBook>')
        self.assertEqual([item["legacy_dataset_id"] for item in result["definitions"]], ["dataset-001", "dataset-002", "dataset-004"])

    def test_no_direct_reference_does_not_mean_unused(self):
        result = self.audit('<WorkBook><TableDataMap><TableData name="main"><Query>SELECT 1</Query></TableData></TableDataMap><Report name="A"><Formula>custom_lookup()</Formula></Report></WorkBook>')
        self.assertEqual(result["definitions"][0]["direct_reference_count"], 0)
        self.assertEqual(result["definitions"][0]["usage_status"], "no_structured_reference_observed")
        self.assertIn("formula", result["limitations"].lower())

    def test_duplicate_definition_names_are_not_silently_resolved(self):
        result = self.audit('<WorkBook><TableDataMap><TableData name="x"/><TableData name="x"/></TableDataMap><Report name="A"><Attributes dsName="x"/></Report></WorkBook>')
        self.assertEqual(result["duplicate_definition_names"], ["x"])
        self.assertEqual(result["references"][0]["resolution"], "ambiguous")

    def test_template_business_notes_are_kept_without_sql_or_formula_execution(self):
        result=self.audit('''<WorkBook><TableDataMap><TableData name="forecast"><Query>SELECT private FROM T</Query></TableData></TableDataMap>
          <Report name="Forecast"><Attributes dsName="forecast"/><CellElement><O>按货款到期日按月汇总尚欠金额</O></CellElement>
          <CellElement><O>=EXECUTE_SOMETHING()</O></CellElement></Report></WorkBook>''')
        self.assertEqual(result['template_literals']['Forecast'],['按货款到期日按月汇总尚欠金额'])
        self.assertNotIn('SELECT private',str(result))


if __name__ == "__main__":
    unittest.main()
