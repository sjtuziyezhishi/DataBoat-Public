"""Bounded loopback-only reads from the genuine authenticated upstream gateway."""
import json
from urllib.parse import urlsplit
from urllib.request import Request,build_opener,HTTPRedirectHandler,ProxyHandler


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):
        raise ValueError('sidecar redirects forbidden')


class OntologyClient:
    def __init__(self,origin,token):
        u=urlsplit(origin)
        if (u.scheme not in ('http','https') or u.hostname not in ('127.0.0.1','::1','localhost')
                or u.username or u.password or u.path not in ('','/') or u.query or u.fragment):
            raise ValueError('only a literal loopback gateway origin is permitted')
        if not token or '\n' in token or '\r' in token:raise ValueError('API token required')
        self.origin=origin.rstrip('/')
        self._token=token
        self._opener=build_opener(ProxyHandler({}),_NoRedirect())

    def _read(self,path,body=None):
        data=None if body is None else json.dumps(body).encode()
        req=Request(self.origin+path,data=data,headers={'x-api-key':self._token,
            'Content-Type':'application/json','Accept':'application/json, application/x-yaml'})
        try:
            with self._opener.open(req,timeout=15) as response:
                raw=response.read(1048577)
                if len(raw)>1048576:raise ValueError('sidecar response exceeds 1 MiB cap')
                return raw.decode('utf-8')
        except ValueError:
            raise
        except Exception:
            # Never echo server error pages, URL tokens or headers into shared logs.
            raise RuntimeError('sidecar request failed; inspect private gateway logs') from None

    def readiness(self):
        return json.loads(self._read('/api/semantic-compilation/status'))

    def databases(self):
        return json.loads(self._read('/api/datasources/dbs'))

    def export_native(self,database_ids):
        if (not isinstance(database_ids,list) or not database_ids
                or any(not isinstance(x,str) or not x.strip() for x in database_ids)):
            raise ValueError('explicit nonempty synthetic database ID scope required')
        return self._read('/api/model/export',{'databases':database_ids,'format':'auto_ontology'})
