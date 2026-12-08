import unittest
from report_agent.ingestion.finereport_xml import parse_finereport_xml
from report_agent.reporting.original_migration import build_original_migration, build_staged_original_migration


class FineReportCodecTests(unittest.TestCase):
    def test_versioned_codec_only_decodes_cdata(self):
        for version, raw, expected in [('20211223','[x]A','[x]'),('20091127',']]A',']]'),
                                       ('20091126',']]A',']]'),('20091126','[x]A','[x]A')]:
            root=parse_finereport_xml(f'<WorkBook xmlVersion="{version}"><Query><![CDATA[{raw}]]></Query><Plain>{raw}</Plain></WorkBook>'.encode())
            self.assertEqual(root.findtext('Query'),expected)
            self.assertEqual(root.findtext('Plain'),raw)

    def test_roundtrip_preserves_literal_escape_and_pending_query(self):
        raw=b'<WorkBook xmlVersion="20211223"><TableDataMap><TableData name="v"><Connection class="com.fr.data.impl.NameDatabaseConnection"><DatabaseName>OLD</DatabaseName></Connection><Query><![CDATA[SELECT [x]A FROM [dbo]A.[t]A]]></Query></TableData></TableDataMap></WorkBook>'
        sql="SELECT [x] FROM [dbo].[t] WHERE [x]=N'keep]A'"
        candidate=build_original_migration(raw,{'v':sql},{'v':'READONLY'})
        self.assertEqual(parse_finereport_xml(candidate).findtext('./TableDataMap/TableData/Query'),sql)
        staged=build_staged_original_migration(raw,{}, {}, ['v'])
        self.assertEqual(parse_finereport_xml(staged).findtext('./TableDataMap/TableData/Query'),'SELECT [x] FROM [dbo].[t]')

    def test_dtd_and_invalid_versions_are_rejected(self):
        for raw in [b'<!DOCTYPE r><r/>',b'<WorkBook xmlVersion="oops"/>']:
            with self.assertRaises(ValueError):parse_finereport_xml(raw)

    def test_real_parameter_name_shape_is_supported(self):
        import tempfile
        from pathlib import Path
        from report_agent.ingestion.cpt import parse_cpt
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'r.cpt'
            p.write_text('<WorkBook><TableDataMap><TableData name="d"><Parameters><Parameter><Attributes name="business"/><O>old</O></Parameter></Parameters><Query>SELECT 1 AS n</Query></TableData></TableDataMap></WorkBook>')
            self.assertEqual(parse_cpt(p).datasets[0].parameters,('business',))
