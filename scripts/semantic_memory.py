"""Private semantic-memory lifecycle; no model calls or enterprise database access."""
import argparse
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from report_agent.knowledge.store import KnowledgeStore
from report_agent.knowledge.repository import capture_guidance,export_repository
from report_agent.knowledge.lifecycle import capture_feedback, propose_rule, promote_rule
from report_agent.knowledge.migration import retrieve_migration_knowledge


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job',required=True,type=Path)
    args=parser.parse_args()
    job=json.loads(args.job.read_text(encoding='utf-8-sig'))
    def path(value):return (args.job.resolve().parent/value).resolve()
    store=KnowledgeStore(path(job['database']))
    action=job['action']
    if action=='export':
        result=export_repository(store,path(job['output']))
        print(json.dumps({'action':action,'output':str(path(job['output'])),**result}));return
    if action=='capture_guidance':result=capture_guidance(store,path(job['source_file']),
        report_id=job['report_id'],source_sha256=job['source_sha256'],origin=job['origin'])
    elif action=='capture':result=capture_feedback(store,path(job['resolution']))
    elif action=='propose':result=propose_rule(store,job['observation_sha256'],job['rule'])
    elif action=='promote':result=promote_rule(store,job['entry_id'],path(job['resolution']),
        reviewer=job['reviewer'],role=job['role'],proposal_sha256=job['proposal_sha256'])
    elif action=='history':result=store.history(job['entry_id'])
    elif action=='retrieve':result=retrieve_migration_knowledge({**job['context'],'database':store.path},job['report_id'])
    else:raise ValueError('Unknown semantic-memory action')
    target=path(job['output'])
    target.parent.mkdir(parents=True,exist_ok=True)
    # Outputs may contain private feedback. Never print their contents to logs.
    with target.open('x',encoding='utf8') as stream:json.dump(result,stream,ensure_ascii=False,indent=2)
    print(json.dumps({'action':action,'output':str(target),'enterprise_database_accessed':False}))


if __name__=='__main__':main()
