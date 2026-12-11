# Ledger storage notes

PostgreSQL 16. Schema changes ship as numbered migrations with a rollback.
The invoices table is partitioned by month; account_id is the partition key.
