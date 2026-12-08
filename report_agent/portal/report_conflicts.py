"""Report-scoped choices for measured, administrator-registered data conflicts."""
import sqlglot

from report_agent.requirements.contracts import artifact_hash


def build_report_conflicts(book, recipe, requirement, accepted):
    definitions = (book or {}).get('conflicts', {})
    if not recipe or not definitions:
        return []
    by_ref = {ref.casefold(): spec for ref,spec in definitions.items()}
    available = {item.alias_or_name for item in sqlglot.parse_one(recipe['sql'],read='tsql').expressions}
    conflicts = []
    for field in requirement['fields']:
        key,label = field['id'],field['label']
        source = accepted.get(key,'')
        definition = by_ref.get(source.casefold())
        if not definition:
            continue
        field_recipe = recipe['columns'].get(label) or {}
        refs = {item['ref_id'].casefold() for item in (field_recipe,*field_recipe.get('variants',[])) if item.get('ref_id')}
        options = []
        for option in definition['options']:
            action=option['action']
            if (action['kind']=='leave_blank'
                    or (action['kind']=='projection' and action['projection'] in available)
                    or (action['kind']=='alternative' and action['ref_id'].casefold() in refs)):
                options.append(option)
        if options:
            conflict={'field_id':key,'label':label,'source':source,
                      'summary':definition['summary'],'facts':definition['facts'],'options':options}
            conflict['id']=artifact_hash({'recipe_sha256':artifact_hash(recipe),'conflict':conflict})
            conflicts.append(conflict)
    return conflicts


def apply_conflict_decisions(conflicts, choices):
    decisions={}
    for conflict in conflicts:
        choice=choices.get(conflict['id'])
        if choice is None:
            continue
        matches=[option for option in conflict['options'] if option['id']==choice]
        if len(matches)!=1:
            raise ValueError('已选择的处理方案与当前冲突不匹配')
        option=matches[0]
        decisions[conflict['field_id']]={'conflict_id':conflict['id'],'label':option['label'],
                                         'effect':option['effect'],'action':option['action']}
    return decisions


def public_report_conflicts(conflicts, choices):
    return [{**{k:conflict[k] for k in ('id','field_id','label','source','summary','facts')},
             'options':[{k:opt[k] for k in ('id','label','effect')} for opt in conflict['options']],
             'choice_id':choices.get(conflict['id'])} for conflict in conflicts]
