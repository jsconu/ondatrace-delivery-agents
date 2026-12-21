# Personal snapshot protocol

Use one table per project with columns for record ID, kind, statement, basis, owner, due date, source ID and date, linked IDs, audience, approval and next review. Mark unknowns explicitly. Keep a separate proposed changes table keyed by ID. Never overwrite a promise with a newer forecast.

On refresh, compare by ID and source version. Skip exact repeats. Surface conflicting or older versions for review. List follow-ups due as of the review date. Preserve open items even if a source no longer mentions them. Record rejection only in the user's private draft.

Show the difference and ask which changes to accept. Apply only those approved, then provide a dated Markdown snapshot for the user to save and bring back. Check each included item against the approved selection. A private snapshot never doubles as a portfolio export. For a portfolio handoff, prepare a separate minimum summary from explicitly approved facts, omitting private links and comments. No storage or transmission is implied.
