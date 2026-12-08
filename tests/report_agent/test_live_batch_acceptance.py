import importlib.util
import json
from pathlib import Path

source=Path(__file__).resolve().parents[2]/'scripts/verify_excel_portal_batch.py'
spec=importlib.util.spec_from_file_location('excel_batch',source);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)


def test_batch_keeps_failure_continues_and_refuses_html_only_success(tmp_path):
    jobs=[]
    for n in range(3):
        file=tmp_path/(str(n)+'.json');file.write_text(json.dumps({'run_id':str(n),'receipt':str(tmp_path/(str(n)+'-receipt.json'))}));jobs.append(str(file))
    called=[]
    def run(job):
        called.append(job['run_id'])
        if job['run_id']=='0':raise TimeoutError('transient')
        return {'acceptance':'html_delivery_only' if job['run_id']=='1' else 'real_data_verified','retrieval':None if job['run_id']=='1' else {'row_count':20},'task_id':'t'}
    receipt=tmp_path/'batch.json';r=module.run_batch({'jobs':jobs,'receipt':str(receipt)},run)
    assert called==['0','1','2'] and r['state']=='incomplete' and r['passed']==1
    assert [x['state'] for x in json.loads(receipt.read_text())['cases']]==['failed','failed','passed']
