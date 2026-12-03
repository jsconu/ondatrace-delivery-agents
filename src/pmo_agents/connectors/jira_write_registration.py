"""Registers Jira with write_back: a person's own Atlassian sign-in (jira_import.USER_TYPE) writes
through JiraWriteTarget, with its tokens refreshed first (jira_import.site_credentials)."""

from pmo_agents import jira_import
from pmo_agents.connectors.jira_write import JiraWriteTarget
from pmo_agents.write_back import CREDENTIAL_REFRESH, WRITE_TARGETS

WRITE_TARGETS[jira_import.USER_TYPE] = JiraWriteTarget
CREDENTIAL_REFRESH[jira_import.USER_TYPE] = jira_import.site_credentials
