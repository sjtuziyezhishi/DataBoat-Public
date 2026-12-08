"""Versioned method skills and report-scoped human guidance, delivered as content."""
import hashlib
import re
from pathlib import Path

ROLES = {
 'data_expert': ('relationship-grain', 'human-guidance'),
 'planner': ('relationship-grain', 'human-guidance', 'cpt-compatibility'),
 'worker': ('relationship-grain', 'human-guidance', 'cpt-compatibility'),
 'monolithic': ('relationship-grain', 'human-guidance', 'cpt-compatibility'),
 'requirement': ('human-guidance',),
 'supervisor': ('human-guidance',),
}

def skill_context(role, context):
    # Independent reviewers must not receive the generation-side experience pack.
    if role not in ROLES:
        return {}
    skills=[]
    for name in ROLES[role]:
        raw=(Path(__file__).parent/name/'SKILL.md').read_bytes()
        content=raw.decode('utf8')
        revision=re.search(r'^version:\s*(\d+)\s*$',content,re.MULTILINE)
        skills.append({'id':name,'version':int(revision.group(1)) if revision else 1,'sha256':hashlib.sha256(raw).hexdigest(),'content':content})
    guides=[];adaptations=[]
    for guide in context.get('human_guides',[]):
        if guide.get('report_id')!=context.get('report_id'):
            continue
        if guide.get('status') in {'verified_scoped_knowledge','semantic_conflict'}:
            roles = guide.get('roles')
            if (not isinstance(roles, list) or not roles
                    or any(not isinstance(value, str) or value not in ROLES for value in roles)):
                raise ValueError('Scoped knowledge requires compatible generation roles')
        declared_roles=guide.get('roles',[])
        # Architecture C combines the former planner/worker responsibilities.
        # Preserve historical source roles and record the alias separately;
        # do not broaden verified knowledge, reviewer or unknown-role scopes.
        alias=(role=='monolithic' and guide.get('status')!='verified_scoped_knowledge'
            and isinstance(declared_roles,list) and bool(declared_roles)
            and all(isinstance(value,str) for value in declared_roles)
            and set(declared_roles)<=set(ROLES)|{'feedback_revision'}
            and bool(set(declared_roles)&{'planner','worker'}))
        if role not in declared_roles and not alias:
            continue
        if not guide.get('source_refs') or not guide.get('instruction'):
            raise ValueError('Human guidance requires source, instruction and explicit status')
        status = guide.get('status')
        if status == 'verified_scoped_knowledge':
            # These guides come from the scoped semantic repository. They
            # preserve approved entry provenance without approving this report.
            entry_id = guide.get('knowledge_entry_id')
            version = guide.get('knowledge_version')
            fingerprint = guide.get('knowledge_sha256')
            if (not isinstance(entry_id, str) or not entry_id.strip()
                    or type(version) is not int or version < 1
                    or not isinstance(fingerprint, str) or not re.fullmatch('[0-9a-f]{64}', fingerprint)
                    or guide.get('human_approved') is not False
                    or not isinstance(guide['source_refs'], list)
                    or any(not isinstance(value, str) or not value.strip() for value in guide['source_refs'])
                    or not isinstance(guide['instruction'], str) or not guide['instruction'].strip()):
                raise ValueError('Scoped knowledge requires exact version provenance and no report approval')
        elif status == 'semantic_conflict':
            import json
            from core.semantics.validation import fingerprint
            try:advisory=json.loads(guide['instruction'])
            except (ValueError,TypeError) as error:raise ValueError('Invalid semantic conflict advisory') from error
            if (not isinstance(advisory,dict) or not advisory.get('unresolved_business_conflicts') or
                    guide.get('knowledge_conflict_sha256')!=fingerprint(advisory) or
                    guide.get('human_approved') is not False):
                raise ValueError('Semantic conflicts require exact machine provenance and no human approval')
        elif status != 'human_guidance':
            raise ValueError('Human guidance requires source, instruction and explicit status')
        guides.append(dict(guide))
        if alias and role not in declared_roles:
            adaptations.append({'guide_id':guide.get('id'),'declared_roles':list(declared_roles),
                'effective_role':'monolithic','reason':'monolithic_combines_legacy_planner_worker'})
    result={'skills':skills,'human_guides':guides,'human_approved':False,
            'instruction':'Apply applicable methods; explain applied skill IDs and validation evidence in public rationale. A guide defines intent, not a physical database mapping or approval.'}
    if adaptations:
        result['role_adaptations']=adaptations
        result['instruction']+=' The recorded monolithic role adaptations combine legacy planner/worker duties; declared source roles and provenance remain unchanged.'
    return result
