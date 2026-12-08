"""Business vocabulary adapter; no CPT or source SQL is manufactured."""
from report_agent.evidence.clues import ReportClues, _tokens
from .contracts import artifact_hash, load_requirement


def requirement_clues(requirement):
    requirement=load_requirement(requirement)
    values=[requirement['grain'],requirement.get('title','')]
    for field in requirement['fields']:
        values.extend(field[name] for name in ('id','label','meaning'))
    values.extend(item['formula'] for item in requirement['metrics'])
    terms=set()
    for value in values: terms.update(_tokens(value))
    digest=artifact_hash(requirement)
    return ReportClues(requirement['report_id'],digest,digest,tuple(sorted(terms)),tuple(sorted(terms)))
