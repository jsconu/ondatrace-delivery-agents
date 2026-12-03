"""Read-only Teams, Salesforce and Smartsheet evidence, scoped to the connecting member.

Credentials are provisioned through the existing encrypted connector configuration. No send/write API.
These adapters deliberately do not infer project membership or grant an organization-wide audience.
"""
from datetime import datetime, timedelta, timezone
from copy import deepcopy
import json
import re
from urllib.parse import quote, urlsplit

import httpx

from pmo_agents.connectors.base import ExternalComm, SignalBatch
from pmo_agents.connectors.errors import ConnectorError
from pmo_agents.connectors.read_http import ChangedSignalScan, pages, plain_body, read_page, safe_next

PERSONAL_SIGNAL_TYPES = frozenset({'teams_signal', 'salesforce_signal', 'smartsheet_signal', 'kantata_signal'})


def _time(value):
    return datetime.fromisoformat(value.replace('Z', '+00:00'))


def _segment(value):
    if not value or str(value) in ('.', '..'):
        raise ConnectorError('Missing provider record identifier')
    return quote(str(value), safe='')


class TeamsSignalConnector:
    def __init__(self, config, credentials, *, transport=None):
        self.config, self.credentials, self.transport = config, credentials, transport

    def pull_comms_batch(self, since=None, checkpoint=None, *, max_pages=5):
        """Resume a channel scan, including pagination within an individual reply chain."""
        if not 1 <= max_pages <= 100:
            raise ValueError('Page budget must be between 1 and 100')
        from urllib.parse import unquote
        origin = 'https://graph.microsoft.com'
        prefix = f"/v1.0/teams/{_segment(self.config.get('team_id'))}/channels/{_segment(self.config.get('channel_id'))}/messages"
        guard = unquote(prefix)
        state = deepcopy(checkpoint) if checkpoint else dict(roots_url=origin + prefix, initial=True,
                                                             roots=[], reply_url=None, seen=[], completed_roots=[])
        cutoff = since - timedelta(minutes=5) if since else None
        result = []
        headers = {'Authorization': f"Bearer {self.credentials['access_token']}"}
        with httpx.Client(timeout=30, transport=self.transport) as client:
            for _ in range(max_pages):
                if state['roots']:
                    root_id = state['roots'][0]
                    reply_prefix = prefix + '/' + _segment(root_id) + '/replies'
                    url = state['reply_url'] or origin + reply_prefix
                    data = read_page(client, url, headers, origin=origin, prefix=unquote(reply_prefix), seen=state['seen'])
                    rows = [(root_id, row) for row in data.get('value', [])]
                    state['reply_url'] = data.get('@odata.nextLink')
                    if state['reply_url']:
                        safe_next(state['reply_url'], origin, unquote(reply_prefix))
                    else:
                        state['roots'].pop(0)
                        state['completed_roots'].append(root_id)
                elif state['roots_url']:
                    data = read_page(client, state['roots_url'], headers, origin=origin, prefix=guard,
                                     seen=state['seen'], params={'$top': 50} if state['initial'] else None)
                    rows = [(row['id'], row) for row in data.get('value', [])]
                    completed = set(state['completed_roots'])
                    state['roots'] = list(dict.fromkeys(root_id for root_id, row in rows if root_id not in completed))
                    state['roots_url'] = data.get('@odata.nextLink')
                    state['initial'] = False
                    if state['roots_url']:
                        safe_next(state['roots_url'], origin, guard)
                else:
                    break
                for root_id, row in rows:
                    message = _teams_message(root_id, row, cutoff)
                    if message:
                        result.append(message)
        return SignalBatch(result, state if state['roots'] or state['roots_url'] else None)

    def pull_comms(self, since=None):
        origin = 'https://graph.microsoft.com'
        prefix = f"/v1.0/teams/{_segment(self.config.get('team_id'))}/channels/{_segment(self.config.get('channel_id'))}/messages"
        # Compare decoded paths in the pagination guard, preserving opaque channel IDs on requests.
        from urllib.parse import unquote
        guard = unquote(prefix)
        cutoff = since - timedelta(minutes=5) if since else None
        result = []
        headers = {'Authorization': f"Bearer {self.credentials['access_token']}"}
        with httpx.Client(timeout=30, transport=self.transport) as client:
            roots = list(pages(client, origin + prefix, headers, origin=origin, prefix=guard, params={'$top': 50}))
            for root in roots:
                # Reply activity can change the chain's ordering without modifying the root timestamp.
                replies = list(pages(client, origin + prefix + '/' + _segment(root['id']) + '/replies',
                                     headers, origin=origin, prefix=guard))
                for row in [root, *replies]:
                    message = _teams_message(root['id'], row, cutoff)
                    if message:
                        result.append(message)
        return result


def _teams_message(root_id, row, cutoff):
    if row.get('deletedDateTime') or row.get('messageType', 'message') != 'message':
        return None
    changed = row.get('lastModifiedDateTime') or row.get('createdDateTime')
    if not changed or (cutoff and _time(changed) < cutoff):
        return None
    body = plain_body(row.get('body'))
    if not body.strip():
        return None
    author = ((row.get('from') or {}).get('user') or {}).get('displayName')
    return ExternalComm(f"{root_id}/{row['id']}@{changed}", author, body,
                        _time(row.get('createdDateTime') or changed), source_url=row.get('webUrl'))


class SmartsheetSignalConnector:
    """Read one Smartsheet sheet as source evidence, never as verified project state."""

    _ORIGINS = {
        'us': 'https://api.smartsheet.com',
        'eu': 'https://api.smartsheet.eu',
        'au': 'https://api.smartsheet.au',
    }

    def __init__(self, config, credentials, *, transport=None):
        self.config, self.credentials, self.transport = config, credentials, transport
        region = str(config.get('region') or 'us').casefold()
        if region not in self._ORIGINS:
            raise ConnectorError('Smartsheet region must be us, eu or au')
        self.origin = self._ORIGINS[region]
        sheet_id = str(config.get('sheet_id') or '')
        if not sheet_id.isdigit() or not 1 <= len(sheet_id) <= 20:
            raise ConnectorError('Smartsheet sheet_id must be a numeric sheet identifier')
        self.sheet_id = sheet_id
        token = str(credentials.get('access_token') or '').strip()
        if not token:
            raise ConnectorError('Smartsheet access token is required')
        self.token = token

    def _headers(self):
        return {
            'Authorization': f'Bearer {self.token}',
            'Accept': 'application/json',
            'smartsheet-integration-source': 'AI,Ondatrace,ExecutionIntelligence',
        }

    def _params(self, since, page):
        params = {
            'include': 'rowPermalink,writerInfo,objectValue',
            'level': 2,
            'pageSize': 100,
            'page': page,
        }
        if since is not None:
            params['rowsModifiedSince'] = (since - timedelta(minutes=5)).astimezone(timezone.utc).isoformat()
        return params

    def pull_comms_batch(self, since=None, checkpoint=None, *, max_pages=5):
        if not 1 <= max_pages <= 100:
            raise ValueError('Page budget must be between 1 and 100')
        state = deepcopy(checkpoint) if checkpoint else {'page': 1, 'previous_ids': []}
        if (not isinstance(state, dict) or type(state.get('page')) is not int or state['page'] < 1
                or not isinstance(state.get('previous_ids'), list) or len(state['previous_ids']) > 100
                or any(not isinstance(value, str) for value in state['previous_ids'])):
            raise ConnectorError('Invalid Smartsheet scan checkpoint')
        if state['page'] > 1 and 'sheet_version' not in state:
            # Old numbered checkpoints cannot prove that preceding pages still describe this sheet.
            raise ChangedSignalScan('Smartsheet scan needs a versioned replay')
        if 'sheet_version' in state and (type(state['sheet_version']) is not int or state['sheet_version'] < 0):
            raise ConnectorError('Invalid Smartsheet scan version')
        result = []
        url = f'{self.origin}/2.0/sheets/{_segment(self.sheet_id)}'
        with httpx.Client(timeout=30, transport=self.transport) as client:
            for _ in range(max_pages):
                if state['page'] > 10000:
                    raise ConnectorError('Smartsheet scan exceeded 10,000 requests; completed cursor was not advanced')
                response = client.get(
                    url, headers=self._headers(), params=self._params(since, state['page']),
                    follow_redirects=False,
                )
                if response.is_error or response.is_redirect:
                    raise ConnectorError(f'Smartsheet sheet read failed (HTTP {response.status_code})')
                data = response.json()
                if not isinstance(data, dict) or str(data.get('id')) != self.sheet_id:
                    raise ConnectorError('Smartsheet returned the wrong sheet')
                version = data.get('version')
                if type(version) is not int or version < 0:
                    raise ConnectorError('Smartsheet returned an invalid sheet version')
                if 'sheet_version' in state and version != state['sheet_version']:
                    # Insertions/deletions/reordering can move unread rows behind a numbered page.
                    # Never mark that mixed-version scan complete, even if the last page repeats.
                    raise ChangedSignalScan('Smartsheet changed during the scan')
                state['sheet_version'] = version
                rows = data.get('rows')
                if (not isinstance(rows, list) or len(rows) > 100
                        or any(not isinstance(row, dict) or row.get('id') is None
                               or not (row.get('modifiedAt') or row.get('createdAt')) for row in rows)):
                    raise ConnectorError('Smartsheet returned invalid rows')
                row_ids = [str(row['id']) for row in rows]
                if len(set(row_ids)) != len(row_ids):
                    raise ConnectorError('Smartsheet returned duplicate rows')
                # Smartsheet may return the last page when a caller asks beyond the end. Detect that
                # repeated page explicitly so exact multiples of pageSize terminate without replay.
                if row_ids and row_ids == state.get('previous_ids'):
                    return SignalBatch(result)
                result.extend(self._messages(data, rows))
                if len(rows) < 100:
                    return SignalBatch(result)
                state['previous_ids'] = row_ids
                state['page'] += 1
        return SignalBatch(result, state)

    def pull_comms(self, since=None):
        messages, checkpoint = [], None
        for _ in range(1000):
            batch = self.pull_comms_batch(since, checkpoint, max_pages=5)
            messages.extend(batch.messages)
            checkpoint = batch.checkpoint
            if checkpoint is None:
                return messages
        raise ConnectorError('Smartsheet scan exceeded page safety limit')

    def _messages(self, sheet, rows):
        columns = {
            str(column.get('id')): str(column.get('title') or column.get('id'))
            for column in (sheet.get('columns') or []) if column.get('id') is not None
        }
        sheet_name = str(sheet.get('name') or f"Sheet {self.sheet_id}")
        out = []
        for row in rows:
            if row.get('id') is None:
                continue
            changed = row.get('modifiedAt') or row.get('createdAt')
            if not changed:
                continue
            cells = []
            for cell in row.get('cells') or []:
                column_id = str(cell.get('columnId') or '')
                if not column_id:
                    continue
                value = cell.get('displayValue')
                if value in (None, ''):
                    value = cell.get('value')
                if value in (None, '') and cell.get('objectValue') is not None:
                    value = cell.get('objectValue')
                if value in (None, ''):
                    continue
                if isinstance(value, (dict, list)):
                    value = json.dumps(value, sort_keys=True, default=str)
                cells.append(f"{columns.get(column_id, column_id)}: {value}")
            body = f"Smartsheet: {sheet_name}\nRow {row.get('rowNumber') or row['id']}"
            if cells:
                body += '\n' + '\n'.join(cells)
            if len(body) > 30000:
                body = body[:29970] + '\n[Row evidence truncated]'
            modifier = row.get('modifiedBy') or {}
            author = modifier.get('email') or modifier.get('name')
            out.append(ExternalComm(
                external_id=f"{row['id']}@{changed}",
                author=author,
                body=body,
                occurred_at=_time(changed),
                source_url=row.get('permaLink'),
            ))
        return out


_SF_ID = re.compile(r'[A-Za-z0-9]{15}(?:[A-Za-z0-9]{3})?')


class SalesforceSignalConnector:
    def __init__(self, config, credentials, *, transport=None):
        self.config, self.credentials, self.transport = config, credentials, transport
        self.origin = (config.get('instance_url') or '').rstrip('/')
        parsed = urlsplit(self.origin)
        if (parsed.scheme != 'https' or not re.fullmatch(r'[a-z0-9-]+(?:\.[a-z0-9-]+)*\.my\.salesforce\.com', parsed.netloc)
                or parsed.path or parsed.query or parsed.fragment):
            raise ConnectorError('Use the Salesforce My Domain HTTPS origin')
        self.version = config.get('api_version') or ''
        if not re.fullmatch(r'v\d{2,3}\.0', self.version):
            raise ConnectorError('Specify a supported Salesforce API version, e.g. v60.0')

    def _accounts(self):
        """The customer accounts chosen at connect (pilot spec: the shared scope). None: every
        Opportunity the signed-in person can see, as connections made before scoping did."""
        ids = self.config.get('account_ids')
        if ids is None:
            return None
        if not isinstance(ids, list) or not all(isinstance(i, str) and _SF_ID.fullmatch(i) for i in ids):
            raise ConnectorError('Invalid Salesforce account selection')
        return ids

    def _query(self, since):
        query = 'SELECT Id, Name, StageName, CloseDate, Amount, Description, LastModifiedDate FROM Opportunity'
        where = []
        accounts = self._accounts()
        if accounts is not None:
            # Ids are validated above, so quoting them inline can't change the query.
            where.append("AccountId IN (" + ", ".join(f"'{a}'" for a in accounts) + ")" if accounts else "Id = null")
        if since:
            cutoff = (since - timedelta(minutes=5)).astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            where.append(f'LastModifiedDate >= {cutoff}')
        if where:
            query += ' WHERE ' + ' AND '.join(where)
        query += ' ORDER BY LastModifiedDate ASC, Id ASC'
        return query

    def list_accounts(self, limit=200):
        """Accounts with Opportunities the signed-in person can see, by name: what to choose from."""
        prefix = f'/services/data/{self.version}/query'
        headers = {'Authorization': f"Bearer {self.credentials['access_token']}"}
        q = ('SELECT Id, Name FROM Account WHERE Id IN (SELECT AccountId FROM Opportunity) '
             f'ORDER BY Name LIMIT {int(limit)}')
        with httpx.Client(timeout=30, transport=self.transport) as client:
            data = read_page(client, self.origin + prefix, headers, origin=self.origin, prefix=prefix,
                             params={'q': q}, seen=[], salesforce=True)
        return [{'id': r['Id'], 'name': r.get('Name') or r['Id']} for r in data.get('records', [])
                if _SF_ID.fullmatch(str(r.get('Id') or ''))]

    def pull_comms_batch(self, since=None, checkpoint=None, *, max_pages=5):
        if not 1 <= max_pages <= 100:
            raise ValueError('Page budget must be between 1 and 100')
        prefix = f'/services/data/{self.version}/query'
        state = deepcopy(checkpoint) if checkpoint else dict(url=self.origin + prefix, initial=True, seen=[])
        headers = {'Authorization': f"Bearer {self.credentials['access_token']}"}
        result = []
        with httpx.Client(timeout=30, transport=self.transport) as client:
            for _ in range(max_pages):
                data = read_page(client, state['url'], headers, origin=self.origin, prefix=prefix,
                                 params={'q': self._query(since)} if state['initial'] else None,
                                 seen=state['seen'], salesforce=True)
                result.extend(self._message(row) for row in data.get('records', []))
                state['url'] = data.get('nextRecordsUrl')
                state['initial'] = False
                if not state['url']:
                    if data.get('done') is False:
                        raise ConnectorError('Salesforce returned an incomplete page without a cursor')
                    return SignalBatch(result)
                safe_next(state['url'], self.origin, prefix)
        return SignalBatch(result, state)

    def pull_comms(self, since=None):
        prefix = f'/services/data/{self.version}/query'
        headers = {'Authorization': f"Bearer {self.credentials['access_token']}"}
        result = []
        with httpx.Client(timeout=30, transport=self.transport) as client:
            for row in pages(client, self.origin + prefix, headers, origin=self.origin, prefix=prefix,
                             params={'q': self._query(since)}, rows_key='records', next_key='nextRecordsUrl'):
                result.append(self._message(row))
        return result

    def _message(self, row):
        if not re.fullmatch(r'[A-Za-z0-9]{15}(?:[A-Za-z0-9]{3})?', row['Id']):
            raise ConnectorError('Invalid Salesforce record identifier')
        changed = row['LastModifiedDate']
        body = (f"Opportunity: {row.get('Name') or ''}\nStage: {row.get('StageName') or ''}\n"
                f"Opportunity close date: {row.get('CloseDate') or 'unknown'}\n"
                f"Amount (currency unspecified): {row.get('Amount') if row.get('Amount') is not None else 'unknown'}\n"
                f"Description: {row.get('Description') or ''}")
        return ExternalComm(f"{row['Id']}@{changed}", None, body, _time(changed),
                            source_url=f"{self.origin}/lightning/r/Opportunity/{row['Id']}/view")
