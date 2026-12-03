-- Follow-up messages can also go out as a Zoom Team Chat or Webex direct message from the person's own
-- meeting connection (pmo_agents/mcp_messages.py).
ALTER TABLE mcp_message_drafts DROP CONSTRAINT mcp_message_drafts_transport_check;
ALTER TABLE mcp_message_drafts ADD CONSTRAINT mcp_message_drafts_transport_check
    CHECK (transport IN ('outlook', 'slack', 'zoom', 'webex'));
