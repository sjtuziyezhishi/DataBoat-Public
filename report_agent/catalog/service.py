from .models import MappingEvidence, SchemaSnapshot


class SchemaCatalog:
    def __init__(self):
        self._snapshots = {}
        self._mappings: dict[str, MappingEvidence] = {}

    def add_snapshot(self, snapshot: SchemaSnapshot) -> None:
        self._snapshots[(snapshot.datasource, snapshot.version)] = snapshot

    def snapshot(self, datasource: str, version: str) -> SchemaSnapshot:
        return self._snapshots[(datasource, version)]

    def fields(self, datasource: str, version: str, entity: str) -> dict[str, str]:
        return dict(self.snapshot(datasource, version).entities[entity])

    def relations(self, datasource: str, version: str, entity: str):
        prefix = entity + "."
        return tuple(r for r in self.snapshot(datasource, version).relations if r[0].startswith(prefix) or r[1].startswith(prefix))

    def add_mapping(self, mapping: MappingEvidence) -> None:
        self._mappings[mapping.mapping_id] = mapping

    def mapping(self, mapping_id: str) -> MappingEvidence:
        return self._mappings[mapping_id]
