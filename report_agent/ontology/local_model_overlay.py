"""Explicit overlays for the pinned local-model deployment copy only."""
import ast,hashlib,re
from pathlib import Path

PINS={'utils/embedding.py':'8f1a79c6e879797a0b04a39df8f6713ee75ca23d55dca4ee77ea7b955c24c2e2',
      'utils/rerank.py':'bb9bb56b10a1df2e09956b0374153cbffde764716826c590210e1feb076ad02f',
      'vdb/postgres.py':'3c9fde82337b5a0cfd5822157419978200b9c0bcd5c9a10ee23c8f9b2a9bfbcd',
      'semantic/embed.py':'a78ca35a7eac29602c1b6a36dff546326920849c82b9aab5323b16a02f2a126f',
      'semantic/semantic_fk.py':'16a9a935b8e6db5664a1179f05ff5abd0b420a5e7c264063602b6eadeface41b'}


def _insert(source,name,statement):
    source=source.replace('\r\n','\n')
    marker='# evoquery-local-onnx-v1'
    if marker in source:raise ValueError('overlay already applied')
    functions=[node for node in ast.parse(source).body if isinstance(node,ast.FunctionDef) and node.name==name]
    if len(functions)!=1:raise ValueError('upstream function missing or ambiguous')
    body=functions[0].body
    offset=1 if isinstance(body[0],ast.Expr) and isinstance(body[0].value,ast.Constant) and isinstance(body[0].value.value,str) else 0
    lines=source.splitlines(keepends=True)
    lines.insert(body[offset].lineno-1,f'    {marker}\n    if __import__("os").environ.get("AUTO_ONTOLOGY_LOCAL_MODELS") == "onnx":\n'
                 '        from report_agent.ontology import local_models\n'
                 f'        return local_models.{statement}\n')
    result=''.join(lines);ast.parse(result);return result


def patch_embedding(source):return _insert(source,'embed_texts','local_embed_texts(texts, params, input_type)')
def patch_rerank(source):return _insert(source,'_scores','local_rerank_scores(query, documents, model_name=model_name)')


def _patch_optional_remote_key(source,function_name,key_name,marker):
    source=source.replace('\r\n','\n')
    tree=ast.parse(source)
    functions=[node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name==function_name]
    if len(functions)!=1:raise ValueError('semantic embedder source shape changed')
    guards=[node for node in ast.walk(functions[0]) if isinstance(node,ast.If) and ast.unparse(node.test)=='not '+key_name]
    if len(guards)!=1 or marker in source:raise ValueError('semantic key guard changed')
    lines=source.splitlines(keepends=True);guard=guards[0]
    if lines[guard.lineno-1].strip()!=f'if not {key_name}:':raise ValueError('semantic key guard layout changed')
    lines[guard.lineno-1]=f'    {marker}\n    if not {key_name} and __import__("os").environ.get("AUTO_ONTOLOGY_LOCAL_MODELS") != "onnx":\n'
    result=''.join(lines);ast.parse(result);return result


def patch_semantic_embedder(source):
    return _patch_optional_remote_key(source,'build_semantic_embedder','api_key','# evoquery-local-semantic-v1')


def patch_semantic_fk(source):
    return _patch_optional_remote_key(source,'_build_retriever','_NVIDIA_API_KEY','# evoquery-local-semantic-fk-v1')


def patch_vector_dimension(source):
    source=source.replace('\r\n','\n')
    pattern=r'(?m)^([ \t]*)self\.vector_size: Optional\[int\] = kwargs\.get\("vector_size", 2048\)$'
    matches=list(re.finditer(pattern,source))
    if len(matches)!=1 or '# evoquery-local-dimension-v1' in source:raise ValueError('dimension source shape changed')
    match=matches[0];indent=match.group(1)
    return source[:match.end()]+f'\n{indent}# evoquery-local-dimension-v1\n{indent}if os.environ.get("AUTO_ONTOLOGY_LOCAL_MODELS") == "onnx":\n{indent}    from report_agent.ontology.local_models import local_vector_dimension\n{indent}    self.vector_size = local_vector_dimension(kwargs)'+source[match.end():]


def write_local_overlays(upstream,output):
    upstream=Path(upstream).resolve();output=Path(output).resolve()
    if output.exists() or output.is_relative_to(upstream):raise ValueError('new separate overlay directory required')
    patches={'utils/embedding.py':patch_embedding,'utils/rerank.py':patch_rerank,'vdb/postgres.py':patch_vector_dimension,'semantic/embed.py':patch_semantic_embedder,'semantic/semantic_fk.py':patch_semantic_fk}
    results={};receipt={}
    for name,patch in patches.items():
        raw=(upstream/'auto_ontology'/name).read_bytes()
        if hashlib.sha256(raw).hexdigest()!=PINS[name]:raise ValueError('unrecognized pinned source')
        results[name]=patch(raw.decode('utf-8'));compile(results[name],name,'exec')
        receipt[name]={'source_sha256':PINS[name],'overlay_sha256':hashlib.sha256(results[name].encode()).hexdigest()}
    output.mkdir(parents=True)
    for name,source in results.items():
        path=output/name;path.parent.mkdir(parents=True,exist_ok=True)
        with path.open('x',encoding='utf-8',newline='\n') as stream:stream.write(source)
    return receipt
