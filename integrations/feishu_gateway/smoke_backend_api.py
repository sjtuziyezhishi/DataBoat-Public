"""Loopback HTTP integration check using synthetic fixtures; no company backend calls."""
from http.server import ThreadingHTTPServer
import json
import threading
from urllib.request import urlopen
from urllib.error import HTTPError
from backend_connection_api import handler, API
from backend_http_bridge import BackendHTTP
from gateway import Actor
from test_backend_connection_api import APITest


def main():
    fixture=APITest();fixture.setUp()
    fixture.api.lock.close()
    fixture.policy.update(directory=None,backend_department=None,database='single-http.sqlite')
    fixture.write('policy.json',fixture.policy)
    fixture.api=API(fixture.root/'policy.json',fixture.backend)
    server=None;stop=threading.Event();worker=None;http=None
    try:
        server=ThreadingHTTPServer(('127.0.0.1',0),handler(fixture.api))
        port=server.server_address[1]
        http=threading.Thread(target=server.serve_forever);http.start()
        def run():
            while not stop.is_set():
                if not fixture.api.work():stop.wait(.01)
        worker=threading.Thread(target=run);worker.start()
        fixture.write('client.json',{'url':'http://127.0.0.1:'+str(port),'token':fixture.token,'actor':fixture.actor,'single_admin_test':True,'valid_until':fixture.policy['valid_until']})
        client=BackendHTTP(fixture.root/'client.json')
        try:
            urlopen(client.base+'/v1/health',timeout=5)
            raise AssertionError('unauthenticated access accepted')
        except HTTPError as e:assert e.code==403
        assert client.request('/v1/health')['business_request_started'] is False
        events=[]
        result=client.ask('synthetic original question',client.bound_grant(Actor(**fixture.actor)),Actor(**fixture.actor),None,True,events.append)
        assert result['answer']=='synthetic answer'
        assert [e['type'] for e in events]==['answer','table_export']
        assert events[1]['rows']==[[0],[None]]
        assert fixture.backend.calls[0][1]['question']=='synthetic original question'
        print(json.dumps({'mock':True,'http':'passed','unauthorized_rejected':True,'events_and_table':'passed','backend_calls':len(fixture.backend.calls)}))
    finally:
        if server:server.shutdown();server.server_close()
        stop.set()
        if http:http.join()
        if worker:worker.join()
        fixture.tearDown()

if __name__=='__main__':main()
