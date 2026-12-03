# Founder and operator privacy boundary

This is a mandatory release gate, not a UI preference. Platform operators must not access tenant workspace content, including names of organizations, projects, spaces, sources, assistants, documents, findings, risks, decisions, messages, transcripts, evidence or raw customer-specific errors. An operator account must not enter a tenant workspace even if a membership exists; use a separate non-operator test account and synthetic data.

Allowed: minimum necessary billing/contact information, aggregate usage counts, content-free fixed-category health metrics, and explicitly customer-initiated support communications (never automatically attach tenant content). Treat support text as restricted and do not use it for product learning without separate permission. Prefer anonymous aggregate reporting; avoid per-customer activity trails or small-cohort disclosures.

Engineering and AI agents: never query live customer workspace rows, read raw production logs, export customer content, or use it for fixtures, benchmarks, prompts, PRs or improvement jobs. Use synthetic canaries and sanitized, maintainer-reviewed reports. Fail closed, use allowlisted output fields and fixed labels, and test both direct HTTP access and all diagnostic/notification outputs for leakage. Do not log customer-defined names, identifiers, arbitrary exception strings or source content.

Release checklist: verify operator denial on workspace routes, redact operator dashboard and assistant audit views, check feedback and support paths, validate worker notifications and platform logs, and check historical retention/backups and database/IAM permissions. Do not claim zero-knowledge or absolute owner exclusion while a founder can change deployments or access database credentials/keys. Separate production administration and key custody before making that claim. Do not remove recovery access or alter production credentials without a tested continuity plan.

Product improvements and analytics must follow this policy; changes weakening it require explicit owner review and security tests.
