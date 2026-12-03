"""Background worker: runs the app's recurring work on its own instead of waiting for a button
click or a hand-wired cron job. See runner.py for how a tick works, jobs.py for what runs, and
BACKLOG.md for the phased plan (this package is Phase A: the free and cheap jobs).

Run it with `python -m pmo_agents.worker --loop` (a long-lived service) or `--once` (one tick,
for a platform cron).
"""
