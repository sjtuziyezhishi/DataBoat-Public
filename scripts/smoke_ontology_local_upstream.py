"""Exercise real upstream embed/rerank entry points with pinned offline ONNX.

No database is contacted; the VDB constructor is inspected before any IO.
"""
import argparse,json,os,shutil,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from report_agent.ontology.local_models import EMBED_MODEL,RERANK_MODEL
from report_agent.ontology.local_model_overlay import write_local_overlays


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--upstream',required=True,type=Path)
    parser.add_argument('--output',required=True,type=Path)
    args=parser.parse_args();output=args.output.resolve();upstream=args.upstream.resolve()
    if output.exists() or not output.is_relative_to((ROOT/'data/enterprise-local').resolve()) or output.is_relative_to(upstream):
        parser.error('new isolated output under ignored enterprise-local required')
    output.mkdir(parents=True);receipt={'status':'incomplete','enterprise_database_accessed':False,
                                     'upstream_end_to_end_passed':False}
    try:
        overlay=output/'overlay';receipt['source_bindings']=write_local_overlays(upstream,overlay)
        runtime=output/'runtime'
        shutil.copytree(upstream/'auto_ontology',runtime/'auto_ontology',ignore=shutil.ignore_patterns('__pycache__'))
        for name in receipt['source_bindings']:
            shutil.copyfile(overlay/name,runtime/'auto_ontology'/name)
        sys.path.insert(0,str(runtime));os.environ['AUTO_ONTOLOGY_LOCAL_MODELS']='onnx'
        from auto_ontology.utils.embedding import embed_texts,EmbedParams
        from auto_ontology.utils.rerank import rerank_hits
        from auto_ontology.vdb.postgres import PostgresVDB
        # This class constructor is lazy: no _get_engine/_get_store or queries.
        vdb=PostgresVDB(connection_string='postgresql://synthetic@127.0.0.1/unused')
        if vdb.vector_size!=384:raise ValueError('dimension overlay inactive')
        texts=['customer outstanding invoices','accounts receivable balance owed by customers',
               'weather forecast and temperature',' ']
        vectors=embed_texts(texts,EmbedParams(model_name=EMBED_MODEL,embed_invoke_url='unused-local-only'), 'passage')
        if len(vectors)!=4 or vectors[3] is not None or any(len(v)!=384 for v in vectors[:3]):
            raise ValueError('embedding contract mismatch')
        similarity=lambda a,b:sum(x*y for x,y in zip(a,b))
        relevant=similarity(vectors[0],vectors[1]);irrelevant=similarity(vectors[0],vectors[2])
        hits=rerank_hits(texts[0],[{'id':'irrelevant','text':texts[2]},{'id':'relevant','text':texts[1]}],
                         rerank_invoke_url='unused-local/rerank',model_name=RERANK_MODEL)
        if relevant<=irrelevant or hits[0]['id']!='relevant':raise ValueError('synthetic ranking check failed')
        receipt.update(status='genuine_upstream_local_models_smoke',dimension=384,blank_slot_preserved=True,
                       relevant_similarity=relevant,irrelevant_similarity=irrelevant,
                       ranked_ids=[h['id'] for h in hits],scores=[h['_rerank_score'] for h in hits],
                       database_connection_attempted=False)
        code=0
    except Exception as exc:
        receipt['error_type']=type(exc).__name__
        if isinstance(exc,ModuleNotFoundError):receipt['missing_module']=exc.name
        code=2
    with (output/'receipt.json').open('x',encoding='utf-8') as stream:json.dump(receipt,stream,indent=2)
    print(json.dumps(receipt));return code


if __name__=='__main__':raise SystemExit(main())
