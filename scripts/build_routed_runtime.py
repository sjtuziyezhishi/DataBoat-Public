"""Build a new private evaluator runtime; never execute SQL or overwrite input."""
import argparse,json,sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from report_agent.connectors.routed_runtime import build_routed_runtime,publish_runtime,load_runtime_for_relocation


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--job',type=Path,required=True)
    p.add_argument('--output',type=Path,required=True);a=p.parse_args()
    if a.output.exists():raise ValueError('Choose a new runtime output path')
    job=json.loads(a.job.read_text(encoding='utf-8-sig'))
    path=lambda value:(a.job.parent/value).resolve()
    base=load_runtime_for_relocation(path(job['runtime_file']))
    result=build_routed_runtime(base,native_capture_file=path(job['native_capture_file']),
        linked_capture_file=path(job['linked_capture_file']),server=job['server'],tables=job['tables'])
    publish_runtime(a.output,result)
    print(json.dumps({'registered_remote_resources':len(result['remote_resource_routes']),
                      'sql_executed':False,'database_modified':False}))


if __name__=='__main__':main()
