"""Administrator-certified extra candidate scope; never inferred from null maps."""
import hashlib
from pathlib import Path
from xml.etree.ElementTree import ParseError
from report_agent.ingestion.finereport_xml import parse_finereport_xml


def candidate_only_scope(spec, *, reference_cpt, reference_sha256, candidate_cpt, candidate_sha256):
    scope=spec.get('reference_scope')
    if scope is None or scope=='reference':
        return None
    if scope!='candidate_only':
        raise ValueError('Unknown reference scope contract')
    if (not isinstance(spec.get('id'),str) or not spec['id'] or
            'reference_dataset' not in spec or spec['reference_dataset'] is not None or
            not isinstance(spec.get('candidate_dataset'),str) or not spec['candidate_dataset'] or
            not isinstance(spec.get('reference_absence_reason'),str) or not spec['reference_absence_reason'].strip()):
        raise ValueError('Explicit candidate-only mapping and absence reason required')
    def inventory(filename, expected):
        raw=Path(filename).read_bytes()
        if not expected or hashlib.sha256(raw).hexdigest()!=expected:
            raise ValueError('Candidate-only scope artifact fingerprint mismatch')
        try:
            root=parse_finereport_xml(raw)
        except ParseError as error:
            raise ValueError('Invalid frozen scope inventory XML') from error
        if root.tag!='WorkBook':
            raise ValueError('FineReport workbook inventory required')
        names=[node.get('name') for node in root.findall('./TableDataMap/TableData')]
        if not names or any(not isinstance(name,str) or not name for name in names) or len(set(names))!=len(names):
            raise ValueError('Unique complete dataset inventory required for scope certification')
        return names
    reference=inventory(reference_cpt,reference_sha256)
    candidate=inventory(candidate_cpt,candidate_sha256)
    dataset=spec['candidate_dataset']
    if dataset in reference or dataset not in candidate:
        raise ValueError('Candidate-only dataset must exist in candidate and be absent from frozen reference')
    return {'id':spec['id'],'reference_scope':'candidate_only','reference_dataset':None,
            'candidate_dataset':dataset,'reference_absence_reason':spec['reference_absence_reason'],
            'reference_cpt_sha256':reference_sha256,'candidate_cpt_sha256':candidate_sha256,
            'reference_dataset_inventory':reference,'expected_fields':0,'denominator_verified':True,
            'denominator_basis':'explicit_candidate_only_scope_frozen_inventory',
            'comparison_scope':'candidate_only_not_scored','fields':[],
            'business_equivalence_verified':False,'human_approved':False}


def scope_field_metrics(record):
    return {'metric_version':'field-accuracy-v1','state':'not_applicable',
            'reference_scope':'candidate_only','expected_fields':0,'known_expected_fields':0,
            'evaluated_fields':0,'correct_fields':0,'expected_field_denominator_complete':True,
            'unknown_denominator_view_ids':[],'field_accuracy':None,'observed_field_accuracy':None,
            'evaluation_coverage':None,'views':[record],
            'reason':'candidate_only_scope_has_no_reference_fields; not correctness evidence'}


def reference_only_scope(spec, *, reference_cpt, reference_sha256, candidate_cpt, candidate_sha256):
    """Certify an authored reference dataset absent from the complete candidate.

    This proves artifact scope, never a semantic match inferred from a name.
    A same-named but differently purposed candidate dataset must be investigated
    independently and cannot use this absence certificate.
    """
    if spec.get('reference_scope') != 'reference_only':
        return None
    if (not isinstance(spec.get('id'), str) or not spec['id']
            or not isinstance(spec.get('reference_dataset'), str) or not spec['reference_dataset']
            or 'candidate_dataset' not in spec or spec['candidate_dataset'] is not None
            or not isinstance(spec.get('candidate_absence_reason'), str) or not spec['candidate_absence_reason'].strip()):
        raise ValueError('Explicit reference-only scope and candidate absence reason required')
    def inventory(path, digest):
        raw = Path(path).read_bytes()
        if not digest or hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError('Reference-only scope artifact fingerprint mismatch')
        root = parse_finereport_xml(raw)
        names = [n.get('name') for n in root.findall('./TableDataMap/TableData')]
        if (root.tag != 'WorkBook' or not names or any(not isinstance(n,str) or not n for n in names)
                or len(set(names)) != len(names)):
            raise ValueError('Complete unique frozen dataset inventory required')
        return names
    reference = inventory(reference_cpt, reference_sha256)
    candidate = inventory(candidate_cpt, candidate_sha256)
    dataset = spec['reference_dataset']
    if dataset not in reference or dataset in candidate:
        raise ValueError('Reference-only dataset must exist in reference and be absent from candidate')
    return {'id':spec['id'], 'reference_scope':'reference_only', 'reference_dataset':dataset,
        'candidate_dataset':None, 'candidate_absence_reason':spec['candidate_absence_reason'],
        'reference_cpt_sha256':reference_sha256,'candidate_cpt_sha256':candidate_sha256,
        'reference_dataset_inventory':reference,'candidate_dataset_inventory':candidate,
        'candidate_absence_verified':True,'comparison_scope':'missing_authored_reference_dataset',
        'denominator_verified':False, 'denominator_basis':'requires_actual_complete_typed_reference',
        'business_equivalence_verified':False,'human_approved':False}


def candidate_field_absence_scope(spec, *, reference_cpt, reference_sha256, candidate_cpt,
                                  candidate_sha256, reference_columns, resolve_columns):
    """Prove required field names absent from every frozen candidate dataset.

    ``resolve_columns(raw_query, connection, dataset)`` is evaluator-owned and
    must infer the complete output contract with the normal physical, namespace,
    parameter and function gates. It never uses reference values to repair SQL.
    A failed/unknown contract refuses this positive absence proof. Execution can
    fail independently: a fully established interface still proves absent names.
    """
    if spec.get('reference_scope') != 'missing_reference_fields':
        return None
    if (not isinstance(spec.get('id'),str) or not spec['id']
            or not isinstance(spec.get('reference_dataset'),str) or not spec['reference_dataset']
            or spec.get('candidate_dataset') is not None
            or not isinstance(spec.get('candidate_absence_reason'),str) or not spec['candidate_absence_reason'].strip()
            or not callable(resolve_columns)):
        raise ValueError('Explicit missing-reference-fields contract and trusted resolver required')
    def frozen(path,digest):
        raw=Path(path).read_bytes()
        if not digest or hashlib.sha256(raw).hexdigest()!=digest:
            raise ValueError('Missing field scope artifact fingerprint mismatch')
        root=parse_finereport_xml(raw)
        nodes=root.findall('./TableDataMap/TableData');names=[n.get('name') for n in nodes]
        if root.tag!='WorkBook' or not names or any(not isinstance(n,str) or not n for n in names) or len(names)!=len(set(names)):
            raise ValueError('Complete unique frozen dataset inventory required')
        return nodes
    refs=frozen(reference_cpt,reference_sha256);candidates=frozen(candidate_cpt,candidate_sha256)
    if spec['reference_dataset'] not in {n.get('name') for n in refs}:
        raise ValueError('Required authored reference dataset absent')
    required=[c.get('name') for c in reference_columns]
    if not required or any(not isinstance(n,str) or not n for n in required) or len(set(required))!=len(required):
        raise ValueError('Actual complete typed reference field contract required')
    inventory=[];present=set()
    for node in candidates:
        query=node.findtext('Query');connection=node.findtext('Connection/DatabaseName','').strip()
        if not isinstance(query,str) or not query.strip() or not connection:
            raise ValueError('Complete named query inventory required for field absence proof')
        columns=resolve_columns(query,connection,node.get('name'))
        if not isinstance(columns,list):
            raise ValueError('Complete resolved candidate field inventory required')
        names=[c.get('name') for c in columns]
        if not names or any(not isinstance(n,str) or not n for n in names) or len(set(names))!=len(names):
            raise ValueError('Complete unique candidate output field contract required')
        if len({n.casefold() for n in names}) != len(names):
            raise ValueError('Case-colliding candidate output field contract')
        present.update(n.casefold() for n in names)
        inventory.append({'dataset':node.get('name'),'connection':connection,
            'raw_query_sha256':hashlib.sha256(query.encode()).hexdigest(),'columns':columns})
    if any(n.casefold() in present for n in required):
        raise ValueError('Required reference field exists in candidate; semantic mapping remains required')
    # Re-read both artifacts after resolution: the callback may be expensive.
    if (hashlib.sha256(Path(reference_cpt).read_bytes()).hexdigest()!=reference_sha256
            or hashlib.sha256(Path(candidate_cpt).read_bytes()).hexdigest()!=candidate_sha256):
        raise ValueError('Frozen artifacts changed during candidate inventory resolution')
    return {'id':spec['id'],'reference_scope':'missing_reference_fields',
        'reference_dataset':spec['reference_dataset'],'candidate_dataset':None,
        'reference_cpt_sha256':reference_sha256,'candidate_cpt_sha256':candidate_sha256,
        'candidate_absence_reason':spec['candidate_absence_reason'],
        'missing_reference_fields':required,'candidate_output_inventory':inventory,
        'all_candidate_query_contracts_verified':True,'candidate_field_absence_verified':True,
        'comparison_scope':'required_field_names_absent_from_complete_candidate_inventory',
        'denominator_verified':False,'denominator_basis':'requires_actual_complete_typed_reference',
        'business_equivalence_verified':False,'human_approved':False}
