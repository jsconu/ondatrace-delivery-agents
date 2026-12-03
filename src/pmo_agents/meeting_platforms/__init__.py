"""Automatic meeting transcripts from Zoom, Webex and Google Meet.

Most of what Ondatrace finds comes from meetings, so transcripts must arrive on their own: each person
connects their meeting account once, and the worker pulls finished transcripts on a schedule
(worker/jobs.py: meeting_platform_sync). Every transcript enters through meeting_agent.tools
.stage_meeting -- the same path Teams transcripts take -- as a personal source of the person who
connected it, so the existing privacy rules, analysis and Today review apply unchanged.

Each provider has one adapter honoring base.MeetingPlatformClient; tools.py holds everything that
touches the database (encrypted tokens, the per-organization opt-in, resumable paging).
"""
