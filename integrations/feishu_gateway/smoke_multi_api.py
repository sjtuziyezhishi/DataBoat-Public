"""Real loopback HTTP transport with synthetic backend; never company data."""
import json
from http.server import ThreadingHTTPServer
import threading
import uuid

from multi_backend_api import handler
from multi_http_bridge import MultiHTTP
from result_status import BackendCallError
from test_multi_api import MultiTest


def main():
    case = MultiTest('test_three_admins_use_different_backend_subjects_and_sessions')
    case.setUp()
    server = None
    thread = None
    try:
        server = ThreadingHTTPServer(('127.0.0.1', 0), handler(case.api))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        path = case.folder / 'multi-client.json'
        config = json.loads(path.read_text()); config['url'] = 'http://127.0.0.1:' + str(server.server_port)
        path.write_text(json.dumps(config)); path.chmod(0o600)
        client = MultiHTTP(path)
        assert client.health()['principals_checked'] == 3
        jobs = []
        for actor in case.actors:
            job = client.request(actor, '/v2/jobs', {'nonce': str(uuid.uuid4()), 'operation': 'ask', 'question': 'synthetic'})['job_id']
            case.api.work(); jobs.append(job)
            assert client.request(actor, '/v2/jobs/' + job)['state'] == 'done'
        denied = False
        try:
            client.request(case.actors[1], '/v2/jobs/' + jobs[0])
        except PermissionError:
            denied = True
        assert denied
        case.backend.denied.add(case.api.resolve(case.actors[0])['subject'])
        try:
            client.request(case.actors[0], '/v2/health')
            raise AssertionError('backend capability failure was hidden')
        except BackendCallError as error:
            assert error.code == 'formal_identity_unavailable'
        print(json.dumps({'mock': True, 'http': 'passed', 'principals': 3,
                          'foreign_job_rejected': True, 'backend_capability_rejection': 'passed',
                          'backend_business_calls': len(case.backend.calls)}))
    finally:
        if server:
            server.shutdown(); server.server_close()
        if thread:
            thread.join()
        case.doCleanups()


if __name__ == '__main__':
    main()
