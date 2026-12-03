"""Add an isolated fictional workspace to an existing account; never reset accounts.

No connector credentials, notifications, model calls or externally executed changes.
The caller owns the transaction. Reruns preserve every edit made during a demo.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from uuid import UUID, uuid4, uuid5

from pmo_agents.decisions import create_decision
from pmo_agents.entitlements import grant_entitlement
from pmo_agents import portfolio_reviews
from pmo_agents.state_change_proposals import create_state_change_proposal

NAME = "Ondatrace Demo (sample data)"
NAMESPACE = UUID("1272909f-14ac-4fc5-b2b1-5b78e8878072")


def seed(conn, email: str, *, today: date | None = None) -> dict:
    email = email.strip().lower()
    users = conn.execute("SELECT id FROM users WHERE lower(email)=%s", (email,)).fetchall()
    if len(users) != 1:
        raise ValueError("An unambiguous existing account is required; no account was created.")
    user = str(users[0]["id"])
    org = str(uuid5(NAMESPACE, user + ":account-demo-v1"))
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (org,))
        prior = conn.execute("SELECT name FROM orgs WHERE id=%s", (org,)).fetchone()
        if prior:
            member = conn.execute("SELECT is_owner FROM user_orgs WHERE org_id=%s AND user_id=%s", (org,user)).fetchone()
            if prior["name"] != NAME or not member or not member["is_owner"]:
                raise ValueError("Existing workspace identity differs; refusing to modify it.")
            return inspect(conn, org, reused=True)
        conn.execute("INSERT INTO orgs(id,name,is_pilot,billing_exempt,automation_enabled) "
                     "VALUES (%s,%s,false,true,false)", (org,NAME))
        conn.execute("INSERT INTO user_orgs(org_id,user_id,is_owner,work_role) VALUES (%s,%s,true,'leader')", (org,user))
        for agent in ("intake","backlog_ba","status","risk","comms","portfolio","project_signals","retrospective","task_updates","digest"):
            grant_entitlement(conn,org,agent)
        today = today or datetime.now(timezone.utc).date()
        start = today + timedelta(days=7)
        projects, tasks, refs = [], [], []
        stories = [
            ("Vendor Integration [demo]", "amber", "Vendor test environment is late; review the testing date before confirming cutover.",
             ["Vendor integration testing", "Vendor security sign-off", "API mapping complete"]),
            ("Customer Launch [demo]", "red", "The launch rehearsal depends on vendor testing; confirm the customer commitment.",
             ["Customer cutover rehearsal", "Customer go-live", "Support readiness checklist"]),
            ("Team Enablement [demo]", "green", "Training content is ready. Assign the remaining rehearsal owner.",
             ["Training rehearsal", "Publish training guide", "Complete facilitator briefing"]),
        ]
        for index,(name,health,summary,titles) in enumerate(stories):
            due = start + timedelta(days=3+index)
            pid = str(conn.execute("INSERT INTO projects(org_id,project_name,status,operating_mode,sponsor,"
                "problem_statement,objectives,target_completion_date) VALUES (%s,%s,'finalized','coaching',"
                "'Fictional PMO sponsor',%s,%s::jsonb,%s) RETURNING id",
                (org,name,"Fictional demonstration only. "+summary,json.dumps(["Protect shared commitments","Review changes with evidence"]),due)).fetchone()["id"])
            projects.append(pid)
            conn.execute("INSERT INTO project_members(project_id,user_id,role,added_by) VALUES (%s,%s,'manager','account-demo')", (pid,user))
            project_tasks=[]
            for j,title in enumerate(titles):
                tid = str(conn.execute("INSERT INTO tasks(project_id,title,owner,status,due_date) VALUES (%s,%s,%s,%s,%s) RETURNING id",
                    (pid,title,"Demo project team" if index!=2 or j else None,"done" if j==2 else "in_progress",due)).fetchone()["id"])
                project_tasks.append(tid)
            tasks.append(project_tasks)
            conn.execute("INSERT INTO project_milestones(project_id,name,target_date,owner,status) VALUES (%s,%s,%s,'Demo project team','in_progress')",
                (pid,"Release readiness [demo]",due))
            conn.execute("INSERT INTO status_reports(project_id,overall_status,accomplishments,blockers,narrative_summary,confidence) "
                "VALUES (%s,%s,%s::jsonb,%s::jsonb,%s,'sample data')",
                (pid,health,json.dumps([titles[2]]),json.dumps([summary] if health!='green' else []),"SAMPLE DATA — "+summary))
            body = "Fictional demo update: " + summary
            mid = str(conn.execute("INSERT INTO inbox_messages(org_id,source,author,body) VALUES (%s,'manual','Demo scenario (fictional)',%s) RETURNING id",(org,body)).fetchone()["id"])
            refs.append([{"inbox_message_id":mid,"source_body_hash":hashlib.sha256(body.encode()).hexdigest(),"excerpt":body}])
            create_state_change_proposal(conn,org_id=org,project_id=pid,target_type="task",target_id=project_tasks[0],
                field_name="owner" if index==2 else "due_date",current_value=None if index==2 else due.isoformat(),
                proposed_value="Demo training coordinator" if index==2 else (due+timedelta(days=14 if index==0 else 7)).isoformat(),
                rationale="SAMPLE DATA — "+summary,inbox_message_id=mid,evidence_refs=refs[-1],proposed_by="demo_seed",confidence=0.85)
            if health!='green':
                conn.execute("INSERT INTO risk_register(project_id,risk_key,risk_description,category,severity,evidence,first_detected_date,suggested_action) "
                    "VALUES (%s,%s,%s,'schedule',%s,%s::jsonb,%s,%s)",
                    (pid,"demo-schedule-"+str(index),"SAMPLE DATA — "+summary,"high" if health=='red' else "medium",json.dumps(refs[-1]),today,"Review the proposed date and confirm dependent commitments."))
        conn.execute("INSERT INTO task_dependencies(task_id,depends_on_task_id) VALUES (%s,%s)",(tasks[1][0],tasks[0][0]))
        decision = create_decision(conn,org_id=org,project_id=projects[1],decision_text="SAMPLE DATA — Require vendor testing evidence before confirming customer cutover.",
            actor="Fictional PMO director",actor_role="Demo scenario",rationale="Retain the decision across PM handoffs.",evidence_refs=refs[1])
        conn.execute("INSERT INTO follow_up_reviews(org_id,project_id,entity_type,entity_id,review_at,reason,created_by,evidence_refs,"
            "requested_by_user_id,assigned_to_user_id,coordination_state,context_project_ids) "
            "VALUES (%s,%s,'decision',%s,%s,'SAMPLE DATA — Confirm vendor readiness and the customer commitment.',%s,%s::jsonb,%s,%s,'assigned',%s::jsonb)",
            (org,projects[1],decision,datetime.now(timezone.utc)+timedelta(days=2),user,json.dumps(refs[1]),user,user,json.dumps(projects[:2])))
        review = portfolio_reviews.prepare(conn,org,user,str(uuid4()),today.isoformat(),(today+timedelta(days=6)).isoformat(),title="Sample portfolio review — fictional data")
        portfolio_reviews.publish(conn,org,user,str(review["id"]),review["snapshot_hash"],str(uuid4()),confirmed=True)
        return inspect(conn,org,reused=False)


def inspect(conn, org: str, *, reused: bool) -> dict:
    row = conn.execute("SELECT name,automation_enabled FROM orgs WHERE id=%s",(org,)).fetchone()
    projects = conn.execute("SELECT id,project_name FROM projects WHERE org_id=%s ORDER BY project_name",(org,)).fetchall()
    return {"org_id":org,"name":row["name"],"reused":reused,"automation_enabled":row["automation_enabled"],
        "projects":[p["project_name"] for p in projects],
        "tasks":conn.execute("SELECT count(*) AS n FROM tasks t JOIN projects p ON p.id=t.project_id WHERE p.org_id=%s",(org,)).fetchone()["n"],
        "proposals":conn.execute("SELECT count(*) AS n FROM state_change_proposals WHERE org_id=%s",(org,)).fetchone()["n"],
        "published_reviews":conn.execute("SELECT count(*) AS n FROM portfolio_review_revisions WHERE org_id=%s AND published_at IS NOT NULL",(org,)).fetchone()["n"],
        "web_path":f"/orgs/{org}/today"}
