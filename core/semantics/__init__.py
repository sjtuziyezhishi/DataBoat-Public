"""Versioned scoped knowledge, with no implicit feedback-to-approval conversion."""
from .store import KnowledgeStore
from .service import SemanticRepository, validate_context

__all__ = ['KnowledgeStore', 'SemanticRepository', 'validate_context']
