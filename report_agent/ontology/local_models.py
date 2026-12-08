"""Pinned, offline CPU inference. No network or database access is implemented."""
import hashlib
import math
import os
from pathlib import Path
import threading

EMBED_MODEL='sentence-transformers/all-MiniLM-L6-v2'
RERANK_MODEL='cross-encoder/ms-marco-MiniLM-L6-v2'
MODELS={
    EMBED_MODEL:('1110a243fdf4706b3f48f1d95db1a4f5529b4d41',
        '6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452',
        'be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037'),
    RERANK_MODEL:('233902d25c440f23af6f7d6e94d2946bac0bee0a',
        '5d3e70fd0c9ff14b9b5169a51e957b7a9c74897afd0a35ce4bd318150c1d4d4a',
        'd241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66')}
_LOCK=threading.RLock()
_RUNTIMES={}


def embedding_windows(encoded):
    """Cover every unpadded single-sequence token; never truncate the source."""
    if not (len(encoded.ids)==len(encoded.attention_mask)==len(encoded.special_tokens_mask)):
        raise ValueError('invalid tokenization shape')
    active=[(token,special) for token,mask,special in zip(encoded.ids,encoded.attention_mask,encoded.special_tokens_mask) if mask]
    if len(active)<2 or active[0][1]!=1 or active[-1][1]!=1 or any(special for _,special in active[1:-1]):
        raise ValueError('unexpected single-sequence special tokens')
    content=[token for token,_ in active[1:-1]]
    pieces=[content[start:start+254] for start in range(0,len(content),254)] or [[]]
    return ([[active[0][0],*piece,active[-1][0]] for piece in pieces],
            [max(1,len(piece)) for piece in pieces])


def masked_mean(hidden,mask):
    import numpy as np
    hidden=np.asarray(hidden);mask=np.asarray(mask)
    if hidden.ndim!=3 or mask.shape!=hidden.shape[:2] or not np.isfinite(hidden).all():
        raise ValueError('invalid embedding tensor')
    if not np.isin(mask,[0,1]).all() or not (mask.sum(axis=1)>0).all():
        raise ValueError('invalid attention mask')
    vectors=(hidden*mask[:,:,None]).sum(axis=1)/mask.sum(axis=1,keepdims=True)
    norms=np.linalg.norm(vectors,axis=1,keepdims=True)
    if not np.isfinite(norms).all() or not (norms>0).all():raise ValueError('invalid embedding norm')
    return vectors/norms


def _texts(values,*,allow_blank):
    if not isinstance(values,list) or len(values)>1024:raise ValueError('text list exceeds bounded request')
    if any(not isinstance(v,str) or len(v.encode('utf-8'))>16384 for v in values):
        raise ValueError('only bounded text inputs supported')
    if not allow_blank and any(not v.strip() for v in values):raise ValueError('blank ranking input')
    return [v.strip() for v in values]


def _checked_file(root,path,expected):
    path=path.resolve()
    if not path.is_relative_to(root) or not path.is_file():raise ValueError('frozen model asset missing')
    digest=hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):digest.update(chunk)
    if digest.hexdigest()!=expected:raise ValueError('frozen model asset hash mismatch')
    return path


class _OnnxRuntime:
    def __init__(self,root,model):
        import onnxruntime as ort
        from tokenizers import Tokenizer
        revision,weight_hash,tokenizer_hash=MODELS[model]
        folder=root/('models--'+model.replace('/','--'))/'snapshots'/revision
        weights=_checked_file(root,folder/'onnx/model.onnx',weight_hash)
        tokens=_checked_file(root,folder/'tokenizer.json',tokenizer_hash)
        self.tokenizer=Tokenizer.from_file(str(tokens))
        self.tokenizer.no_truncation();self.tokenizer.enable_padding()
        options=ort.SessionOptions();options.intra_op_num_threads=2;options.inter_op_num_threads=1
        self.session=ort.InferenceSession(str(weights),sess_options=options,providers=['CPUExecutionProvider'])

    def _infer(self,values):
        import numpy as np
        encoded=self.tokenizer.encode_batch(values)
        if any(len(v.ids)>256 for v in encoded):raise ValueError('local model input exceeds 256 tokens; no truncation')
        arrays={'input_ids':np.array([v.ids for v in encoded],dtype=np.int64),
                'attention_mask':np.array([v.attention_mask for v in encoded],dtype=np.int64),
                'token_type_ids':np.array([v.type_ids for v in encoded],dtype=np.int64)}
        names=[v.name for v in self.session.get_inputs()]
        if set(names)!=set(arrays):raise ValueError('unexpected pinned model input contract')
        result=self.session.run(None,{name:arrays[name] for name in names})[0]
        return result,arrays['attention_mask']

    def embed(self,texts):
        import numpy as np
        chunks=[];owners=[];weights=[]
        for owner,encoded in enumerate(self.tokenizer.encode_batch(texts)):
            windows,counts=embedding_windows(encoded)
            chunks.extend(windows);weights.extend(counts);owners.extend([owner]*len(windows))
        pooled=[]
        names=[v.name for v in self.session.get_inputs()]
        if set(names)!={'input_ids','attention_mask','token_type_ids'}:raise ValueError('unexpected pinned model input contract')
        pad=self.tokenizer.token_to_id('[PAD]')
        if pad is None:raise ValueError('pinned tokenizer has no padding token')
        for start in range(0,len(chunks),32):
            batch=chunks[start:start+32];width=max(map(len,batch))
            ids=np.array([tokens+[pad]*(width-len(tokens)) for tokens in batch],dtype=np.int64)
            mask=np.array([[1]*len(tokens)+[0]*(width-len(tokens)) for tokens in batch],dtype=np.int64)
            arrays={'input_ids':ids,'attention_mask':mask,'token_type_ids':np.zeros(ids.shape,dtype=np.int64)}
            hidden=self.session.run(None,{name:arrays[name] for name in names})[0]
            pooled.extend(masked_mean(hidden,mask))
        output=[]
        for owner in range(len(texts)):
            positions=[i for i,value in enumerate(owners) if value==owner]
            vector=np.average([pooled[i] for i in positions],axis=0,weights=[weights[i] for i in positions])
            norm=np.linalg.norm(vector)
            if not np.isfinite(norm) or norm<=0:raise ValueError('invalid window aggregate')
            output.append((vector/norm).tolist())
        return output

    def rerank(self,query,documents):
        output,_=self._infer([(query,text) for text in documents])
        if output.shape!=(len(documents),1):raise ValueError('unexpected ranking tensor')
        return output[:,0].tolist()


def _runtime(model):
    configured=os.environ.get('ONTOLOGY_LOCAL_MODEL_CACHE')
    if not configured or not Path(configured).is_absolute():raise ValueError('absolute frozen model cache required')
    root=Path(configured).resolve()
    with _LOCK:
        key=(str(root),model)
        if key not in _RUNTIMES:_RUNTIMES[key]=_OnnxRuntime(root,model)
        return _RUNTIMES[key]


def local_embed_texts(texts,params,input_type):
    if params.model_name!=EMBED_MODEL or getattr(params,'embed_modality','text')!='text' or input_type not in ('passage','query'):
        raise ValueError('unsupported local embedding model/modality/input type')
    values=_texts(texts,allow_blank=True);indices=[i for i,v in enumerate(values) if v]
    result=[None]*len(values)
    if not indices:return result
    with _LOCK:
        runtime=_runtime(EMBED_MODEL)
        for start in range(0,len(indices),32):
            batch=indices[start:start+32];vectors=runtime.embed([values[i] for i in batch])
            if len(vectors)!=len(batch):raise ValueError('local embedding count mismatch')
            for index,vector in zip(batch,vectors):
                if len(vector)!=384 or not all(math.isfinite(v) for v in vector):raise ValueError('invalid local vector')
                result[index]=vector
    return result


def local_rerank_scores(query,documents,*,model_name):
    if model_name!=RERANK_MODEL:raise ValueError('unsupported local reranking model')
    query=_texts([query],allow_blank=False)[0];documents=_texts(documents,allow_blank=False)
    if not documents:return []
    scores=[]
    with _LOCK:
        runtime=_runtime(RERANK_MODEL)
        for start in range(0,len(documents),32):
            batch=documents[start:start+32];part=runtime.rerank(query,batch)
            if len(part)!=len(batch) or not all(math.isfinite(v) for v in part):raise ValueError('invalid local rankings')
            scores.extend(part)
    return scores


def local_vector_dimension(kwargs):
    if os.environ.get('AUTO_ONTOLOGY_LOCAL_MODELS')!='onnx':raise ValueError('local model opt-in required')
    if kwargs.get('vector_size',384)!=384:raise ValueError('local embeddings require 384-dimensional vectors')
    return 384
