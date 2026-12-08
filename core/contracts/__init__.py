"""Cross-application result vocabulary; absence is never a successful zero."""
from dataclasses import dataclass
from typing import Any, Literal

@dataclass(frozen=True)
class QueryOutcome:
    status: Literal['success', 'empty', 'partial', 'failed', 'not_executed']
    columns: tuple[str, ...] = ()
    rows: tuple[tuple[Any, ...], ...] = ()
    executed: bool = False
    issues: tuple[str, ...] = ()

    def __post_init__(self):
        if self.status not in {'success', 'empty', 'partial', 'failed', 'not_executed'}:
            raise ValueError('Unknown outcome status')
        if self.status in {'success', 'empty', 'partial'} and not self.executed:
            raise ValueError('Execution receipt required for result status')
        if self.status == 'not_executed' and (self.executed or self.rows):
            raise ValueError('Not executed cannot contain results')
        if self.status == 'empty' and self.rows:
            raise ValueError('Empty result must contain zero rows')
        if self.status == 'success' and not self.rows:
            raise ValueError('Zero rows must be explicitly empty')
        if len(set(self.columns)) != len(self.columns) or any(len(row) != len(self.columns) for row in self.rows):
            raise ValueError('Output columns and row widths must agree')
