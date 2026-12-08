"""Opt-in trusted resource gate over the normal FineReport preview service."""
from .finereport_readonly import FineReportReadonlyTransport, EvidenceTransportUnavailable
from .preview_protocol import parse_preview_packet
from report_agent.execution.registered_namespaces import (
    RegisteredNamespaceCatalog, validate_registered_read_only_sql,
)


class RegisteredFineReportReadonlyTransport(FineReportReadonlyTransport):
    def __init__(self, config, *, catalog, remote_routes=None):
        super().__init__(config)
        if not isinstance(catalog, RegisteredNamespaceCatalog):
            raise TypeError('administrator-owned namespace catalog required')
        self.catalog = catalog
        from .verified_remote_routes import VerifiedRemoteRoutes
        self.remote_routes=VerifiedRemoteRoutes(remote_routes or [],catalog)

    def execution_sql(self,sql):
        mode=self.config.get('remote_execution_mode','linked_tables')
        if mode not in {'linked_tables','single_remote_query'}:
            raise ValueError('Explicit supported remote execution mode required')
        if mode=='single_remote_query' and self.remote_routes.uses_remote(sql,self.config['database']):
            return self.remote_routes.rewrite_pushdown(sql,self.config['database'])
        return self.remote_routes.rewrite(sql,self.config['database']) if self.remote_routes.routes else sql

    def fetch(self, sql, limit):
        if type(limit) is not int or not 1 <= limit <= 5001:
            raise ValueError('Invalid preview row budget')
        validate_registered_read_only_sql(sql, limit, self.catalog,
                                          default_database=self.config['database'])
        if self.remote_routes.uses_remote(sql,self.config['database']):
            from .linked_server_inventory import probe_linked_server_inventory
            self.remote_routes.verify_inventory(probe_linked_server_inventory(self)['rows'])
        packet = self._preview(self.execution_sql(sql), limit)
        return parse_preview_packet(packet,limit)
