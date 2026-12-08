"""Explicit, text-only Codex provider for the pinned NVIDIA pilot.

This is not an OpenAI API proxy and does not implement embeddings or tools.
"""
import ast
import json
import os
import hashlib
from pathlib import Path
from types import SimpleNamespace
from pydantic import BaseModel
from report_agent.agents.codex_exec import CodexExecClient,CodexExecConfig


def _strict_schema(schema):
    if isinstance(schema,list):return [_strict_schema(v) for v in schema]
    if not isinstance(schema,dict):return schema
    result={k:({name:_strict_schema(value) for name,value in v.items()}
               if k in ('properties','$defs','definitions') else _strict_schema(v))
            for k,v in schema.items() if k!='default'}
    if result.get('type')=='object' and 'properties' in result:
        result['additionalProperties']=False
        result['required']=list(result['properties'])
    return result


class CodexOntologyProvider:
    model_name='codex-cli'

    def __init__(self,runtime,*,max_tokens=8192):
        if not isinstance(max_tokens,int) or isinstance(max_tokens,bool) or max_tokens<=0:
            raise ValueError('positive output acceptance token limit required')
        self.runtime=runtime
        self.max_tokens=max_tokens
        self.usage=[]

    def bind(self,**kwargs):
        if kwargs:raise ValueError('Codex ontology provider does not support bind options')
        return self

    def with_structured_output(self,schema,**kwargs):
        if kwargs or not isinstance(schema,type) or not issubclass(schema,BaseModel):
            raise ValueError('only a Pydantic output model without options is supported')
        return _Structured(self,schema)

    def _call(self,messages,schema):
        if isinstance(messages,str):messages=[SimpleNamespace(type='human',content=messages)]
        if not isinstance(messages,(list,tuple)) or not messages:
            raise ValueError('nonempty text messages required')
        payload=[]
        for message in messages:
            role=getattr(message,'type',None);content=getattr(message,'content',None)
            if role not in ('human','system','ai') or not isinstance(content,str) or not content.strip():
                raise ValueError('only nonempty human/system/ai text messages are supported')
            if getattr(message,'tool_calls',None) or getattr(message,'additional_kwargs',None):
                raise ValueError('message tool calls or extra payloads are unsupported')
            payload.append({'role':role,'content':content})
        if len(json.dumps(payload,ensure_ascii=False).encode('utf-8'))>262144:
            raise ValueError('ontology prompt exceeds 256 KiB')
        try:
            result=self.runtime.invoke('ontology-reasoning',
                'Perform the supplied ontology task using only input text. No tools, files, '
                'SQL execution, credential access or database connections. Return concise '
                f'task results within {self.max_tokens} output tokens, not private chain-of-thought.',
                {'messages':payload},_strict_schema(schema))
        except Exception as exc:
            usage=getattr(exc,'usage',None)
            self._record_usage(usage,'failed','')
            raise
        self._record_usage(result.usage,'succeeded',result.thread_id)
        if result.usage.output_tokens>self.max_tokens:
            self.usage[-1]['status']='rejected_output_limit'
            raise ValueError('Codex output exceeded acceptance token limit; incurred usage retained')
        return result.data

    def _record_usage(self,usage,status,thread_id):
        self.usage.append({'status':status,'usage_known':usage is not None,
                           'input_tokens':getattr(usage,'input_tokens',None),
                           'output_tokens':getattr(usage,'output_tokens',None),
                           'thread_id':thread_id,'requested_max_output_tokens':self.max_tokens,
                           'generation_hard_cap_supported':False,'temperature_control_supported':False})

    def invoke(self,messages,**kwargs):
        if kwargs:raise ValueError('invoke options are unsupported')
        data=self._call(messages,{'type':'object','properties':{'text':{'type':'string'}}})
        if set(data)!={'text'} or not isinstance(data['text'],str):
            raise ValueError('invalid Codex text envelope')
        return SimpleNamespace(content=data['text'])


class _Structured:
    def __init__(self,provider,schema):self.provider=provider;self.schema=schema
    def invoke(self,messages):
        return self.schema.model_validate(self.provider._call(messages,self.schema.model_json_schema()))


def codex_client_from_environment(*,model=None,temperature=0.0,max_tokens=8192):
    if temperature!=0.0:
        raise ValueError('Codex CLI cannot honor nonzero temperature overrides')
    workspace=os.environ.get('ONTOLOGY_CODEX_WORKSPACE')
    home=os.environ.get('ONTOLOGY_CODEX_HOME')
    if not workspace or not home:raise ValueError('explicit Codex workspace and home required')
    return CodexOntologyProvider(CodexExecClient(CodexExecConfig(
        workspace=Path(workspace),codex_home=Path(home),
        executable=os.environ.get('ONTOLOGY_CODEX_EXECUTABLE','codex'),
        model=model or os.environ.get('ONTOLOGY_CODEX_MODEL',''),timeout_seconds=300)),max_tokens=max_tokens)


def patch_factories(source):
    """Generate a deployment overlay; retain upstream default behavior."""
    marker='# evoquery-codex-provider-v1'
    if source.count(marker)==2:return source
    if marker in source:raise ValueError('partial Codex overlay')
    tree=ast.parse(source);lines=source.splitlines(keepends=True);insertions=[]
    for name in ('get_llm_client','get_non_reasoning_llm_client'):
        functions=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name==name]
        if len(functions)!=1:raise ValueError('upstream factory missing or ambiguous')
        fn=functions[0];body=fn.body
        offset=1 if isinstance(body[0],ast.Expr) and isinstance(body[0].value,ast.Constant) and isinstance(body[0].value.value,str) else 0
        if offset>=len(body) or not isinstance(body[offset],ast.If):
            raise ValueError('upstream factory guard shape changed')
        expected='_API_KEY' if name=='get_llm_client' else '_NON_REASONING_API_KEY'
        if ast.unparse(body[offset].test)!=f'not {expected}':
            raise ValueError('upstream API key guard shape changed')
        insertions.append(body[offset].lineno-1)
    overlay=(f'    {marker}\n'
             '    if os.environ.get("AUTO_ONTOLOGY_REASONING_PROVIDER") == "codex":\n'
             '        from report_agent.ontology.codex_provider import codex_client_from_environment\n'
             '        return codex_client_from_environment(model=model, temperature=temperature, max_tokens=max_tokens)\n\n')
    for position in sorted(insertions,reverse=True):lines.insert(position,overlay)
    result=''.join(lines);ast.parse(result)
    return result


def write_overlay(source,output):
    source=Path(source).resolve();output=Path(output).resolve()
    raw=source.read_bytes()
    if hashlib.sha256(raw).hexdigest()!='6e0f8dc0fecc80113cc94ea769fb804701fa2ecd33919c7291c72717b4e411c0':
        raise ValueError('source is not the pinned NVIDIA llm_invoke.py')
    if output==source or output.exists():raise ValueError('overlay must be a new separate file')
    patched=patch_factories(raw.decode('utf-8'))
    output.parent.mkdir(parents=True,exist_ok=True)
    with output.open('x',encoding='utf-8',newline='\n') as stream:stream.write(patched)
    return {'original_sha256':hashlib.sha256(raw).hexdigest(),
            'overlay_sha256':hashlib.sha256(patched.encode()).hexdigest()}
