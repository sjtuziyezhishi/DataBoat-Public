"""Use the normal authenticated FineReport preview API; never export DB secrets."""
import json,os,re,ipaddress,urllib.parse
from pathlib import Path
import sqlglot
from sqlglot import exp
from report_agent.execution.safety import validate_read_only_preamble


from .preview_protocol import EvidenceTransportUnavailable, PreviewExecutionError, parse_preview_packet


def bind_metadata(sql,parameters):
    parts=sql.split('?')
    if len(parts)!=len(parameters)+1:raise ValueError('Metadata binding count mismatch')
    result=parts[0]
    for value,part in zip(parameters,parts[1:]):
        if not isinstance(value,str):raise ValueError('Metadata string binding required')
        result+="N'"+value.replace("'","''")+"'"+part
    return result


class FineReportReadonlyTransport:
    def __init__(self,config):
        self.config=config;self.page=None;self.browser=None;self.engine=None
        self.base=config['base_url'].rstrip('/')
        url=urllib.parse.urlsplit(self.base)
        try:loopback=ipaddress.ip_address(url.hostname).is_loopback
        except ValueError:loopback=False
        if url.scheme not in {'http','https'} or not loopback or url.username or url.password or url.query or url.fragment:
            raise ValueError('Only a private configured loopback FineReport origin is allowed')
        self.origin=urllib.parse.urlunsplit((url.scheme,url.netloc,'','',''))
        if not re.fullmatch(r'[A-Za-z0-9_\-]{1,80}',config['connection_name']):raise ValueError('Invalid registered connection name')

    def _start(self):
        if self.page:return
        path=Path(self.config['credentials_file'])
        if path.is_symlink() or (os.name!='nt' and path.stat().st_mode&0o077):raise ValueError('FineReport administrator credentials must be private')
        creds=json.loads(path.read_text(encoding='utf8'))
        from playwright.sync_api import sync_playwright
        native_environment=lambda: {k:v for k,v in os.environ.items() if k in {'PATH','HOME','LANG','LC_ALL','TMPDIR'}}
        self.engine=sync_playwright().start()
        try:
            self.browser=self.engine.chromium.launch(headless=True,args=['--disable-dev-shm-usage'],env=native_environment())
            context=self.browser.new_context()
            response=context.request.post(self.base+'/login',data={**creds,'encrypted':False,'validity':-1},timeout=20000)
            token=response.json()['data']['accessToken']
            context.add_cookies([{'name':'fine_auth_token','value':token,'url':self.origin}])
            self.page=context.new_page();self.page.goto(self.base+'#management',wait_until='networkidle',timeout=45000)
            self.page.wait_for_function("typeof Dec !== 'undefined' && typeof Dec.reqByEncrypt === 'function'",timeout=15000)
        except Exception:
            self.close();raise

    def _preview(self,sql,limit):
        self._start()
        return self.page.evaluate("""({sql,limit,connection})=>new Promise(resolve=>{
          const timer=setTimeout(()=>resolve({errorCode:'client_timeout'}),30000);
          const cipher=BI.Providers.getProvider('dec.provider.cipher');
          const body={datasetType:'sql',datasetName:'capstone-readonly-evidence-probe',
            datasetData:JSON.stringify({database:connection,query:cipher.getCompleteCipher(sql),parameters:[]})};
          Dec.reqByEncrypt('POST','/v10/dataset/preview?rowCount='+limit,body,
            r=>{clearTimeout(timer);resolve(r)},e=>{clearTimeout(timer);resolve({errorCode:'transport_failure'})});
        })""",{'sql':sql,'limit':limit,'connection':self.config['connection_name']})

    def fetch(self,sql,limit):
        if type(limit) is not int or not 1<=limit<=5001:raise ValueError('Invalid preview row budget')
        validate_read_only_preamble(sql)
        trees=sqlglot.parse(sql,read='tsql')
        if len(trees)!=1 or not isinstance(trees[0],exp.Select):raise ValueError('One SELECT required')
        tree=trees[0];bound=tree.args.get('limit')
        options=bound.args.get('limit_options') if bound else None
        if not bound or (options and (options.args.get('percent') or options.args.get('with_ties'))) or bound.args.get('percent') or bound.args.get('with_ties'):raise ValueError('Fixed outer TOP required')
        value=bound.expression
        if not isinstance(value,exp.Literal) or not str(value.this).isdigit() or not 1<=int(value.this)<=limit:raise ValueError('Preview exceeds outer row budget')
        forbidden={'Insert','Update','Delete','Merge','Create','Drop','Alter','Into','Command','Execute','Grant','Revoke','Use','Set','Transaction','Commit','Rollback'}
        if any(type(n).__name__ in forbidden for n in tree.walk()):raise ValueError('Read-only preview required')
        if any(t.catalog or (t.db and t.db.casefold() not in {'dbo','information_schema'}) for t in tree.find_all(exp.Table)):raise ValueError('Cross database/schema preview forbidden')
        packet=self._preview(sql,limit)
        return parse_preview_packet(packet,limit)

    def preflight(self):
        rows=self.fetch('SELECT TOP (1) DB_NAME() AS current_database',1)
        if rows!=[{'current_database':self.config['database']}]:raise ValueError('FineReport connected database does not match the configured target')
        return {'connected':True,'database':self.config['database'],'database_modified':False,'database_credentials_exported':False}

    def close(self):
        try:
            if self.browser:self.browser.close()
        finally:
            if self.engine:self.engine.stop()
            self.page=None;self.browser=None;self.engine=None
