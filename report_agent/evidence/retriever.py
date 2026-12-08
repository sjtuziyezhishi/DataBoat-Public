"""Deterministic enterprise metadata retriever."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Mapping

from report_agent.evidence.clues import (
    ASCII_TOKEN,
    DOMAIN_TERMS,
    ReportClues,
    STOP_TERMS,
    build_report_clues,
    semantic_terms,
)
from report_agent.evidence.index import NormalizedEvidenceIndex
from report_agent.evidence.models import CandidateEvidenceSet
from report_agent.evidence.schema_scope import TABLE_PREFIX, table_owner, complete_table_refs


def _digest(value) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class EnterpriseEvidenceRetriever:
    def __init__(
        self,
        index: NormalizedEvidenceIndex,
        manifests: Mapping[str, str | Path],
        *,
        retrieval_budget: int,
        mapping_refs=(),
        skill_refs=(),
        probe_refs=(),
        repeated_name_cap: int = 3,
        table_budget: int = 16,
        max_schema_records: int = 5000,
    ):
        self.index = index
        self.manifests = {key: Path(value) for key, value in manifests.items()}
        self.retrieval_budget = retrieval_budget
        self.mapping_refs = tuple(sorted(set(mapping_refs)))
        self.skill_refs = tuple(sorted(set(skill_refs)))
        self.probe_refs = tuple(sorted(set(probe_refs)))
        if not isinstance(repeated_name_cap, int) or repeated_name_cap < 1:
            raise ValueError("repeated_name_cap must be positive")
        self.repeated_name_cap = repeated_name_cap
        if type(table_budget) is not int or table_budget < 1:
            raise ValueError('table_budget must be positive')
        if type(max_schema_records) is not int or max_schema_records < 1:
            raise ValueError('max_schema_records must be positive')
        self.table_budget = table_budget
        self.max_schema_records = max_schema_records
        mandatory = len(self.mapping_refs + self.skill_refs + self.probe_refs)
        if not isinstance(retrieval_budget, int) or retrieval_budget <= mandatory:
            raise ValueError("retrieval budget must exceed mandatory evidence count")

    @staticmethod
    def _has_strong_semantic_match(record, clues) -> bool:
        name = record.name.casefold()
        table_terms = set(clues.table_terms)
        if name in table_terms or any(name.endswith(term) for term in table_terms):
            return True
        record_terms = {term.casefold() for term in record.terms}
        record_terms.update(semantic_terms(
            record.name, record.display_name, *record.terms
        ))
        return bool(record_terms & set(clues.terms))

    @staticmethod
    def _score(record, clues) -> int:
        clue_terms = set(clues.terms)
        table_terms = set(clues.table_terms)
        name = record.name.casefold()
        score = 0
        if name in table_terms or any(name.endswith(term) for term in table_terms):
            score += 100
        record_terms = {term.casefold() for term in record.terms}
        record_terms.update(semantic_terms(
            record.name, record.display_name, *record.terms
        ))
        score += 20 * len(record_terms & clue_terms)
        for clue in clue_terms:
            if len(clue) >= 2 and (
                clue in record.display_name.casefold() or clue in name
            ):
                score += 5
        strong_semantic_match = EnterpriseEvidenceRetriever._has_strong_semantic_match(
            record, clues
        )
        receivable_clues = {"应收", "receivables", "receivable", "账龄"}
        ar_identifier = record.ref_id.casefold()
        if score and clue_terms.intersection(receivable_clues) and (
            ".ar." in ar_identifier or "schema:u9:table:ar_" in ar_identifier
        ):
            score += 40
        if strong_semantic_match and record.ref_id.startswith("schema:u9:table:"):
            score += 80
        elif strong_semantic_match and record.ref_id.startswith("schema:u9:column:"):
            score += 70
        if score and not record.parent_ref:
            score += 30
        return score

    def retrieve(self, report_id: str, request_text: str) -> CandidateEvidenceSet:
        if report_id not in self.manifests:
            raise ValueError("unknown report manifest")
        clues = build_report_clues(self.manifests[report_id], request_text)
        if clues.report_id != report_id:
            raise ValueError("report manifest identity drift")
        return self._rank(report_id, clues)

    def _rank(self, report_id: str, clues: ReportClues, *, required_table_refs=()) -> CandidateEvidenceSet:
        if self.index.config.get('origin') == 'live-u9-catalog':
            if self.index.config.get('live_schema_hash') != self.index.source_hashes.get('u9'):
                raise ValueError('live schema source hash mismatch')
            return self._rank_live_tables(report_id, clues, required_table_refs=required_table_refs)
        if required_table_refs:
            raise ValueError('Required source view tables need a complete live catalog')
        target_records = tuple(
            record for record in self.index.records
            if record.source.casefold() == "u9" and record.ref_id.startswith("schema:u9:")
        )
        scored = {record.ref_id: self._score(record, clues) for record in target_records}
        positive = {ref: score for ref, score in scored.items() if score > 0}
        if not positive:
            raise ValueError("no matching evidence candidates")
        by_ref = {record.ref_id: record for record in target_records}
        for ref, score in tuple(positive.items()):
            for related in by_ref[ref].relation_refs:
                if related not in by_ref:
                    continue
                if (
                    by_ref[related].parent_ref
                    and not self._has_strong_semantic_match(by_ref[related], clues)
                ):
                    continue
                physical_bonus = 50 if (
                    self._has_strong_semantic_match(by_ref[ref], clues)
                    and related.startswith((
                    "schema:u9:table:", "schema:u9:column:"
                    ))
                ) else 0
                positive[related] = max(
                    positive.get(related, 0), max(1, score - 1 + physical_bonus)
                )
        family_slots = {}
        if self.index.config.get('origin') == 'live-u9-catalog':
            # Rank measured field coverage rather than a descriptive table label.
            # Distinct slots count once, so wide extension tables get no width bonus.
            for record in target_records:
                if record.ref_id.startswith('schema:u9:column:') and record.parent_ref:
                    family_slots.setdefault(record.parent_ref, set()).update(
                        semantic_terms(record.name, record.display_name))
            for table, slots in family_slots.items():
                matched = slots & set(clues.terms)
                if matched:
                    coverage_score = 100 * len(matched) + 80 * len(matched & {'balance', 'money'})
                    positive[table] = max(positive.get(table, 0), coverage_score)
        schema_cap = self.retrieval_budget - len(
            self.mapping_refs + self.skill_refs + self.probe_refs
        )

        def family_ref(ref):
            record = by_ref[ref]
            if self.index.config.get('origin') == 'live-u9-catalog':
                from report_agent.evidence.schema_scope import table_owner
                owner = table_owner(ref)
                if owner:
                    return owner
            if record.parent_ref:
                return ref
            if ref.startswith("schema:u9:table:"):
                return ref
            physical_tables = tuple(
                related for related in record.relation_refs
                if related.startswith("schema:u9:table:")
            )
            return physical_tables[0] if len(physical_tables) == 1 else ref

        ranked = sorted(positive.items(), key=lambda item: (-item[1], item[0]))
        entity_cap = 0
        if schema_cap >= 6:
            entity_cap = (schema_cap * 4) // 5
            entity_ranked = []
            entity_families = set()
            for item in ranked:
                if by_ref[item[0]].parent_ref:
                    continue
                family = family_ref(item[0])
                if family in entity_families:
                    continue
                entity_ranked.append(item)
                entity_families.add(family)
                if len(entity_ranked) == entity_cap:
                    break
            priority_entity_refs = {item[0] for item in entity_ranked}
            ranked = (
                entity_ranked
                + [item for item in ranked if by_ref[item[0]].parent_ref]
                + [
                    item for item in ranked
                    if not by_ref[item[0]].parent_ref
                    and item[0] not in priority_entity_refs
                ]
            )
        selected = []
        selected_families = set()
        name_counts = {}

        def add(ref):
            family = family_ref(ref)
            if ref in selected or family in selected_families:
                return False
            selected.append(ref)
            selected_families.add(family)
            record = by_ref[ref]
            if record.parent_ref:
                key = record.name.casefold()
                name_counts[key] = name_counts.get(key, 0) + 1
            return True

        def relationship_affinity(ref):
            if not selected:
                return 0
            neighborhood = set(selected)
            for selected_ref in selected:
                selected_record = by_ref[selected_ref]
                if selected_record.parent_ref:
                    neighborhood.add(selected_record.parent_ref)
                neighborhood.update(selected_record.relation_refs)
            record = by_ref[ref]
            candidate_nodes = {ref, *record.relation_refs}
            if record.parent_ref:
                candidate_nodes.add(record.parent_ref)
            return len(candidate_nodes & neighborhood)

        def searchable_terms(ref):
            record = by_ref[ref]
            return {
                *(value.casefold() for value in (
                    record.name, record.display_name, *record.terms
                )),
                *semantic_terms(record.name, record.display_name, *record.terms),
                *family_slots.get(ref, ()),
            }

        priority_terms = (
            "应收", "账龄", "到期", "日期", "客户", "币种", "收款", "区域",
            "国家", "receivables", "aging", "due", "customer", "currency",
            "payment", "region", "country", "nation",
        )
        if family_slots:
            # Preserve a compact processed-balance candidate alongside base tables.
            # This is retrieval diversity, not authorization of business equivalence.
            processed = [ref for ref, slots in family_slots.items()
                         if self.index.config.get('object_types', {}).get(ref) == 'view'
                         and {'balance', 'money'} <= (slots & set(clues.terms))
                         and len(slots & set(clues.terms)) >= 4]
            if processed:
                if 'receivable_balance' in clues.terms:
                    debt_views = [ref for ref in processed if 'receivable_balance' in family_slots[ref]]
                    if debt_views:
                        processed = debt_views
                best = min(processed, key=lambda ref: (
                    -positive.get(ref, 0),
                    sum(record.parent_ref == ref for record in target_records), ref))
                add(best)
        for term in priority_terms:
            if len(selected) == schema_cap:
                break
            if term not in set(clues.terms):
                continue
            match = next((
                ref for ref, _ in sorted(
                    positive.items(),
                    key=lambda item: (
                        -relationship_affinity(item[0]), -item[1], item[0]
                    ),
                )
                if family_ref(ref) not in selected_families
                if term in searchable_terms(ref)
            ), None)
            if match:
                add(match)
            if len(selected) == schema_cap:
                break
        rank_position = {ref: index for index, (ref, _) in enumerate(ranked)}
        rank_score = dict(ranked)

        def choose_next(*, entities_only=False):
            eligible = []
            for ref, _ in ranked:
                if ref in selected or family_ref(ref) in selected_families:
                    continue
                record = by_ref[ref]
                if entities_only and record.parent_ref:
                    continue
                key = record.name.casefold()
                if record.parent_ref and name_counts.get(key, 0) >= self.repeated_name_cap:
                    continue
                eligible.append(ref)
            if not eligible:
                return None
            return min(eligible, key=lambda value: (
                -relationship_affinity(value),
                -rank_score[value],
                rank_position[value],
                value,
            ))

        if entity_cap:
            selected_entity_count = sum(
                not by_ref[ref].parent_ref for ref in selected
            )
            while len(selected) < schema_cap and selected_entity_count < entity_cap:
                ref = choose_next(entities_only=True)
                if ref is None:
                    break
                add(ref)
                selected_entity_count += 1
        while len(selected) < schema_cap:
            ref = choose_next()
            if ref is None:
                break
            add(ref)
        schema_refs = tuple(selected)
        if self.index.config.get('origin') == 'live-u9-catalog':
            # The retrieval budget selects families, never amputates a table schema.
            from report_agent.evidence.schema_scope import observation_dependency_closure
            schema_refs = observation_dependency_closure(
                tuple(record.ref_id for record in self.index.records), schema_refs,
                self.index.config.get('runtime_observations'),
                self.index.config.get('live_schema_hash'))
        schema_hash = _digest({
            key: value for key, value in self.index.source_hashes.items()
            if key in {"u8", "u9"}
        })
        corpus_hash = _digest({
            "index_hash": self.index.index_hash,
            "manifest_hash": clues.manifest_hash,
            "budget": self.retrieval_budget,
            "mapping_refs": self.mapping_refs,
            "skill_refs": self.skill_refs,
            "probe_refs": self.probe_refs,
            "repeated_name_cap": self.repeated_name_cap,
        })
        return CandidateEvidenceSet(
            report_id, schema_hash, corpus_hash, schema_refs, self.mapping_refs,
            self.skill_refs, self.probe_refs, self.retrieval_budget,
        )

    def complete_schema_refs(self, candidates, selected_refs):
        if self.index.config.get('origin') != 'live-u9-catalog':
            return tuple(selected_refs)
        from report_agent.evidence.schema_scope import observation_dependency_closure
        result = observation_dependency_closure(
            candidates.schema_refs, selected_refs,
            self.index.config.get('runtime_observations'),
            self.index.config.get('live_schema_hash'))
        if len(result) > self.max_schema_records:
            raise ValueError('complete live schema exceeds context record limit; narrow tables explicitly')
        return result

    def _ordered_live_tables(self, tables, scores, clues, *, required_table_refs=()):
        """Reserve source-population candidates, never assert physical equivalence."""
        ranked = [ref for ref, score in sorted(scores.items(), key=lambda x: (-x[1], x[0]))
                  if score > 0]
        selected = []
        def add(ref):
            if ref not in selected and len(selected) < self.table_budget:
                selected.append(ref)
        if required_table_refs:
            if (len(required_table_refs)!=len(set(required_table_refs))
                    or not set(required_table_refs)<=set(tables)
                    or len(required_table_refs)>self.table_budget):
                raise ValueError('Required source view tables exceed the frozen catalog or table budget')
            for ref in sorted(required_table_refs):add(ref)
        for ref in ranked:
            name = tables[ref].name.replace('[', '').replace(']', '').split('.')[-1].casefold()
            if name in clues.table_terms:
                add(ref)
        concepts = ('purchase_order', 'sales_order', 'delivery', 'bom', 'inventory',
                    'invoice', 'receipt', 'cost')
        for concept in concepts:
            if concept not in clues.terms:
                continue
            candidates = [ref for ref in ranked if concept in semantic_terms(
                tables[ref].name, tables[ref].display_name, *tables[ref].terms)]
            candidates.sort(key=lambda ref: (
                tables[ref].name.casefold().endswith('_trl'),
                self.index.config.get('object_types', {}).get(ref) == 'view',
                bool(re.search(r'(?:line|lines|detail|details)(?:_trl)?$', tables[ref].name.casefold())),
                -scores[ref], ref))
            for ref in candidates[:2]:
                add(ref)
        for ref in ranked:
            add(ref)
        return tuple(selected)

    def _rank_live_tables(self, report_id, clues, *, required_table_refs=()):
        # Score relevance at table level; columns inform ranking but are never top-k cut.
        physical = {r.ref_id: r for r in self.index.records
                    if r.source.casefold() == 'u9' and table_owner(r.ref_id)}
        tables = {ref: r for ref, r in physical.items() if ref.startswith(TABLE_PREFIX)}
        scores = {ref: self._score(record, clues) for ref, record in tables.items()}
        for ref, record in physical.items():
            owner = table_owner(ref)
            if owner in scores:
                scores[owner] = max(scores[owner], self._score(record, clues))
        selected = self._ordered_live_tables(tables, scores, clues, required_table_refs=required_table_refs)
        if not selected:
            raise ValueError('no matching evidence candidates')
        from report_agent.evidence.schema_scope import observation_dependency_closure
        refs = observation_dependency_closure(
            tuple(physical), selected, self.index.config.get('runtime_observations'),
            self.index.config.get('live_schema_hash'))
        if len(refs) > self.max_schema_records:
            raise ValueError('complete live schema exceeds context record limit; narrow tables explicitly')
        if required_table_refs and sum(ref.startswith(TABLE_PREFIX) for ref in refs)>self.table_budget:
            raise ValueError('Required source view closure exceeds complete table budget')
        schema_hash = _digest({k:v for k,v in self.index.source_hashes.items() if k in {'u8','u9'}})
        corpus = dict(index_hash=self.index.index_hash, manifest_hash=clues.manifest_hash,
            selection_policy='table-complete-population-v2', table_budget=self.table_budget,
            max_schema_records=self.max_schema_records, mapping_refs=self.mapping_refs,
            skill_refs=self.skill_refs, probe_refs=self.probe_refs)
        if required_table_refs:
            corpus.update(required_table_refs=sorted(required_table_refs),selection_policy='source-view-required-families-v1')
        corpus_hash = _digest(corpus)
        return CandidateEvidenceSet(report_id, schema_hash, corpus_hash, refs, self.mapping_refs,
                                    self.skill_refs, self.probe_refs, self.retrieval_budget)

    def retrieve_dataset(self, report_id: str, dataset, *, request_text: str = '', required_table_refs=()) -> CandidateEvidenceSet:
        return self._rank(report_id, self.dataset_clues(report_id,dataset,request_text=request_text),
                          required_table_refs=required_table_refs)

    @staticmethod
    def dataset_clues(report_id: str, dataset, *, request_text: str = ''):
        """Retrieve from private SQL identifiers without serializing the SQL body."""
        if getattr(dataset, "kind", "") != "sql" or not getattr(dataset, "source_sql", ""):
            raise ValueError("dataset retrieval requires a SQL dataset")
        raw_values = (
            dataset.name,
            *dataset.parameters,
            *dataset.table_refs,
            dataset.source_sql,
            request_text,
        )
        terms = set()
        for value in raw_values:
            terms.update(token.casefold() for token in ASCII_TOKEN.findall(value))
            terms.update(term for term in DOMAIN_TERMS if term in value)
            terms.update(semantic_terms(value))
        terms.difference_update(STOP_TERMS)
        if getattr(dataset,'connection_name',''):
            # A source named database may carry implicit company scope. Target
            # organization metadata is a discovery candidate, never an asserted
            # company-code mapping.
            terms.add('organization')
        table_terms = {
            table.replace("[", "").replace("]", "").split(".")[-1].casefold()
            for table in dataset.table_refs
        }
        metadata_hash = _digest({
            "dataset_id": dataset.dataset_id,
            "name": dataset.name,
            "sql_sha256": dataset.sql_sha256,
            "parameters": dataset.parameters,
            "table_refs": dataset.table_refs,
            "request_text_sha256": hashlib.sha256(request_text.encode()).hexdigest(),
        })
        clues = ReportClues(
            report_id=report_id,
            manifest_hash=metadata_hash,
            source_hash=dataset.sql_sha256,
            terms=tuple(sorted(terms)),
            table_terms=tuple(sorted(term for term in table_terms if term)),
        )
        return clues

    def select_catalog_tables(self, report_id, dataset, *, request_text=''):
        """Select measured table names before bounded full-field collection."""
        clues=self.dataset_clues(report_id,dataset,request_text=request_text)
        tables={r.ref_id:r for r in self.index.records
                if r.source.casefold()=='u9' and r.ref_id.startswith(TABLE_PREFIX)}
        scores={ref:self._score(record,clues) for ref,record in tables.items()}
        selected=self._ordered_live_tables(tables,scores,clues)
        if not selected:raise ValueError('no matching evidence candidates')
        return selected
