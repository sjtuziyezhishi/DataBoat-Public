import tempfile,unittest,json
from pathlib import Path
from report_agent.review.archive import archive_records, sync_sources
class ArchiveTests(unittest.TestCase):
 def test_sync_preserves_source_database_and_question_versions(self):
  import sqlite3,hashlib
  from contextlib import closing
  with tempfile.TemporaryDirectory() as d:
   root=Path(d);db=root/'source.sqlite';site=root/'site';site.mkdir();(site/'review-questions.json').write_text('{"candidate":{"q1":"revision"}}')
   with closing(sqlite3.connect(db)) as c:
    c.execute('CREATE TABLE reviews(id INTEGER PRIMARY KEY,payload TEXT)');c.execute('INSERT INTO reviews VALUES(1,?)',('{"notes":"原文"}',));c.commit()
   before=hashlib.sha256(db.read_bytes()).hexdigest();sources=[{'source_id':'source-1','report_id':'report-1','report_name':'库存','database':str(db),'site':str(site)}]
   first=sync_sources(root/'archive',sources);second=sync_sources(root/'archive',sources)
   self.assertEqual(sum(x['added'] for x in first),1);self.assertEqual(sum(x['added'] for x in second),0)
   self.assertEqual(before,hashlib.sha256(db.read_bytes()).hexdigest());self.assertEqual(len(list((root/'archive').rglob('versions/*.json'))),1)

 def test_reimport_is_idempotent_and_preserves_original_payload(self):
  with tempfile.TemporaryDirectory() as d:
   row={'id':7,'candidate':'v1','cpt_sha256':'a'*64,'created_at':'2026-11-03','payload':'{"notes":"原始答复", "audience":"finance"}'}
   args=(Path(d),'report-1','库存报表','source-1','reviews',[row])
   first=archive_records(*args);second=archive_records(*args)
   self.assertEqual(first['added'],1);self.assertEqual(second['added'],0)
   files=list(Path(d).rglob('records/*.json'));self.assertEqual(len(files),1)
   self.assertEqual(json.loads(files[0].read_text(encoding='utf8'))['original'],row)
 def test_conflicting_source_record_is_not_overwritten(self):
  with tempfile.TemporaryDirectory() as d:
   row={'id':1,'payload':'old'};args=(Path(d),'report-1','库存报表','source-1','reviews')
   archive_records(*args,[row])
   with self.assertRaises(ValueError):archive_records(*args,[{'id':1,'payload':'new'}])
   self.assertEqual(json.loads(next(Path(d).rglob('records/*.json')).read_text(encoding='utf8'))['original'],row)
