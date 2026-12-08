"""Bind follow-up releases to implemented feedback, never to chat recollection.

File hashes establish provenance, not financial correctness. Managers remain
responsible for interpreting guidance and checking the supplied verification.
"""
import hashlib
import json
from collections import Counter
from html import escape
from pathlib import Path, PurePosixPath

STATUSES = {'applied', 'engineering_pending', 'clarification', 'superseded'}
CLARIFICATIONS = {'conflict', 'ambiguous', 'new_business_decision'}


def validate_source(root, ref, report_id, feedback_ref):
    name=ref.get('path','')
    source=(Path(root)/name).resolve()
    if not name or '\\' in name or ':' in name or PurePosixPath(name).is_absolute() or '..' in PurePosixPath(name).parts or not source.is_relative_to(Path(root).resolve()):
        raise ValueError('Invalid feedback source path')
    raw=source.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=ref.get('sha256'):raise ValueError('Feedback source fingerprint changed')
    record=json.loads(raw.decode('utf-8-sig'))
    identity=f"{record.get('source_id')}:{record.get('table')}:{record.get('source_record_id')}"
    if record.get('report_id')!=report_id or identity!=feedback_ref:raise ValueError('Feedback source identity mismatch')
    payload=json.loads(record.get('original',{}).get('payload','{}'))
    if str(payload.get('reviewer','')).startswith('SYSTEM_TEST'):raise ValueError('System test feedback cannot define business guidance')
    return record


def validate_resolution(path, config, parent_sha256, feedback_refs, archive):
    path = Path(path).resolve()
    raw = path.read_bytes()
    ledger = json.loads(raw.decode('utf-8-sig'))
    if not config.get('report_id') or ledger.get('report_id') != config['report_id']:
        raise ValueError('Feedback resolution report identity mismatch')
    input_root=Path(config['_input_root']).resolve()
    candidate_path=(input_root/config['candidate_cpt']).resolve()
    if not candidate_path.is_relative_to(input_root) or candidate_path.suffix.lower()!='.cpt':
        raise ValueError('Candidate path must remain inside review inputs')
    candidate = candidate_path.read_bytes()
    sha = hashlib.sha256(candidate).hexdigest()
    if ledger.get('parent_sha256') != parent_sha256 or ledger.get('candidate_sha256') != sha:
        raise ValueError('Feedback resolution candidate lineage mismatch')
    snapshots = {'resolution.json': raw}

    def evidence(ref):
        name = ref.get('path', '')
        parts = PurePosixPath(name)
        if not name or '\\' in name or parts.is_absolute() or '..' in parts.parts or ':' in name or name == 'resolution.json':
            raise ValueError('Invalid feedback evidence path')
        source = (path.parent / name).resolve()
        if not source.is_relative_to(path.parent) or not source.is_file() or source.stat().st_size > 32*1024*1024:
            raise ValueError('Missing or out-of-bounds feedback evidence')
        content = source.read_bytes()
        if hashlib.sha256(content).hexdigest() != ref.get('sha256'):
            raise ValueError('Feedback evidence hash mismatch')
        snapshots[name] = content
        return content

    entries = ledger.get('entries', [])
    refs = [e.get('feedback_ref') for e in entries]
    if not entries or len(set(refs)) != len(refs) or len(set(feedback_refs))!=len(feedback_refs) or set(refs) != set(feedback_refs):
        raise ValueError('Every feedback reference needs exactly one resolution entry')
    inventory=json.loads(evidence(ledger['inventory']).decode('utf-8-sig'))
    if inventory.get('report_id')!=ledger['report_id'] or set(inventory.get('business_refs',[]))!=set(refs):
        raise ValueError('All business feedback in the source inventory must be accounted for')
    archive=Path(archive).resolve()
    identity=json.loads((archive/'report.json').read_text(encoding='utf-8-sig'))
    if identity.get('report_id')!=ledger['report_id']:raise ValueError('Independent archive report mismatch')
    archived={}
    for source in sorted((archive/'records').glob('*.json')):
        if not source.resolve().is_relative_to(archive):raise ValueError('Archive path escapes its root')
        content=source.read_bytes();record=json.loads(content.decode('utf-8-sig'))
        if record.get('report_id')!=ledger['report_id']:raise ValueError('Mixed reports in independent archive')
        payload=json.loads(record.get('original',{}).get('payload','{}'))
        if str(payload.get('reviewer','')).startswith('SYSTEM_TEST'):continue
        ref=f"{record.get('source_id')}:{record.get('table')}:{record.get('source_record_id')}"
        if ref in archived:raise ValueError('Duplicate identity in independent archive')
        archived[ref]=hashlib.sha256(content).hexdigest()
    if set(archived)!=set(refs):raise ValueError('All original business feedback in the independent archive must be resolved')
    by_ref={entry['feedback_ref']:entry for entry in entries}
    for entry in entries:
        visited=set();current=entry
        while current.get('status')=='superseded':
            ref=current['feedback_ref']
            if ref in visited:raise ValueError('Superseded feedback cycle')
            visited.add(ref)
            if current.get('superseded_by') not in by_ref:raise ValueError('Missing superseding feedback')
            current=by_ref[current['superseded_by']]
    questions = []
    for entry in entries:
        record = json.loads(evidence(entry['source']).decode('utf-8-sig'))
        identity = f"{record.get('source_id')}:{record.get('table')}:{record.get('source_record_id')}"
        if record.get('report_id') != ledger['report_id'] or identity != entry['feedback_ref']:
            raise ValueError('Feedback source identity mismatch')
        original = record.get('original', {})
        payload = json.loads(original.get('payload', '{}'))
        if str(payload.get('reviewer', '')).startswith('SYSTEM_TEST'):
            raise ValueError('System test feedback cannot define business guidance')
        if entry['source']['sha256']!=archived[entry['feedback_ref']]:raise ValueError('Source differs from independent archive')
        status = entry.get('status')
        if status not in STATUSES or not str(entry.get('instruction', '')).strip() or not str(entry.get('note', '')).strip():
            raise ValueError('Feedback requires instruction, status and implementation note')
        ids = entry.get('question_ids', [])
        if not isinstance(ids, list) or any(not isinstance(q, str) or not q for q in ids):
            raise ValueError('Invalid follow-up question IDs')
        if status != 'clarification' and ids:
            raise ValueError('Resolved rules and engineering work cannot become reviewer questions')
        changes = [evidence(ref) for ref in entry.get('changes', [])]
        checks = [evidence(ref) for ref in entry.get('verification', [])]
        if status == 'applied':
            if not changes or not checks:
                raise ValueError('Applied feedback requires changed artifacts and verification')
            for check in checks:
                receipt = json.loads(check.decode('utf-8-sig'))
                if receipt.get('candidate_sha256') != sha or receipt.get('status') != 'passed' or not receipt.get('scope'):
                    raise ValueError('Verification must pass for this exact candidate and named scope')
        elif status == 'clarification':
            if entry.get('clarification_kind') not in CLARIFICATIONS or not ids or not checks:
                raise ValueError('A new question requires a specific conflict, ambiguity or new decision and investigation evidence')
        elif status == 'superseded':
            if entry.get('superseded_by') not in set(refs) - {entry['feedback_ref']}:
                raise ValueError('Superseded feedback requires another recorded source')
        questions.extend(ids)
    if len(questions) != len(set(questions)) or set(questions) != set(config['questions']):
        raise ValueError('Every follow-up question must be justified by one clarification; do not reask accepted rules')
    if not any(e['status'] in {'applied','clarification'} for e in entries):
        raise ValueError('No implemented change or investigated new decision; do not publish another pending-only round')
    return ledger, snapshots


def implementation_report(ledger):
    labels = {'applied': '已修改并附核验', 'engineering_pending': '项目组尚未完成，不要求审核员重复答复',
              'clarification': '新增业务澄清', 'superseded': '被后续明确反馈替代'}
    lines = ['# 一审反馈落实说明', '', '这是处理记录，不等于整份报表获得人工批准。', '']
    for entry in ledger['entries']:
        lines.extend([f"## {escape(entry['feedback_ref'])}", '',
                      '已收到的要求：' + escape(entry['instruction']), '',
                      '处理结果：' + labels[entry['status']], '',
                      '具体修改／未完成原因：' + escape(entry['note']), ''])
    return '\n'.join(lines)


def resolution_summary(ledger):
    return {'report_id': ledger['report_id'], 'counts': dict(Counter(e['status'] for e in ledger['entries'])),
            'human_approved': False, 'verification_is_not_semantic_proof': True}
