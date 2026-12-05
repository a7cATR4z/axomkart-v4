# Owner decision: IGST Slice A retry policy

Date: 2026-12-05

The owner reviewed the standalone IGST sales and sales-returns design, revision 7, and accepted Decision 9 option A for Slice A: keep the acting user's authorization ahead of idempotency replay, check the bill before approver standing and PIN on a new execution, and perform the approver checks only for a first execution. A committed exact retry must replay without requiring the approver PIN again.

The owner authorized implementation in the isolated `codex/igst-schema-inventory` branch. This decision covers the retry and void idempotency slice only. It does not approve an IGST schema migration or other sales tax implementation.
