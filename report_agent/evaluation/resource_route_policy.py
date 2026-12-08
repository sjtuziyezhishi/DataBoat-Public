"""Administrator opt-in remote route closure, before any transport is created.

This checks metadata proof and coverage only. It grants no resource access and
neither verifies current server connectivity nor changes the original query.
"""
from report_agent.connectors.verified_remote_routes import VerifiedRemoteRoutes

POLICY = 'required-remote-database-routes-v1'
_MESSAGES = {
    'resource_route_policy_invalid': 'Invalid required remote database route policy',
    'resource_route_proof_invalid': 'Required remote route metadata proof is invalid',
    'resource_route_coverage_missing': 'Required remote routes do not cover the complete query resource inventory',
}


class ResourceRoutePolicyError(ValueError):
    def __init__(self, category):
        self.category = category
        super().__init__(_MESSAGES[category])


def require_resource_routes(runtime, catalog, resource_names):
    """Require verified routes for every gated physical leaf in opted-in DBs.

    Absent policy preserves legacy behavior. An explicit empty database list
    declares no remote requirement (for local runtimes). No connector is opened.
    """
    if 'resource_route_policy' not in runtime:
        return
    policy = runtime['resource_route_policy']
    if (type(policy) is not dict or set(policy) != {'policy', 'databases'}
            or type(policy['policy']) is not str or policy['policy'] != POLICY
            or type(policy['databases']) is not list):
        raise ResourceRoutePolicyError('resource_route_policy_invalid')
    databases = set()
    for value in policy['databases']:
        if type(value) is not str:
            raise ResourceRoutePolicyError('resource_route_policy_invalid')
        try:
            normalized = catalog._identifier(value)
        except ValueError:
            raise ResourceRoutePolicyError('resource_route_policy_invalid') from None
        if normalized in databases:
            raise ResourceRoutePolicyError('resource_route_policy_invalid')
        databases.add(normalized)
    required = {key for key in resource_names if key[0] in databases}
    if not required:
        return
    # Raw list membership is insufficient: the existing proof validator checks
    # exact complete names/types against this same registered catalog.
    try:
        verified = VerifiedRemoteRoutes(runtime.get('remote_resource_routes', []), catalog)
    except (ValueError, TypeError, KeyError, OSError, AttributeError):
        raise ResourceRoutePolicyError('resource_route_proof_invalid') from None
    if not required.issubset(verified.routes):
        raise ResourceRoutePolicyError('resource_route_coverage_missing')
