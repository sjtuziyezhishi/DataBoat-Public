"""Shared admission budget across all roles, retries and Evidence revisions.

A completed invocation can cross the threshold: the CLI has no exact total-token
reservation API. Usage is retained and subsequent calls are denied. Unknown paid
usage stops admission rather than being treated as zero.
"""
from report_agent.agents.base import DeterministicHardFailure


class TokenBudgetClient:
    def __init__(self, client, limit):
        if type(limit) is not int or limit <= 0:
            raise ValueError('Positive total token admission limit required')
        self.client = client
        self.config = client.config
        self.limit = limit
        self.used = 0
        self.unknown_usage = False

    def invoke(self, *args, **kwargs):
        if self.unknown_usage or self.used >= self.limit:
            error = DeterministicHardFailure('Shared total token admission budget exhausted or usage unknown')
            error.usage_complete = True  # no model invocation for this rejection
            error.attempts = 0
            raise error
        try:
            result = self.client.invoke(*args, **kwargs)
        except Exception as error:
            usages = getattr(error, 'usages', ())
            self.used += sum(u.total_tokens for u in usages)
            if getattr(error, 'usage_complete', False) is not True:
                self.unknown_usage = True
            raise
        self.used += result.usage.total_tokens
        return result
