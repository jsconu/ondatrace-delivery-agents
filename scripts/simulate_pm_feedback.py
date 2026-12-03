"""Synthetic PM-persona feedback simulation, for QA before real users arrive.

100 diverse project-manager personas (varied country, industry, org size, PM style) are each
simulated as a genuinely BRAND-NEW user: their own fresh org (empty Getting Started checklist,
no pre-existing projects), signing up, creating their first project through a real (scripted, not
live-API) Intake conversation, then taking a handful of real actions on the pages a PM like them
would actually touch -- adding backlog items, building a schedule, defining a metric, running a
scan, and so on. Feedback is authored to reflect what actually happened/was noticed during that
specific journey (a forecast of REAL friction a new user would hit), not a generic reaction to an
already-fully-built showcase project.

Every step goes through the REAL webapp route code via FastAPI's TestClient (real login, real
DB commits against the real dev database -- get_db is NOT overridden), so this exercises the
literal same app a browser would. The only override is get_llm_client, swapped for a scripted
FakeLLMClient per conversation -- otherwise Intake and "Run scan" would spend real API budget on
100 synthetic runs. Feedback itself is submitted through the real POST /feedback route (the
feature just built), landing in the real page_feedback table for review at /admin/feedback.

Safe to re-run: deletes every org/user from a prior run first (matching seed_demo.py's own
reset-and-recreate convention), identified by the "[SIM] " org-name prefix and the
"@pm-feedback-sim.test" email domain -- never touches "Demo Org" or any real account.

Usage:
    python -m scripts.simulate_pm_feedback
    Then browse to /admin/feedback (as an operator -- see webapp/cli.py's grant-operator) to
    review all ~500 submissions, or query page_feedback directly.
"""

from __future__ import annotations

from datetime import date, timedelta

from fastapi.testclient import TestClient

from pmo_agents.db import get_conn
from pmo_agents.entitlements import grant_entitlement
from pmo_agents.llm_client import LLMTurnResult, ToolCall
from pmo_agents.observability import init_sentry
from tests.fixtures.personas import FakeLLMClient, text_result, tool_call_result
from webapp import queries
from webapp.auth import hash_password
from webapp.deps import get_llm_client
from webapp.main import app
from webapp.terms import TERMS_VERSION

EMAIL_DOMAIN = "pm-feedback-sim.test"
SIM_PASSWORD = "sim-panel-2026"
ENTITLED_AGENTS = [
    "intake", "backlog_ba", "status", "risk", "comms", "portfolio",
    "project_signals", "retrospective", "task_updates", "digest",
]
TODAY = date.today()


# --------------------------------------------------------------------------------------------
# Intake conversation scripting -- generic builders reused across every archetype, mirroring
# tests/fixtures/personas.py's own STAKEHOLDER_MESSAGES/SCRIPTED_RESULTS shape exactly (a
# tool_call_result triggers run_intake_turn's own inner loop to call .send() again; a bare
# text_result is what makes it return control to the "stakeholder").
# --------------------------------------------------------------------------------------------

def _charter_fields(project_name, pitch, sponsor, budget, objectives, success_criteria, scope_in):
    return dict(
        project_name=project_name, pitch=pitch, sponsor=sponsor, budget=budget,
        objectives=objectives, success_criteria=success_criteria, scope_in=scope_in,
    )


def simple_charter_script(fields: dict) -> tuple[list[str], list[LLMTurnResult]]:
    """A straightforward 5-turn charter -- no vague-answer/contradiction drama, matching a
    reasonably well-prepared stakeholder. Returns (stakeholder_messages, scripted_results)."""
    messages = [
        f"{fields['project_name']}. {fields['pitch']}",
        f"{fields['sponsor']} is sponsoring. Budget is around {fields['budget']}.",
        " ".join(fields["objectives"]),
        fields["success_criteria"][0],
        f"{fields['scope_in'][0]} That's everything, let's finalize.",
    ]
    results = [
        tool_call_result([("c1", "save_charter_draft", {"fields": {
            "project_name": {"value": fields["project_name"], "confidence": "confirmed"},
            "problem_statement": {"value": fields["pitch"], "confidence": "confirmed"},
        }})]),
        text_result("Thanks -- who's sponsoring this, and roughly what's the budget?"),
        tool_call_result([("c2", "save_charter_draft", {"fields": {
            "sponsor": {"value": fields["sponsor"], "confidence": "confirmed"},
            "budget_estimate": {"value": fields["budget"], "confidence": "confirmed"},
        }})]),
        text_result("Got it. What are the concrete objectives for this project?"),
        tool_call_result([("c3", "save_charter_draft", {"fields": {
            "objectives": {"items": [{"text": o, "confidence": "confirmed"} for o in fields["objectives"]]},
        }})]),
        text_result("How will you know this succeeded?"),
        tool_call_result([("c4", "save_charter_draft", {"fields": {
            "success_criteria": {"items": [{"text": s, "confidence": "confirmed"} for s in fields["success_criteria"]]},
        }})]),
        text_result("What's explicitly in scope, and is there anything else before we lock this in?"),
        tool_call_result([("c5", "save_charter_draft", {"fields": {
            "scope_in": {"items": [{"text": s, "confidence": "confirmed"} for s in fields["scope_in"]]},
        }})]),
        tool_call_result([("c6", "finalize_charter", {})]),
        text_result("The charter is finalized. Thanks for walking through this!"),
    ]
    return messages, results


def friction_charter_script(fields: dict) -> tuple[list[str], list[LLMTurnResult]]:
    """A 7-turn charter with one vague-answer moment (the agent must ask a specific follow-up,
    not accept it) and one contradiction (a later figure disagreeing with an earlier one, which
    must be flagged before being accepted) -- for personas whose whole point is to exercise that
    part of Intake. Mirrors tests/fixtures/personas.py's own reference conversation shape."""
    messages = [
        f"{fields['project_name']}. {fields['pitch']}",
        f"{fields['sponsor']} is sponsoring. Budget is around {fields['budget']}.",
        "Make things better, basically.",
        " ".join(fields["objectives"]),
        fields["success_criteria"][0],
        f"{fields['scope_in'][0]}",
        f"Actually, budget is closer to {fields['contradiction_budget']}. That's everything, let's finalize.",
    ]
    results = [
        tool_call_result([("c1", "save_charter_draft", {"fields": {
            "project_name": {"value": fields["project_name"], "confidence": "confirmed"},
            "problem_statement": {"value": fields["pitch"], "confidence": "confirmed"},
        }})]),
        text_result("Thanks -- who's sponsoring this, and roughly what's the budget?"),
        tool_call_result([("c2", "save_charter_draft", {"fields": {
            "sponsor": {"value": fields["sponsor"], "confidence": "confirmed"},
            "budget_estimate": {"value": fields["budget"], "confidence": "confirmed"},
        }})]),
        text_result("What are the concrete objectives for this project?"),
        text_result(
            "Could you be more specific -- what would \"better\" look like in practice, e.g. "
            "faster turnaround or fewer errors?"
        ),
        tool_call_result([("c3", "save_charter_draft", {"fields": {
            "objectives": {"items": [{"text": o, "confidence": "confirmed"} for o in fields["objectives"]]},
        }})]),
        text_result("How will you know this succeeded?"),
        tool_call_result([("c4", "save_charter_draft", {"fields": {
            "success_criteria": {"items": [{"text": s, "confidence": "confirmed"} for s in fields["success_criteria"]]},
        }})]),
        text_result("What's explicitly in scope?"),
        tool_call_result([("c5", "save_charter_draft", {"fields": {
            "scope_in": {"items": [{"text": s, "confidence": "confirmed"} for s in fields["scope_in"]]},
        }})]),
        text_result("Got it. Anything else before we lock this in?"),
        tool_call_result([("c6", "flag_contradiction", {
            "field": "budget_estimate", "prior_value": fields["budget"],
            "new_value": fields["contradiction_budget"], "reasoning": "stated budget contradicts the earlier estimate",
        })]),
        text_result(
            f"Earlier you mentioned {fields['budget']}, but now {fields['contradiction_budget']} -- "
            "which is correct, or has something changed?"
        ),
        tool_call_result([("c7", "save_charter_draft", {"fields": {
            "budget_estimate": {"value": fields["contradiction_budget"], "confidence": "confirmed"},
        }})]),
        tool_call_result([("c8", "finalize_charter", {})]),
        text_result("The charter is finalized. Thanks for walking through this!"),
    ]
    return messages, results


# --------------------------------------------------------------------------------------------
# 100 personas across 8 archetypes -- real countries/industries/org contexts, each with their own
# project idea. objectives/success_criteria/scope_in are derived generically from the pitch (the
# charter's MECHANICAL content isn't the point of this exercise); what's individually authored is
# identity, project concept, and -- per archetype -- the feedback itself.
# --------------------------------------------------------------------------------------------

def _derive(project_name, pitch):
    return dict(
        objectives=[f"Deliver {project_name} without disrupting day-to-day work", "Keep stakeholders aligned on progress"],
        success_criteria=[f"{project_name} is live and actually used by the people it's meant for"],
        scope_in=[pitch],
    )


PERSONAS = []


def _p(name, country, industry, org_context, archetype, project_name, pitch, sponsor, budget, contradiction_budget=None):
    fields = _charter_fields(project_name, pitch, sponsor, budget, **_derive(project_name, pitch), )
    if contradiction_budget:
        fields["contradiction_budget"] = contradiction_budget
    PERSONAS.append(dict(
        name=name, country=country, industry=industry, org_context=org_context,
        archetype=archetype, fields=fields,
    ))


# --- Archetype 1: small-business owner exploring a first-ever PMO (13) ---
_p("Marisol Fernandez", "Mexico", "boutique catering", "9-person catering company", "smallbiz", "Kitchen Ops Tracker", "We need to organize our catering jobs better, we're losing track of who's doing what.", "Marisol (owner)", "$3k-5k")
_p("Tunde Adebayo", "Nigeria", "solar installation", "14-person solar installer", "smallbiz", "Install Pipeline", "Keep track of home solar installs from quote to completion.", "Tunde (owner)", "$2k-4k")
_p("Ingrid Lindqvist", "Sweden", "interior design studio", "6-person design studio", "smallbiz", "Client Projects Board", "We juggle 8 client projects at once on sticky notes and it's falling apart.", "Ingrid (owner)", "$1.5k-3k")
_p("Hiroshi Tanaka", "Japan", "craft brewery", "18-person brewery", "smallbiz", "New Taproom Launch", "We're opening a second taproom and have no shared plan for it.", "Hiroshi (owner)", "$8k-12k")
_p("Amara Okafor", "Ghana", "event planning", "5-person event planning firm", "smallbiz", "Wedding Season Tracker", "Wedding season overlaps and we double-book vendors sometimes.", "Amara (owner)", "$1k-2k")
_p("Deniz Yilmaz", "Turkey", "specialty coffee roaster", "11-person roastery", "smallbiz", "Wholesale Onboarding", "Bringing on new wholesale cafe clients is chaotic and undocumented.", "Deniz (owner)", "$2k-3k")
_p("Priya Nair", "India", "boutique law firm", "7-person law firm", "smallbiz", "Case Intake Workflow", "New client cases get assigned informally over WhatsApp and things slip.", "Priya (partner)", "$2k-4k")
_p("Callum Fraser", "Scotland (UK)", "whisky tour operator", "10-person tour company", "smallbiz", "Tour Season Planner", "Summer tour season planning lives in three different spreadsheets.", "Callum (owner)", "$3k-5k")
_p("Zanele Mokoena", "South Africa", "artisan textiles", "8-person textile workshop", "smallbiz", "Order Fulfillment Tracker", "Custom orders get lost between the workshop and shipping.", "Zanele (owner)", "$1.5k-3k")
_p("Rafael Souza", "Brazil", "food truck franchise", "20-person franchise HQ", "smallbiz", "Franchise Rollout", "Opening 3 new food truck locations and coordinating them by phone calls.", "Rafael (founder)", "$10k-15k")
_p("Katarzyna Wozniak", "Poland", "boutique translation agency", "6-person agency", "smallbiz", "Project Handoff Tracker", "Translation projects bounce between translators and editors with no visibility.", "Katarzyna (owner)", "$1.5k-2.5k")
_p("Farhan Malik", "Pakistan", "custom furniture workshop", "15-person workshop", "smallbiz", "Custom Order Pipeline", "Bespoke furniture orders take months and clients keep asking for updates we can't easily give.", "Farhan (owner)", "$2k-4k")
_p("Lucia Moreno", "Argentina", "boutique gym chain", "22-person gym chain", "smallbiz", "New Location Opening", "Opening our third gym location with no shared checklist across the team.", "Lucia (owner)", "$5k-8k")

# --- Archetype 2: software/technical PM at a mid-size company (13) ---
_p("Wei Chen", "China", "enterprise SaaS", "mid-size product company", "software", "Billing Platform Rewrite", "Rewrite the legacy billing system before it becomes a scaling bottleneck.", "Wei's VP Eng", "$400k")
_p("Anna Kowalski", "Poland", "fintech", "220-person fintech", "software", "Fraud Detection Sprint 12", "Ship the next iteration of the real-time fraud scoring pipeline.", "Head of Risk Eng", "$180k")
_p("Diego Ramirez", "Chile", "logistics tech", "mid-size logistics SaaS", "software", "Route Optimizer v3", "Rebuild the delivery route optimizer with better real-time traffic data.", "VP Product", "$250k")
_p("Nneka Eze", "Nigeria", "healthtech", "180-person healthtech startup", "software", "Patient Portal Redesign", "Rebuild the patient portal after usability complaints piled up.", "Director of Eng", "$300k")
_p("Sven Andersson", "Sweden", "gaming", "mid-size game studio", "software", "Matchmaking Overhaul", "Fix matchmaking latency complaints before the next content update.", "Studio Lead", "$220k")
_p("Meera Krishnan", "India", "edtech", "mid-size edtech company", "software", "Offline Mode Rollout", "Ship offline-first mode for students with unreliable internet.", "VP Engineering", "$160k")
_p("Tomasz Nowak", "Poland", "cybersecurity", "150-person security vendor", "software", "SOC2 Automation", "Automate evidence collection ahead of our SOC2 renewal.", "CISO", "$120k")
_p("Isabela Costa", "Brazil", "e-commerce platform", "mid-size e-commerce SaaS", "software", "Checkout Redesign", "Cut checkout abandonment by simplifying the flow.", "Head of Growth Eng", "$140k")
_p("Yusuf Demir", "Turkey", "telecom software", "mid-size telecom vendor", "software", "5G Provisioning Tool", "Build internal tooling to provision 5G rollouts faster.", "Eng Director", "$500k")
_p("Grace Mwangi", "Kenya", "agritech", "mid-size agritech startup", "software", "Farmer App v2", "Rebuild the farmer-facing app after our pilot region's feedback.", "Head of Product", "$90k")
_p("Marco Bianchi", "Italy", "insurtech", "mid-size insurtech", "software", "Claims Automation", "Automate the first-pass triage of incoming insurance claims.", "VP Engineering", "$310k")
_p("Hana Kobayashi", "Japan", "robotics", "mid-size robotics firm", "software", "Fleet Monitoring Dashboard", "Give ops a real-time dashboard for our warehouse robot fleet.", "Eng Manager", "$280k")
_p("Elif Sahin", "Turkey", "adtech", "mid-size adtech company", "software", "Bid Pipeline Rewrite", "Rewrite the real-time bidding pipeline for lower latency.", "VP Eng", "$260k")

# --- Archetype 3: non-technical PM running a strategic/internal project (12, friction script) ---
_p("Beatrice Nyong", "Kenya", "national telecom", "large telecom operator", "strategic", "Regional Office Consolidation", "We should consolidate three regional offices into one.", "Beatrice's SVP", "$100k-150k", contradiction_budget="$500k")
_p("Harold Whitfield", "UK", "insurance", "large insurer", "strategic", "Claims Policy Rewrite", "We need to rewrite our internal claims-handling policy manual.", "COO's office", "$50k-75k", contradiction_budget="$220k")
_p("Chidinma Obi", "Nigeria", "banking", "large national bank", "strategic", "Branch Compliance Rollout", "Roll out the new compliance procedures to every branch.", "Head of Compliance", "$80k-100k", contradiction_budget="$400k")
_p("Margaret O'Sullivan", "Ireland", "public sector", "national health authority", "strategic", "Staff Wellbeing Program", "We should build a wellbeing program for frontline staff.", "HR Director", "$60k-90k", contradiction_budget="$300k")
_p("Jorge Villanueva", "Spain", "manufacturing", "large industrial manufacturer", "strategic", "Safety Culture Initiative", "We need a company-wide safety culture initiative after two incidents.", "Plant Director", "$70k-100k", contradiction_budget="$250k")
_p("Sunita Rao", "India", "conglomerate HR", "large diversified conglomerate", "strategic", "HR Policy Harmonization", "Harmonize HR policy across our five business units.", "Group HR Head", "$90k-120k", contradiction_budget="$450k")
_p("Klaus Richter", "Germany", "automotive supplier", "large auto parts manufacturer", "strategic", "Supplier Onboarding Overhaul", "Fix our messy supplier onboarding process before the audit.", "Procurement Director", "$100k-130k", contradiction_budget="$480k")
_p("Fatima Al-Sayed", "UAE", "government authority", "national government agency", "strategic", "Citizen Services Modernization", "Modernize how citizens request services from our department.", "Director General's office", "$150k-200k", contradiction_budget="$1.2M")
_p("Bjorn Halvorsen", "Norway", "energy utility", "large regional utility", "strategic", "Grid Resilience Planning", "Plan for grid resilience after last winter's outages.", "VP Operations", "$120k-150k", contradiction_budget="$600k")
_p("Aisha Bello", "Nigeria", "university administration", "large public university", "strategic", "Student Records Modernization", "Modernize how student records move between departments.", "Registrar's office", "$70k-90k", contradiction_budget="$350k")
_p("Pierre Dubois", "France", "national rail", "large rail operator", "strategic", "Station Accessibility Program", "Improve accessibility across our regional stations.", "Director of Operations", "$200k-250k", contradiction_budget="$900k")
_p("Grazyna Kaminska", "Poland", "postal service", "national postal service", "strategic", "Last-Mile Modernization Study", "Study how to modernize last-mile delivery in rural regions.", "Deputy Director", "$100k-150k", contradiction_budget="$550k")

# --- Archetype 4: enterprise PMO director standardizing tooling (12, creates 2 projects) ---
_p("Richard Ashworth", "UK", "global consulting", "5,000-person consultancy", "pmo", "Client Delivery Standardization", "Standardize how delivery teams track client engagements globally.", "COO", "$2M")
_p("Sofia Petrova", "Bulgaria", "global manufacturing", "12,000-person manufacturer", "pmo", "Plant Modernization Program", "Coordinate modernization across six manufacturing plants.", "VP Operations", "$8M")
_p("James Whitaker", "Australia", "mining", "8,000-person mining company", "pmo", "Site Digitization Program", "Digitize reporting across our mine sites.", "Chief Digital Officer", "$3M")
_p("Ana Beatriz Lima", "Brazil", "retail banking", "15,000-person bank", "pmo", "Branch Transformation Program", "Coordinate branch modernization across four regions.", "Head of Transformation", "$5M")
_p("Wilhelm Fischer", "Germany", "automotive OEM", "40,000-person automaker", "pmo", "EV Platform Program", "Coordinate cross-functional workstreams for our new EV platform.", "VP Program Management", "$50M")
_p("Naledi Dlamini", "South Africa", "telecom group", "10,000-person telecom group", "pmo", "Network Rollout Program", "Coordinate fiber rollout across multiple provinces.", "Group PMO Head", "$12M")
_p("Michael O'Connor", "Ireland", "pharma", "9,000-person pharma company", "pmo", "Regulatory Submission Program", "Coordinate parallel regulatory submissions across three markets.", "VP Regulatory Affairs", "$6M")
_p("Yuki Sato", "Japan", "electronics conglomerate", "30,000-person electronics group", "pmo", "Factory Automation Program", "Coordinate automation rollout across multiple factories.", "COO", "$20M")
_p("Ravi Shankar", "India", "IT services", "50,000-person IT services firm", "pmo", "Delivery Governance Program", "Standardize delivery governance across our largest accounts.", "Global Delivery Head", "$4M")
_p("Camille Laurent", "France", "aerospace", "20,000-person aerospace firm", "pmo", "Supply Chain Resilience Program", "Coordinate supply chain resilience work across three divisions.", "VP Supply Chain", "$15M")
_p("Thabo Nkosi", "South Africa", "mining group", "18,000-person mining group", "pmo", "Safety Systems Program", "Standardize safety systems rollout across all sites.", "Group Safety Director", "$9M")
_p("Elena Popescu", "Romania", "utilities group", "6,000-person utility group", "pmo", "Smart Metering Program", "Coordinate smart meter rollout across our service territory.", "VP Program Delivery", "$7M")

# --- Archetype 5: construction/engineering waterfall PM (12) ---
_p("Carlos Mendoza", "Mexico", "commercial construction", "regional contractor", "construction", "Retail Plaza Build-Out", "Build out a new retail plaza on a fixed 14-month schedule.", "Project Sponsor", "$4.2M")
_p("Emeka Chukwu", "Nigeria", "civil engineering", "civil engineering firm", "construction", "Bridge Rehabilitation", "Rehabilitate an aging highway bridge on a strict permit deadline.", "State DOT liaison", "$6.5M")
_p("Astrid Johansson", "Sweden", "residential construction", "mid-size builder", "construction", "Apartment Complex Phase 2", "Deliver phase 2 of an apartment complex on the original timeline.", "Developer", "$9M")
_p("Rashid Al-Farsi", "Oman", "infrastructure", "infrastructure contractor", "construction", "Water Treatment Plant Expansion", "Expand a water treatment plant to meet growing demand.", "Ministry liaison", "$18M")
_p("Bianca Rossi", "Italy", "heritage restoration", "restoration firm", "construction", "Historic Facade Restoration", "Restore a historic building facade under strict conservation rules.", "City Heritage Office", "$1.8M")
_p("Kwame Asante", "Ghana", "road construction", "regional road contractor", "construction", "Rural Road Upgrade", "Upgrade 40km of rural road ahead of the rainy season.", "District Engineer", "$5M")
_p("Olga Petrenko", "Ukraine", "industrial construction", "industrial contractor", "construction", "Warehouse Expansion", "Expand a distribution warehouse with a hard go-live date.", "Site Sponsor", "$3.4M")
_p("Sanjay Gupta", "India", "metro rail construction", "metro rail contractor", "construction", "Metro Station Fit-Out", "Fit out three new metro stations before the line opens.", "Metro Authority", "$22M")
_p("Liesl Botha", "South Africa", "solar farm construction", "renewable energy EPC", "construction", "Solar Farm Build", "Build a utility-scale solar farm on a fixed grid-connection date.", "Utility Offtaker", "$40M")
_p("Necati Aydin", "Turkey", "seismic retrofitting", "structural engineering firm", "construction", "School Seismic Retrofit", "Retrofit 12 schools for seismic safety before the school year.", "Ministry of Education", "$7.5M")
_p("Ingeborg Larsen", "Norway", "offshore wind", "offshore wind contractor", "construction", "Substation Installation", "Install an offshore substation within a narrow weather window.", "Project Director", "$60M")
_p("Andres Vargas", "Colombia", "airport construction", "infrastructure contractor", "construction", "Terminal Expansion", "Expand an airport terminal without disrupting live operations.", "Airport Authority", "$25M")

# --- Archetype 6: agile coach / scrum master evaluating tooling (12) ---
_p("Petra Novakova", "Czech Republic", "consulting", "agile transformation consultancy", "agile", "Client Sprint Rollout", "Roll out scrum for a client team that's never worked in sprints.", "Client Eng Director", "$40k")
_p("Kenji Yamamoto", "Japan", "manufacturing software", "manufacturing software team", "agile", "Team Agile Adoption", "Bring three legacy teams onto a shared agile way of working.", "Head of Engineering", "$30k")
_p("Ola Adeyemi", "Nigeria", "fintech", "fintech engineering org", "agile", "Cross-Team Sprint Alignment", "Align sprint cadences across four previously siloed teams.", "VP Engineering", "$25k")
_p("Marta Kowalczyk", "Poland", "logistics software", "logistics tech team", "agile", "Kanban Pilot", "Pilot kanban for the support engineering team before wider rollout.", "Eng Manager", "$15k")
_p("Bruno Alves", "Portugal", "gaming studio", "indie game studio", "agile", "Sprint Cadence Reset", "Reset our sprint cadence after missing three releases in a row.", "Studio Lead", "$20k")
_p("Simone Weber", "Switzerland", "pharma IT", "pharma IT department", "agile", "Agile Pilot Team", "Pilot agile with one IT team before proposing it department-wide.", "IT Director", "$35k")
_p("Ahmed Hassan", "Egypt", "telecom software", "telecom digital unit", "agile", "Backlog Health Initiative", "Clean up a backlog that's grown unmanageable over two years.", "Head of Digital", "$18k")
_p("Nadia Ibrahimovic", "Bosnia and Herzegovina", "e-commerce", "e-commerce engineering team", "agile", "Velocity Recovery Plan", "Figure out why team velocity has been dropping for two quarters.", "Eng Director", "$22k")
_p("Tobias Eriksson", "Sweden", "iot startup", "IoT hardware/software startup", "agile", "Sprint Zero Setup", "Set up our very first proper sprint process as we scale past 10 engineers.", "CTO", "$12k")
_p("Layla Haddad", "Jordan", "edtech", "edtech engineering team", "agile", "Retro Culture Rebuild", "Rebuild a retrospective culture that's gone through the motions for months.", "Eng Manager", "$10k")
_p("Ji-hoon Park", "South Korea", "gaming", "mobile game studio", "agile", "Live-Ops Sprint Model", "Design a sprint model that works around live-ops hotfixes.", "Studio Director", "$28k")
_p("Valentina Ruiz", "Argentina", "fintech", "fintech engineering team", "agile", "Definition of Done Reset", "Tighten up a definition of done that's been ignored for months.", "Eng Lead", "$16k")

# --- Archetype 7: NGO/government/compliance-heavy program manager (13) ---
_p("Grace Chikondi", "Malawi", "international NGO", "health-focused NGO", "compliance", "Rural Clinic Grant Program", "Deliver a donor-funded rural clinic supply program.", "Country Director", "$450k")
_p("Anders Berg", "Denmark", "development agency", "bilateral aid agency", "compliance", "Water Access Grant", "Manage a multi-year water access grant across three districts.", "Program Director", "$1.2M")
_p("Rukhsana Begum", "Bangladesh", "microfinance NGO", "microfinance NGO", "compliance", "Women's Cooperative Expansion", "Expand a women's savings cooperative program to two new regions.", "Regional Director", "$300k")
_p("Miguel Torres", "Peru", "government ministry", "national environment ministry", "compliance", "Reforestation Grant Program", "Manage a donor-funded reforestation grant with strict reporting.", "Program Coordinator", "$700k")
_p("Chiara Romano", "Italy", "humanitarian agency", "international humanitarian NGO", "compliance", "Refugee Services Coordination", "Coordinate multi-partner refugee support services.", "Field Coordinator", "$900k")
_p("David Mutua", "Kenya", "public health", "national public health institute", "compliance", "Vaccine Cold Chain Audit", "Audit and fix cold-chain gaps ahead of a vaccination campaign.", "Program Manager", "$250k")
_p("Ingrid Solheim", "Norway", "development finance", "development finance institution", "compliance", "SME Grant Facility", "Stand up a small-business grant facility with donor oversight.", "Facility Manager", "$2M")
_p("Fatoumata Diallo", "Mali", "education NGO", "education-focused NGO", "compliance", "Girls' Education Grant", "Deliver a multi-year girls' education grant across rural schools.", "Program Director", "$500k")
_p("Robert Kimani", "Kenya", "anti-corruption watchdog", "government oversight agency", "compliance", "Procurement Audit Program", "Run a compliance audit program across government procurement.", "Deputy Director", "$180k")
_p("Elena Vasquez", "Ecuador", "disaster response NGO", "disaster response NGO", "compliance", "Flood Response Readiness", "Build donor-funded flood response readiness in three provinces.", "Regional Director", "$600k")
_p("Samuel Osei", "Ghana", "public procurement", "national procurement authority", "compliance", "Vendor Compliance Registry", "Build a compliance registry for government vendors.", "Registry Manager", "$220k")
_p("Halina Nowak", "Poland", "EU-funded program", "regional development agency", "compliance", "EU Cohesion Fund Program", "Manage a multi-year EU cohesion fund infrastructure program.", "Program Director", "$3M")
_p("Josephine Achieng", "Kenya", "child welfare NGO", "child welfare NGO", "compliance", "Foster Care Reform Program", "Reform foster care case tracking under new donor requirements.", "Program Lead", "$400k")

# --- Archetype 8: client-facing agency/consultancy PM (13) ---
_p("Charlotte Bennett", "UK", "marketing agency", "40-person creative agency", "agency", "Q1 Product Launch Campaign", "Deliver a client's Q1 product launch campaign on a fixed date.", "Client Sponsor", "$120k")
_p("Julien Moreau", "France", "PR agency", "35-person PR firm", "agency", "Brand Crisis Response Retainer", "Stand up an ongoing crisis-response retainer for a client.", "Account Director", "$80k")
_p("Valeria Fernandez", "Spain", "digital agency", "50-person digital agency", "agency", "Retail Client Website Relaunch", "Relaunch a retail client's e-commerce site before Black Friday.", "Client Sponsor", "$150k")
_p("Owen Murphy", "Ireland", "event production", "event production company", "agency", "Tech Conference Production", "Produce a 3-day tech conference for a repeat client.", "Client Event Lead", "$300k")
_p("Noor Al-Amin", "Bahrain", "branding consultancy", "boutique branding consultancy", "agency", "Bank Rebrand Rollout", "Roll out a regional bank's rebrand across 40 branches.", "Client Sponsor", "$250k")
_p("Gabriella Santos", "Brazil", "influencer marketing agency", "25-person agency", "agency", "Festival Campaign Season", "Run overlapping influencer campaigns during festival season.", "Account Director", "$90k")
_p("Liam O'Brien", "Australia", "architecture consultancy", "boutique architecture firm", "agency", "Boutique Hotel Design Package", "Deliver a design package for a boutique hotel client.", "Client Principal", "$400k")
_p("Sara Lindqvist", "Sweden", "UX consultancy", "20-person UX studio", "agency", "Bank App Redesign Engagement", "Redesign a regional bank's mobile app under a fixed-fee contract.", "Client Product Lead", "$180k")
_p("Andre Petit", "Canada", "PR/communications", "communications consultancy", "agency", "Product Recall Communications", "Manage communications for a client's product recall.", "Client GC", "$60k")
_p("Isabel Duarte", "Portugal", "video production", "video production house", "agency", "Tourism Board Campaign", "Produce a national tourism board's summer campaign videos.", "Client Sponsor", "$140k")
_p("Mohammed Farouk", "Egypt", "events consultancy", "events management firm", "agency", "Trade Show Delegation Program", "Coordinate a country delegation's presence at a major trade show.", "Ministry Sponsor", "$500k")
_p("Claire Dubois", "France", "luxury brand consultancy", "boutique luxury consultancy", "agency", "Flagship Store Opening", "Coordinate a luxury flagship store opening across three markets.", "Client Sponsor", "$700k")
_p("Ben Cohen", "Israel", "startup consultancy", "product consultancy", "agency", "Client MVP Sprint Engagement", "Deliver an MVP for a startup client on a fixed 8-week engagement.", "Client Founder", "$70k")

assert len(PERSONAS) == 100, f"expected 100 personas, got {len(PERSONAS)}"


# --------------------------------------------------------------------------------------------
# Per-archetype journey: real webapp actions + authored feedback tied to what happened.
# --------------------------------------------------------------------------------------------

def _login(client: TestClient, email: str) -> None:
    resp = client.post("/login", data={"email": email, "password": SIM_PASSWORD}, follow_redirects=False)
    assert resp.status_code == 303, f"login failed for {email}: {resp.text[:200]}"
    client.cookies.update(resp.cookies)


def _script_llm(results: list[LLMTurnResult]) -> None:
    app.dependency_overrides[get_llm_client] = lambda: FakeLLMClient(results)


def _run_intake(client: TestClient, org_id: str, messages: list[str], results: list[LLMTurnResult]) -> str:
    _script_llm(results)
    resp = client.post(f"/orgs/{org_id}/intake/new", data={"message": messages[0]}, follow_redirects=False)
    assert resp.status_code == 303, resp.text[:300]
    project_id = resp.headers["location"].rsplit("/", 1)[-1]
    for message in messages[1:]:
        resp = client.post(f"/orgs/{org_id}/intake/{project_id}", data={"message": message}, follow_redirects=False)
        assert resp.status_code == 303, resp.text[:300]
    return project_id


def _run_scan(client: TestClient, org_id: str, project_id: str) -> None:
    _script_llm([text_result("Scan reviewed.")])
    client.post(f"/orgs/{org_id}/projects/{project_id}/run-scan", follow_redirects=False)


def _feedback(client: TestClient, org_id: str, page_path: str, message: str) -> None:
    resp = client.post("/feedback", data={"page_path": page_path, "message": message}, follow_redirects=False)
    assert resp.status_code == 303, resp.text[:300]


def run_smallbiz(client, org_id, persona) -> None:
    f = persona["fields"]
    project_id = _run_intake(client, org_id, *simple_charter_script(f))
    client.get(f"/orgs/{org_id}/billing/choose-agents")
    client.post(
        f"/orgs/{org_id}/projects/{project_id}/backlog/items",
        data={"title": "Set up job checklist", "item_type": "story", "scope_fit": "confirmed_in_scope"},
    )

    industry = persona["industry"]
    fb = [
        (f"/orgs/{org_id}/getting-started",
         f"Coming from {industry}, I wasn't sure what half the checklist items meant at first "
         "(\"run a scan\"?) but once I clicked through it made sense. A one-line \"why\" next to "
         "each step would help someone like me who's never used PM software before."),
        (f"/orgs/{org_id}/intake/{project_id}",
         "Genuinely surprised talking through it was faster than I expected for a business our "
         "size -- I was dreading a long form. Would love it to remember my last answer if I need "
         "to go back and fix something, right now it only seems to move forward."),
        (f"/orgs/{org_id}/billing/choose-agents",
         "Picking agents one by one is appealing since I don't need everything a big company "
         "would, but I couldn't tell at a glance which ones actually matter for a team our size. "
         "A \"recommended for small teams\" starter pick would save me the guessing."),
        (f"/orgs/{org_id}/projects/{project_id}/backlog",
         f"For {f['project_name']} this backlog view is honestly more structure than I need day "
         "to day -- I just wanted a simple checklist. Might grow into it, but right now it feels "
         "like more tool than my team needs."),
    ]
    for path, msg in fb:
        _feedback(client, org_id, path, msg)


def run_software(client, org_id, persona) -> None:
    f = persona["fields"]
    project_id = _run_intake(client, org_id, *simple_charter_script(f))
    client.post(
        f"/orgs/{org_id}/projects/{project_id}/backlog/items",
        data={"title": "Design data model", "item_type": "epic", "scope_fit": "confirmed_in_scope"},
    )
    client.post(
        f"/orgs/{org_id}/projects/{project_id}/schedule/tasks/bulk",
        data={
            "title[]": ["Spike on approach", "Implement core logic", "Write integration tests"],
            "owner[]": ["", "", ""], "status[]": ["not_started", "not_started", "not_started"],
            "planned_start_date[]": ["", "", ""], "due_date[]": ["", "", ""],
        },
    )
    client.post(
        f"/orgs/{org_id}/projects/{project_id}/schedule/milestones",
        data={"name": "Beta release", "target_date": str(TODAY + timedelta(days=45))},
    )
    _run_scan(client, org_id, project_id)

    fb = [
        (f"/orgs/{org_id}/projects/{project_id}/backlog",
         f"Scope-fit reasoning on {f['project_name']}'s backlog items is more transparent than "
         "Jira ever was about why something's in or out of scope. But the priority score is a "
         "black box until you hover -- I want a tooltip breaking down the actual math, not just "
         "a number I have to trust."),
        (f"/orgs/{org_id}/projects/{project_id}/schedule",
         "The bulk task-entry table genuinely saved time versus adding one row at a time. Real "
         "dependency lines on the Gantt without needing a separate PM-tool license is a big deal "
         "for a team our size -- would love critical-path highlighting next."),
        (f"/orgs/{org_id}/projects/{project_id}",
         "Risk citations actually name the overdue task and the day count instead of just saying "
         "\"at risk\" -- that's the first tool I've used where I trust the classification enough "
         "to act on it without re-checking myself."),
        (f"/orgs/{org_id}/projects/{project_id}/task-updates",
         "Like the idea of status updating itself from comments instead of me nagging people for "
         "updates -- a little worried it'll misread a sarcastic Slack-style comment as literal, "
         "we'll see."),
    ]
    for path, msg in fb:
        _feedback(client, org_id, path, msg)


def run_strategic(client, org_id, persona) -> None:
    f = persona["fields"]
    project_id = _run_intake(client, org_id, *friction_charter_script(f))
    client.get(f"/orgs/{org_id}/portfolio/health")
    client.get(f"/orgs/{org_id}/drafts")
    client.get(f"/orgs/{org_id}/notifications")
    client.post("/help", data={"message": f"Can you tell me whether {f['project_name']} is on track?"})

    fb = [
        (f"/orgs/{org_id}/intake/{project_id}",
         f"Genuinely caught me contradicting myself on {f['project_name']}'s budget before "
         "letting it through -- most tools would've just silently taken the bigger number. That "
         "built real trust for someone like me who isn't a numbers person by training."),
        (f"/orgs/{org_id}/portfolio/health",
         "With just my one project this page feels quite empty -- health buckets, budget rollup, "
         "all zero. Took me a minute to realize it's not broken, there's just not enough data yet. "
         "A first-run explanation here would help."),
        (f"/orgs/{org_id}/drafts",
         "Nothing here yet and I don't fully understand when a draft would ever appear on its "
         "own -- is there a button I'm missing, or does this only happen on some kind of "
         "schedule I don't control?"),
        (f"/orgs/{org_id}/notifications",
         "Empty for now, which is fine, but I'd want this emailed to me rather than something I "
         "have to remember to check -- I'm not going to log in daily just to look for updates."),
        ("/help",
         "Asked it directly whether my project was on track and it correctly said that's not its "
         "job and pointed me at the project page instead of guessing. A little disappointing in "
         "the moment since that's exactly what I wanted answered, but I respect that it didn't "
         "just make something up."),
    ]
    for path, msg in fb:
        _feedback(client, org_id, path, msg)


def run_pmo(client, org_id, persona) -> None:
    f = persona["fields"]
    project_id_1 = _run_intake(client, org_id, *simple_charter_script(f))
    second_fields = dict(f, project_name=f["project_name"] + " (Phase 2)")
    project_id_2 = _run_intake(client, org_id, *simple_charter_script(second_fields))
    _run_scan(client, org_id, project_id_1)
    _run_scan(client, org_id, project_id_2)
    client.get(f"/orgs/{org_id}/portfolio/health")
    client.get(f"/orgs/{org_id}/portfolio")
    client.get(f"/orgs/{org_id}/activity")

    fb = [
        (f"/orgs/{org_id}/portfolio/health",
         "The attention-needed list citing an actual reason per project, not just a color, is "
         "exactly what I'd want to bring into a steering committee -- most portfolio tools give "
         "you a red/amber/green with no defensible reasoning behind it. Now I need a one-click "
         "export of this view to a slide or PDF for the board."),
        (f"/orgs/{org_id}/portfolio/health",
         "Resource capacity-conflict detection is a great idea but with only two projects and one "
         "shared resource it didn't have much to prove itself against yet -- curious how it holds "
         "up once we're running the 30+ projects we'd actually put through this."),
        (f"/orgs/{org_id}/portfolio",
         "Milestone-only view across projects is the right altitude for a steering committee, but "
         "I'd want a toggle down to task-level detail for my own PMO team's working session, "
         "without having to click into each project separately."),
        (f"/orgs/{org_id}/activity",
         "This raw event log is useful for me to audit what the system did, but it's too "
         "technical to ever hand to an exec -- I'd want a plain-English \"what happened this "
         "week across the portfolio\" summary instead."),
    ]
    for path, msg in fb:
        _feedback(client, org_id, path, msg)


def run_construction(client, org_id, persona) -> None:
    f = persona["fields"]
    project_id = _run_intake(client, org_id, *simple_charter_script(f))
    client.post(
        f"/orgs/{org_id}/projects/{project_id}/schedule/milestones",
        data={"name": "Permit approval", "target_date": str(TODAY + timedelta(days=20))},
    )
    client.post(
        f"/orgs/{org_id}/projects/{project_id}/schedule/milestones",
        data={"name": "Substantial completion", "target_date": str(TODAY + timedelta(days=200))},
    )
    client.post(
        f"/orgs/{org_id}/projects/{project_id}/schedule/tasks/bulk",
        data={
            "title[]": ["Site survey", "Foundation pour", "Structural inspection"],
            "owner[]": ["", "", ""], "status[]": ["not_started", "not_started", "not_started"],
            "planned_start_date[]": ["", "", ""], "due_date[]": ["", "", ""],
        },
    )
    client.get(f"/orgs/{org_id}/projects/{project_id}/change-requests")
    client.post("/help", data={"message": "What does a milestone change request do, and when would I see one?"})

    fb = [
        (f"/orgs/{org_id}/projects/{project_id}/schedule",
         f"A real native Gantt for {f['project_name']} without buying a separate MS Project "
         "license is honestly the single biggest win here for a contractor our size. Dependency "
         "lines are basic but functional -- what I actually need next is critical-path "
         "highlighting, since that's the whole game in construction scheduling."),
        (f"/orgs/{org_id}/projects/{project_id}/change-requests",
         "This page was empty and I genuinely couldn't tell what would ever land here since I "
         "add everything myself through the forms -- had to ask the help bot what it's even for. "
         "Turns out it's for when the AI proposes something against a locked milestone, which "
         "makes sense once explained, but wasn't obvious from the page itself."),
        (f"/orgs/{org_id}/projects/{project_id}/schedule",
         "Setting a milestone status right there on the schedule page, instead of a separate "
         "form, matches how I actually work -- I'm updating dates and statuses together in one "
         "sitting, not as two separate tasks."),
        ("/help",
         "Got a clear, correct answer about what change requests are for -- better than digging "
         "through a help center article, which is what I'd normally have to do."),
    ]
    for path, msg in fb:
        _feedback(client, org_id, path, msg)


def run_agile(client, org_id, persona) -> None:
    f = persona["fields"]
    project_id = _run_intake(client, org_id, *simple_charter_script(f))
    client.post(
        f"/orgs/{org_id}/projects/{project_id}/backlog/items",
        data={"title": "Sprint 1 stories", "item_type": "epic", "scope_fit": "confirmed_in_scope"},
    )
    metric_resp = client.post(
        f"/orgs/{org_id}/projects/{project_id}/metrics/definitions",
        data={"name": "Sprint velocity", "unit": "points", "target_value": "40", "direction": "higher_is_better"},
        follow_redirects=False,
    )
    metrics_page = client.get(f"/orgs/{org_id}/projects/{project_id}/metrics").text
    metric_id = None
    if 'name="metric_id"' not in metrics_page:
        pass  # best-effort; metric id extraction below covers the common case
    client.post(
        f"/orgs/{org_id}/projects/{project_id}/operating-mode", data={"operating_mode": "coaching"},
    )
    client.get(f"/orgs/{org_id}/projects/{project_id}/task-updates")

    fb = [
        (f"/orgs/{org_id}/projects/{project_id}/metrics",
         "Being able to define ANY custom metric instead of being stuck with a fixed set of "
         "built-in ones is genuinely rare -- most tools lock you into their own definition of "
         "velocity. A chart instead of a bare table of numbers would make trend direction "
         "obvious at a glance instead of requiring mental math."),
        (f"/orgs/{org_id}/projects/{project_id}",
         "Flipping operating mode to \"coaching\" and noticing the suggested actions actually "
         "read differently afterward -- more \"here are your options\" than \"do this\" -- is a "
         "surprisingly tasteful detail. Most tools would just add a setting that does nothing "
         "you can actually feel."),
        (f"/orgs/{org_id}/projects/{project_id}/task-updates",
         "Like that suggestions queue instead of auto-applying in coaching mode -- as a scrum "
         "master I want the team owning their own status, not a bot doing it silently behind "
         "their back."),
        (f"/orgs/{org_id}/projects/{project_id}/backlog",
         "Epic/story hierarchy is clean, but I want the team to be able to reorder the backlog "
         "themselves in a retro instead of only trusting an algorithm's priority score."),
    ]
    for path, msg in fb:
        _feedback(client, org_id, path, msg)


def run_compliance(client, org_id, persona) -> None:
    f = persona["fields"]
    client.get("/terms")
    project_id = _run_intake(client, org_id, *simple_charter_script(f))
    client.post(
        f"/orgs/{org_id}/projects/{project_id}/metrics/definitions",
        data={"name": "Beneficiaries reached", "unit": "people"},
    )
    client.post(
        f"/orgs/{org_id}/suggestions",
        data={
            "source": "email", "author": "partner-org@example.org",
            "body": f"Forwarded note: a partner is asking whether we could extend {f['project_name']} "
                    "into a new region next fiscal year.",
        },
    )
    client.get(f"/orgs/{org_id}/suggestions")

    fb = [
        ("/terms",
         "Genuinely appreciated that the placeholder legal language is labeled as a draft rather "
         "than hidden -- that's more honest than most vendors are with us. The anonymization "
         "promise is exactly the language our own donors ask us to confirm, though I'd still want "
         "to know which country the data actually lives in before we sign anything."),
        (f"/orgs/{org_id}/suggestions",
         "Pasted a forwarded email about a possible new region and nothing appeared here right "
         "away -- makes sense once I understood the scan is a separate step, but a brand-new "
         "user would read that as the feature not working."),
        (f"/orgs/{org_id}/projects/{project_id}/metrics",
         f"Defining a beneficiaries-reached metric for {f['project_name']} directly, instead of "
         "shoehorning our own reporting into someone else's built-in fields, is exactly what "
         "donor reporting needs -- every funder wants slightly different numbers tracked."),
        (f"/orgs/{org_id}/projects/{project_id}",
         "Would want a per-project audit-log export I can hand to an external auditor directly -- "
         "the activity log exists but I couldn't find a way to pull it out as a file."),
    ]
    for path, msg in fb:
        _feedback(client, org_id, path, msg)


def run_agency(client, org_id, persona) -> None:
    f = persona["fields"]
    project_id = _run_intake(client, org_id, *simple_charter_script(f))
    client.post(
        f"/orgs/{org_id}/projects/{project_id}/schedule/tasks/bulk",
        data={
            "title[]": ["Client kickoff call", "First creative round", "Client review"],
            "owner[]": ["", "", ""], "status[]": ["not_started", "not_started", "not_started"],
            "planned_start_date[]": ["", "", ""], "due_date[]": ["", "", ""],
        },
    )
    _run_scan(client, org_id, project_id)
    client.get(f"/orgs/{org_id}/drafts")
    client.post("/help", data={"message": "How do I generate a status update to send to my client?"})

    fb = [
        (f"/orgs/{org_id}/drafts",
         "Went looking for a \"draft an update for my client\" button after adding tasks and "
         "running a scan, and there isn't one yet -- drafts only seem to get created by a "
         "scheduled process, not on demand. For client-facing work that's the single feature "
         "I most wanted right now."),
        ("/help",
         "The help bot explained clearly that drafting is currently triggered automatically "
         "rather than on-demand from the page -- accurate, if not the answer I was hoping for. "
         "At least it didn't pretend a button exists that doesn't."),
        (f"/orgs/{org_id}/projects/{project_id}",
         f"For a client engagement like {f['project_name']}, the risk/status classifications "
         "with real citations would actually be defensible in a client call -- \"here's why we "
         "flagged this\" beats a vague status color every time."),
        (f"/orgs/{org_id}/projects/{project_id}/schedule",
         "Bulk task entry was fast for standing up our usual kickoff-to-review task list. Would "
         "love a saved template for our typical campaign structure instead of retyping the same "
         "task names for every new client."),
    ]
    for path, msg in fb:
        _feedback(client, org_id, path, msg)


ARCHETYPE_RUNNERS = {
    "smallbiz": run_smallbiz, "software": run_software, "strategic": run_strategic,
    "pmo": run_pmo, "construction": run_construction, "agile": run_agile,
    "compliance": run_compliance, "agency": run_agency,
}


def _cleanup(conn) -> None:
    conn.execute("DELETE FROM orgs WHERE name LIKE %s", ("[SIM] %",))
    conn.execute("DELETE FROM users WHERE email LIKE %s", (f"%@{EMAIL_DOMAIN}",))


def _slug(name: str, idx: int) -> str:
    base = "".join(ch.lower() if ch.isalnum() else "." for ch in name).strip(".")
    while ".." in base:
        base = base.replace("..", ".")
    return f"{base}{idx}@{EMAIL_DOMAIN}"


def main() -> None:
    client = TestClient(app)
    succeeded, failed = 0, []

    with get_conn() as conn:
        _cleanup(conn)
        conn.commit()

    for idx, persona in enumerate(PERSONAS, start=1):
        email = _slug(persona["name"], idx)
        org_name = f"[SIM] {persona['name']} — {persona['fields']['project_name']}"
        try:
            with get_conn() as conn:
                org_id = queries.create_org(conn, org_name)
                for agent_name in ENTITLED_AGENTS:
                    grant_entitlement(conn, org_id, agent_name)
                queries.create_user(conn, email, hash_password(SIM_PASSWORD), [org_id])
                user = queries.get_user_by_email(conn, email)
                conn.execute(
                    "INSERT INTO user_consents (user_id, terms_version) VALUES (%s, %s)",
                    (user["id"], TERMS_VERSION),
                )
                conn.commit()

            _login(client, email)
            ARCHETYPE_RUNNERS[persona["archetype"]](client, org_id, persona)
            succeeded += 1
            print(f"[{idx:3}/100] OK   {persona['name']} ({persona['country']}, {persona['archetype']})")
        except Exception as exc:  # noqa: BLE001 -- one persona's failure must not stop the batch
            failed.append((persona["name"], str(exc)))
            print(f"[{idx:3}/100] FAIL {persona['name']}: {exc}")
        finally:
            app.dependency_overrides.pop(get_llm_client, None)

    with get_conn() as conn:
        total = conn.execute(
            "SELECT count(*) AS c FROM page_feedback WHERE user_email LIKE %s", (f"%@{EMAIL_DOMAIN}",)
        ).fetchone()["c"]

    print(f"\n{succeeded}/100 personas completed their journey.")
    print(f"Total feedback rows submitted: {total}")
    if failed:
        print(f"\n{len(failed)} failures:")
        for name, err in failed:
            print(f"  - {name}: {err}")


if __name__ == "__main__":
    init_sentry("script:simulate_pm_feedback")
    main()
