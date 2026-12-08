"""Synthetic test source. Values are invented; money is integer cents."""
from pathlib import Path
from contextlib import closing
import sqlite3


def _local_path(path):
    value=str(path)
    if '://' in value or value.startswith(('\\\\','//')):
        raise ValueError('only local synthetic SQLite paths allowed')
    p=Path(path).resolve()
    if p.suffix!='.sqlite':raise ValueError('synthetic source must end with .sqlite')
    return p


def create_fixture(path):
    p=_local_path(path)
    # Exclusive creation prevents replacing an existing database or unrelated file.
    with p.open('xb'):
        pass
    with closing(sqlite3.connect(p)) as c:
        c.executescript('''
            PRAGMA foreign_keys=ON;
            CREATE TABLE receivables (
                id TEXT PRIMARY KEY, customer_id TEXT NOT NULL,
                balance_cents INTEGER NOT NULL, currency TEXT NOT NULL,
                sailing_date TEXT);
            CREATE TABLE payment_plans (
                id TEXT PRIMARY KEY, receivable_id TEXT NOT NULL REFERENCES receivables(id),
                planned_cents INTEGER NOT NULL, due_date TEXT NOT NULL);
            INSERT INTO receivables VALUES
                ('SYN-R1','SYN-C1',1000000,'CNY','2026-09-01'),
                ('SYN-R2','SYN-C2',1000000,'CNY',NULL);
            INSERT INTO payment_plans VALUES
                ('SYN-P11','SYN-R1',300000,'2026-10-01'),
                ('SYN-P12','SYN-R1',300000,'2026-11-01'),
                ('SYN-P13','SYN-R1',400000,'2026-12-01'),
                ('SYN-P21','SYN-R2',300000,'2026-10-01'),
                ('SYN-P22','SYN-R2',300000,'2026-11-01'),
                ('SYN-P23','SYN-R2',400000,'2026-12-01');
        ''')
    return p


def evaluate_fixture(path):
    p=_local_path(path)
    with closing(sqlite3.connect(p.as_uri()+'?mode=ro',uri=True)) as c:
        scalar=lambda sql:c.execute(sql).fetchone()[0]
        return {'data_classification':'synthetic_only','upstream_runtime_exercised':False,
            'receivable_total_cents':scalar('SELECT SUM(balance_cents) FROM receivables'),
            'fanout_total_cents':scalar('SELECT SUM(r.balance_cents) FROM receivables r JOIN payment_plans p ON p.receivable_id=r.id'),
            'distinct_amount_total_cents':scalar('SELECT SUM(DISTINCT r.balance_cents) FROM receivables r JOIN payment_plans p ON p.receivable_id=r.id'),
            'plan_total_cents':scalar('SELECT SUM(planned_cents) FROM payment_plans'),
            'missing_sailing_dates':scalar('SELECT COUNT(*) FROM receivables WHERE sailing_date IS NULL'),
            'negative_controls':'fanout and monetary DISTINCT are deliberately wrong baselines, not candidate SQL'}
