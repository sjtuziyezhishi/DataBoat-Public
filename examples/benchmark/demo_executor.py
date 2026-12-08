"""Synthetic protocol fixture ONLY. Never use this adapter for enterprise scores."""
import argparse,json,hashlib
from pathlib import Path
from xml.etree import ElementTree as ET

if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--request',required=True,type=Path);p.add_argument('--output',required=True,type=Path);a=p.parse_args()
 job=json.loads(a.request.read_text());raw=Path(job['cpt']).read_bytes()
 assert job['context']['target_id']=='SYNTHETIC_ONLY'
 assert hashlib.sha256(raw).hexdigest()==job['cpt_sha256']
 sql=ET.fromstring(raw).findtext('.//Query')
 # Two explicitly enumerated equivalent fixtures, not an SQL engine.
 assert sql in ['SELECT 1 AS n','WITH x AS (SELECT 1 AS n) SELECT n FROM x']
 result={'cpt_sha256':job['cpt_sha256'],'context':job['context'],'complete':True,'truncated':False,
         'views':{'detail':{'columns':[{'name':'n','type':'integer'}],'rows':[[1]]}},'synthetic_only':True}
 a.output.write_text(json.dumps(result))
