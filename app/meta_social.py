"""Opt-in organic social integrations; all Graph calls use the shared Meta guard."""
from datetime import datetime, timedelta, timezone
from functools import partial
import hmac
import json
import os
import re
import time
from typing import Literal
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field

from . import main as core

router = APIRouter()
BASE = '/api/workspaces/{tenant_id}/integrations/meta/social'
ID_PATTERN = r'^\d{1,30}$'
CHANNELS = Literal['facebook', 'instagram', 'whatsapp']


def initialize(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS meta_social_messages(
        tenant_id TEXT NOT NULL, channel TEXT NOT NULL, asset_id TEXT NOT NULL,
        contact_id TEXT NOT NULL, remote_id TEXT NOT NULL, body TEXT NOT NULL,
        occurred_at TEXT NOT NULL, PRIMARY KEY(tenant_id,channel,asset_id,remote_id));
    CREATE TABLE IF NOT EXISTS meta_social_actions(
        tenant_id TEXT NOT NULL, id TEXT NOT NULL, channel TEXT NOT NULL, asset_id TEXT NOT NULL,
        kind TEXT NOT NULL, target_id TEXT NOT NULL DEFAULT '', payload TEXT NOT NULL,
        due_at TEXT NOT NULL, status TEXT NOT NULL, remote_id TEXT NOT NULL DEFAULT '',
        created_by TEXT NOT NULL, updated_at TEXT NOT NULL,
        PRIMARY KEY(tenant_id,id));
    CREATE INDEX IF NOT EXISTS meta_social_actions_due ON meta_social_actions(status,due_at);
    CREATE TABLE IF NOT EXISTS meta_social_settings(
        tenant_id TEXT PRIMARY KEY, automatic_leads INTEGER NOT NULL DEFAULT 0,
        comment_match TEXT NOT NULL DEFAULT '', comment_reply TEXT NOT NULL DEFAULT '',
        updated_by TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS meta_social_leads(
        tenant_id TEXT NOT NULL, page_id TEXT NOT NULL, lead_id TEXT NOT NULL,
        form_id TEXT NOT NULL, received_at TEXT NOT NULL, status TEXT NOT NULL,
        encrypted_details TEXT NOT NULL DEFAULT '',
        PRIMARY KEY(tenant_id,page_id,lead_id));
    """)


def cancel_pending(db, tenant_id):
    db.execute("UPDATE meta_social_actions SET status='cancelled',updated_at=? WHERE tenant_id=? AND status='queued'",
               (core.utcnow(), tenant_id))
    # A reconnect must never expose data obtained under a previous account.
    db.execute('DELETE FROM meta_social_messages WHERE tenant_id=?', (tenant_id,))
    db.execute('DELETE FROM meta_social_leads WHERE tenant_id=?', (tenant_id,))
    db.execute('DELETE FROM meta_social_settings WHERE tenant_id=?', (tenant_id,))


def enabled(tenant_id):
    workspaces = {item.strip() for item in os.getenv('META_SOCIAL_TEST_WORKSPACES', '').split(',')}
    # Organic tests must never interrupt the current verified analytics batch chain.
    return (tenant_id in workspaces and bool(tenant_id)
            and tenant_id != os.getenv('META_REFRESH_SCHEDULE_TENANT', '').strip())


def require_enabled(tenant_id):
    if not enabled(tenant_id):
        raise HTTPException(403, 'Social integration is not enabled for this test workspace')
    with core.connect() as db:
        settings = core.qrow(db, 'SELECT stopped,tenant_paused FROM tenant_settings WHERE tenant_id=?',
                             (tenant_id,))
        if not settings or settings['stopped'] or settings['tenant_paused']:
            raise HTTPException(423, 'Social integration is paused')


def valid_id(value):
    return isinstance(value, str) and bool(re.fullmatch(ID_PATTERN, value))


def instagram_test_config(tenant_id):
    try:
        config = json.loads(os.getenv('META_INSTAGRAM_TEST_CONNECTION', '{}'))
    except ValueError:
        return None
    if (not isinstance(config, dict) or not enabled(tenant_id) or config.get('tenant_id') != tenant_id
            or not valid_id(config.get('account_id')) or not config.get('username')
            or not isinstance(config.get('access_token'), str) or not config['access_token']):
        return None
    return config


def instagram_test_graph(tenant_id, method, path, token, params=None):
    """Use the Instagram Login credential and the shared Meta rate guard, without retries."""
    config = instagram_test_config(tenant_id)
    if not config or not hmac.compare_digest(token, config['access_token']):
        raise HTTPException(403, 'Instagram test connection is unavailable')
    require_enabled(tenant_id)
    core.meta_guard(tenant_id)
    started = time.monotonic()
    with core._META_CONCURRENCY:
        scope, connection_ref = core.meta_rate_acquire(tenant_id)
        try:
            response = httpx.request(method, f'https://graph.instagram.com/{core.META_GRAPH_VERSION}/{path}',
                headers={'Authorization': f'Bearer {token}'},
                params=params if method == 'GET' else None, data=params if method == 'POST' else None,
                timeout=25, follow_redirects=False)
        except httpx.HTTPError as exc:
            core.meta_request_log(tenant_id, connection_ref, method, f'instagram/{path}', params or {}, 1,
                'failure', 0, 'network', 0, int((time.monotonic() - started) * 1000), {})
            core.meta_circuit_record(scope, tenant_id, True)
            raise core.MetaAPIError('network') from exc
    try:
        data = response.json()
    except ValueError:
        data = {}
    error = data.get('error', {}) if isinstance(data, dict) else {}
    error = error if isinstance(error, dict) else {}
    code = error.get('code', 0)
    code = code if type(code) is int else 0
    success = response.is_success and isinstance(data, dict) and bool(data) and not error
    kind = '' if success else core.meta_error_kind(code, 0)
    if response.status_code == 429:
        kind = 'rate_limited'
    elif response.status_code >= 500:
        kind = 'temporary'
    core.meta_track_usage(response.headers, tenant_id, (code or 4) if kind == 'rate_limited' else 0)
    core.meta_request_log(tenant_id, connection_ref, method, f'instagram/{path}', params or {}, 1,
        'success' if success else 'failure', response.status_code, kind, code,
        int((time.monotonic() - started) * 1000), core.meta_usage_snapshot(response.headers))
    core.meta_circuit_record(scope, tenant_id, not success, kind == 'rate_limited')
    if not success:
        raise core.MetaAPIError(kind, code=code, status_code=response.status_code)
    return data


@router.post(BASE + '/instagram/test')
def verify_instagram_test(tenant_id: str, user=Depends(core.tenant_writer)):
    require_enabled(tenant_id)
    config = instagram_test_config(tenant_id)
    if not config:
        raise HTTPException(404, 'Instagram test connection is unavailable')
    selected = config['account_id']
    if core.meta_bound_elsewhere(tenant_id, 'instagram_account', [selected]):
        raise HTTPException(409, 'Instagram account belongs to another workspace')
    try:
        profile = instagram_test_graph(tenant_id, 'GET', 'me', config['access_token'], {'fields': 'user_id,username'})
    except core.MetaAPIError as exc:
        raise HTTPException(core.META_ERROR_STATUS.get(exc.kind, 502), core.META_ERROR_MESSAGES[exc.kind]) from exc
    if (str(profile.get('user_id') or profile.get('id') or '') != selected
            or profile.get('username', '').casefold() != config['username'].casefold()):
        raise HTTPException(403, 'Instagram credential does not match the designated test profile')
    with core.connect() as db:
        core.bind_provider_resource_or_409(db, tenant_id, 'meta', 'instagram_account', selected)
        core.audit(db, user['user_id'], tenant_id, 'meta.instagram.test_verified', {'account_id': selected})
    return {'status': 'verified', 'account_id': selected, 'username': config['username']}


@router.get('/instagram-integration-test.jpg', include_in_schema=False)
def instagram_test_image():
    return FileResponse(core.ROOT / 'static' / 'instagram-test.jpg', media_type='image/jpeg')


@router.post(BASE + '/instagram/check/{operation}')
def check_instagram_test(tenant_id: str, operation: Literal['messages', 'comments', 'insights'], user=Depends(core.tenant_writer)):
    config = instagram_test_config(tenant_id)
    if not config or asset(tenant_id, 'instagram') != config['account_id']:
        raise HTTPException(409, 'Verify the Instagram test profile first')
    selected = config['account_id']
    params = {'fields': 'id', 'limit': 1}
    if operation == 'messages':
        path = f'{selected}/conversations'
        params['platform'] = 'instagram'
    else:
        with core.connect() as db:
            publication = core.qrow(db, """SELECT remote_id FROM meta_social_actions WHERE tenant_id=?
                AND channel='instagram' AND asset_id=? AND kind='post' AND status='sent'
                ORDER BY updated_at DESC LIMIT 1""", (tenant_id, selected))
        if not publication or not valid_id(publication['remote_id']):
            raise HTTPException(409, 'Publish the approved Instagram test post first')
        path = f"{publication['remote_id']}/{operation}"
        if operation == 'insights':
            params = {'metric': 'reach'}
    try:
        result = instagram_test_graph(tenant_id, 'GET', path, config['access_token'], params)
    except core.MetaAPIError as exc:
        raise HTTPException(core.META_ERROR_STATUS.get(exc.kind, 502), core.META_ERROR_MESSAGES[exc.kind]) from exc
    if not isinstance(result.get('data'), list):
        raise HTTPException(502, 'Instagram did not return a valid list')
    with core.connect() as db:
        core.audit(db, user['user_id'], tenant_id, 'meta.instagram.test_read', {'operation': operation})
    result_data = {'status': 'verified', 'operation': operation}
    if operation == 'insights':
        metric = next((row for row in result['data'] if isinstance(row, dict) and row.get('name') == 'reach'), {})
        values = metric.get('values', [])
        value = values[0].get('value') if isinstance(values, list) and values and isinstance(values[0], dict) else None
        result_data['reach'] = value if type(value) is int and value >= 0 else None
    return result_data


@router.post(BASE + '/instagram/facebook-check/{operation}')
def check_instagram_facebook_test(tenant_id: str, operation: Literal['profile', 'partnerships'],
                                  user=Depends(core.tenant_writer)):
    """Verify only the designated Instagram profile and existing partnership permissions."""
    require_enabled(tenant_id)
    config = instagram_test_config(tenant_id)
    if not config or asset(tenant_id, 'instagram') != config['account_id']:
        raise HTTPException(409, 'Verify the Instagram test profile first')
    granted = set(json.loads(core.meta_state(tenant_id).get('granted_scopes', '[]')))
    required = {'instagram_basic', 'pages_read_engagement'}
    if operation == 'partnerships':
        required |= {'instagram_branded_content_ads_brand', 'business_management'}
    if not required.issubset(granted):
        raise HTTPException(409, 'Reconnect the test workspace with the required Instagram permissions')
    selected = config['account_id']
    core.meta_guard(tenant_id)
    token = core.meta_access_token(core.meta_ready_connection(tenant_id))
    path, params = (selected, {'fields': 'id,username'}) if operation == 'profile' else (
        f'{selected}/branded_content_ad_permissions', {'fields': 'permission_status', 'limit': 1})
    try:
        result = core.meta_graph('GET', path, token, params, retry_reads=False)
    except core.MetaAPIError as exc:
        raise HTTPException(core.META_ERROR_STATUS.get(exc.kind, 502), core.META_ERROR_MESSAGES[exc.kind]) from exc
    if operation == 'profile':
        if str(result.get('id', '')) != selected or result.get('username', '').casefold() != config['username'].casefold():
            raise HTTPException(403, 'Facebook Login returned a different Instagram profile')
    elif not isinstance(result.get('data'), list):
        raise HTTPException(502, 'Meta did not return a valid partnership permissions list')
    with core.connect() as db:
        core.audit(db, user['user_id'], tenant_id, 'meta.instagram.facebook_test_read', {'operation': operation})
    return {'status': 'verified', 'operation': operation}


def asset(tenant_id, channel):
    state = core.meta_state(tenant_id)
    resource_type, selected = {
        'facebook': ('page', state.get('page_id', '')),
        'instagram': ('instagram_account', state.get('instagram_id', '')),
        'whatsapp': ('whatsapp_phone', ''),
    }[channel]
    if channel == 'instagram':
        config = instagram_test_config(tenant_id)
        if config:
            selected = config['account_id']
    if channel == 'whatsapp':
        with core.connect() as db:
            row = core.qrow(db, """SELECT resource_id FROM provider_resource_bindings
                WHERE tenant_id=? AND provider='meta' AND resource_type='whatsapp_phone'""", (tenant_id,))
        selected = row['resource_id'] if row else ''
    if not valid_id(selected) or not core.meta_owned_binding(tenant_id, resource_type, selected):
        raise HTTPException(409, 'Connect and verify this channel in the workspace first')
    return selected


def channel_token(tenant_id, channel, selected):
    require_enabled(tenant_id)
    if asset(tenant_id, channel) != selected:
        raise HTTPException(409, 'Selected channel changed')
    core.meta_guard(tenant_id)
    if channel == 'instagram' and (config := instagram_test_config(tenant_id)):
        return config['access_token']
    token = core.meta_access_token(core.meta_connection(tenant_id))
    if channel == 'whatsapp':
        return token
    page_id = asset(tenant_id, 'facebook')
    page, page_token = core.meta_page_context(token, page_id)
    if page['id'] != page_id or not page_token:
        raise HTTPException(409, 'Selected Page permission is missing')
    if channel == 'instagram':
        profile = core.meta_graph('GET', page_id, page_token, {'fields': 'instagram_business_account{id}'})
        if str((profile.get('instagram_business_account') or {}).get('id', '')) != selected:
            raise HTTPException(403, 'Instagram account is not linked to this workspace Page')
    return page_token


def tenant_for_asset(channel, selected):
    if not valid_id(selected):
        return ''
    resource_type = {'facebook': 'page', 'instagram': 'instagram_account',
                     'whatsapp': 'whatsapp_phone'}[channel]
    with core.connect() as db:
        row = core.qrow(db, """SELECT tenant_id FROM provider_resource_bindings
            WHERE provider='meta' AND resource_type=? AND resource_id=?""", (resource_type, selected))
    if not row or not enabled(row['tenant_id']):
        return ''
    try:
        require_enabled(row['tenant_id'])
        return row['tenant_id'] if asset(row['tenant_id'], channel) == selected else ''
    except HTTPException:
        return ''


def ingest_message(channel, selected, contact, remote_id, body, timestamp):
    tenant_id = tenant_for_asset(channel, selected)
    if (not tenant_id or not valid_id(contact) or contact == selected
            or not isinstance(remote_id, str) or not 1 <= len(remote_id) <= 512
            or not isinstance(body, str) or not body.strip()):
        return
    try:
        when = datetime.fromtimestamp(timestamp, timezone.utc)
    except (ValueError, TypeError, OverflowError, OSError):
        return
    if when > datetime.now(timezone.utc) + timedelta(minutes=5):
        return
    with core.connect() as db:
        db.execute("""INSERT INTO meta_social_messages
            (tenant_id,channel,asset_id,contact_id,remote_id,body,occurred_at)
            VALUES(?,?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
            (tenant_id, channel, selected, contact, remote_id,
             body.replace('\0', '')[:10000], when.isoformat(timespec='seconds')))


def ingest_webhook(body):
    """Called only after the existing webhook signature verification."""
    if not isinstance(body, dict) or not isinstance(body.get('entry'), list):
        return
    for entry in body['entry']:
        if not isinstance(entry, dict):
            continue
        selected = str(entry.get('id', ''))
        if body.get('object') in ('page', 'instagram'):
            channel = 'facebook' if body['object'] == 'page' else 'instagram'
            for event in entry.get('messaging', []) if isinstance(entry.get('messaging'), list) else []:
                if not isinstance(event, dict):
                    continue
                msg = event.get('message') or {}
                sender, recipient = event.get('sender') or {}, event.get('recipient') or {}
                if (not isinstance(msg, dict) or not isinstance(sender, dict)
                        or not isinstance(recipient, dict) or msg.get('is_echo')
                        or str(recipient.get('id', '')) != selected):
                    continue
                timestamp = event.get('timestamp')
                if type(timestamp) is int:
                    ingest_message(channel, selected, str(sender.get('id', '')), msg.get('mid'),
                                   msg.get('text'), timestamp / 1000)
        for change in entry.get('changes', []) if isinstance(entry.get('changes'), list) else []:
            if not isinstance(change, dict) or not isinstance(change.get('value'), dict):
                continue
            value = change['value']
            if body.get('object') == 'page' and change.get('field') == 'leadgen':
                tenant_id = tenant_for_asset('facebook', selected)
                lead_id = str(value.get('leadgen_id', ''))
                form_id = str(value.get('form_id', ''))
                if (tenant_id and valid_id(lead_id) and valid_id(form_id)
                        and str(value.get('page_id', '')) == selected):
                    with core.connect() as db:
                        db.execute("""INSERT INTO meta_social_leads
                            (tenant_id,page_id,lead_id,form_id,received_at,status)
                            VALUES(?,?,?,?,?,'pending') ON CONFLICT DO NOTHING""",
                            (tenant_id, selected, lead_id, form_id, core.utcnow()))
            elif body.get('object') == 'whatsapp_business_account' and change.get('field') == 'messages':
                metadata = value.get('metadata') or {}
                phone = str(metadata.get('phone_number_id', '')) if isinstance(metadata, dict) else ''
                for msg in value.get('messages', []) if isinstance(value.get('messages'), list) else []:
                    if isinstance(msg, dict) and msg.get('type') == 'text' and isinstance(msg.get('text'), dict):
                        try:
                            timestamp = int(msg.get('timestamp'))
                        except (TypeError, ValueError):
                            continue
                        ingest_message('whatsapp', phone, str(msg.get('from', '')), msg.get('id'),
                                       msg['text'].get('body'), timestamp)


def instagram_webhook_settings():
    try:
        connection = json.loads(os.getenv('META_INSTAGRAM_TEST_CONNECTION', '{}'))
        webhook = json.loads(os.getenv('META_INSTAGRAM_TEST_WEBHOOK', '{}'))
    except ValueError:
        raise HTTPException(503, 'Instagram test webhook is unavailable')
    tenant_id = connection.get('tenant_id', '') if isinstance(connection, dict) else ''
    config = instagram_test_config(tenant_id)
    if (not config or not isinstance(webhook, dict) or not isinstance(webhook.get('app_secret'), str)
            or not webhook['app_secret'] or not isinstance(webhook.get('verify_token'), str)
            or not webhook['verify_token']):
        raise HTTPException(503, 'Instagram test webhook is unavailable')
    return config, webhook


@router.get('/api/integrations/instagram/test-webhook')
def verify_instagram_webhook(request: Request):
    _, webhook = instagram_webhook_settings()
    if (request.query_params.get('hub.mode') != 'subscribe' or not hmac.compare_digest(
            request.query_params.get('hub.verify_token', ''), webhook['verify_token'])):
        raise HTTPException(403, 'Instagram webhook verification failed')
    return PlainTextResponse(request.query_params.get('hub.challenge', ''))


@router.post('/api/integrations/instagram/test-webhook')
async def receive_instagram_webhook(request: Request):
    config, webhook = instagram_webhook_settings()
    raw = await request.body()
    if len(raw) > 1_000_000:
        raise HTTPException(413, 'Instagram webhook payload is too large')
    expected = 'sha256=' + hmac.new(webhook['app_secret'].encode(), raw, core.hashlib.sha256).hexdigest()
    if not hmac.compare_digest(request.headers.get('x-hub-signature-256', ''), expected):
        raise HTTPException(401, 'Invalid Instagram webhook signature')
    try:
        body = json.loads(raw)
    except ValueError as exc:
        raise HTTPException(400, 'Invalid Instagram webhook payload') from exc
    selected, tenant_id = config['account_id'], config['tenant_id']
    if (not isinstance(body, dict) or body.get('object') != 'instagram'
            or not isinstance(body.get('entry'), list) or tenant_for_asset('instagram', selected) != tenant_id):
        return {'ok': True, 'accepted': 0}
    entries = [entry for entry in body['entry'] if isinstance(entry, dict) and str(entry.get('id')) == selected]
    ingest_webhook({'object': 'instagram', 'entry': entries})
    accepted = 0
    with core.connect() as db:
        settings = core.qrow(db, 'SELECT ingestion_enabled FROM meta_comment_settings WHERE tenant_id=?', (tenant_id,))
    if settings and not settings['ingestion_enabled']:
        return {'ok': True, 'accepted': 0}
    for entry in entries:
        for change in entry.get('changes', []) if isinstance(entry.get('changes'), list) else []:
            if not isinstance(change, dict) or change.get('field') not in ('comments', 'live_comments'):
                continue
            comment = core.meta_comment_payload('instagram', selected, change)
            if (not comment or comment['author_id'] == selected or comment['verb'] in ('remove', 'hide')
                    or not re.fullmatch(r'[0-9_]{1,100}', comment['comment_id'])):
                continue
            event_id, created = core.meta_store_webhook_event(tenant_id, 'instagram', selected,
                                                              change['field'], change)
            if created:
                core.meta_process_comment_event(event_id, tenant_id, comment)
                accepted += 1
    return {'ok': True, 'accepted': accepted}


class WhatsAppBinding(BaseModel):
    business_account_id: str = Field(pattern=ID_PATTERN)
    phone_number_id: str = Field(pattern=ID_PATTERN)


@router.post(BASE + '/whatsapp')
def bind_whatsapp(tenant_id: str, body: WhatsAppBinding, user=Depends(core.tenant_writer)):
    require_enabled(tenant_id)
    core.meta_guard(tenant_id)
    token = core.meta_access_token(core.meta_connection(tenant_id))
    try:
        phones = core.meta_get_all(f'{body.business_account_id}/phone_numbers', token, {'fields': 'id'}, 100)
    except core.MetaAPIError as exc:
        raise core.meta_failure(tenant_id, exc, 'WhatsApp phone verification failed') from exc
    if body.phone_number_id not in {str(p.get('id', '')) for p in phones}:
        raise HTTPException(403, 'This phone is not accessible in the supplied WhatsApp account')
    with core.connect() as db:
        core.bind_provider_resource_or_409(db, tenant_id, 'meta', 'whatsapp_phone', body.phone_number_id)
        core.audit(db, user['user_id'], tenant_id, 'meta.social.whatsapp_bound', {})
    return {'ok': True}


def permitted_channels(tenant_id):
    result = {}
    for channel in ('facebook', 'instagram', 'whatsapp'):
        try:
            result[channel] = asset(tenant_id, channel)
        except HTTPException:
            continue
    return result


@router.get(BASE)
def dashboard(tenant_id: str, user=Depends(core.tenant_member)):
    if user['role'] not in ('owner', 'manager'):
        raise HTTPException(403, 'Manager or owner access required')
    require_enabled(tenant_id)
    selected = permitted_channels(tenant_id)
    with core.connect() as db:
        config = core.qrow(db, 'SELECT automatic_leads,comment_match,comment_reply FROM meta_social_settings WHERE tenant_id=?',
                           (tenant_id,)) or {'automatic_leads': 0, 'comment_match': '', 'comment_reply': ''}
        messages, comments, leads = [], [], []
        for channel, resource in selected.items():
            messages += core.qrows(db, """SELECT channel,contact_id,body,occurred_at,
                remote_id FROM meta_social_messages WHERE tenant_id=? AND channel=? AND asset_id=?
                ORDER BY occurred_at DESC LIMIT 100""", (tenant_id, channel, resource))
            if channel != 'whatsapp':
                comments += core.qrows(db, """SELECT id,comment_text,asset_type,status,created_at
                    FROM meta_comment_actions WHERE tenant_id=? AND asset_type=? AND asset_id=?
                    ORDER BY created_at DESC LIMIT 100""", (tenant_id, channel, resource))
        if selected.get('facebook'):
            leads = core.qrows(db, """SELECT lead_id,form_id,received_at,status,encrypted_details
                FROM meta_social_leads WHERE tenant_id=? AND page_id=? ORDER BY received_at DESC LIMIT 100""",
                (tenant_id, selected['facebook']))
        for lead in leads:
            details = lead.pop('encrypted_details')
            lead['fields'] = json.loads(core.google_cipher().decrypt(details.encode())) if details else []
        actions = core.qrows(db, """SELECT id,channel,asset_id,kind,status,due_at,remote_id,target_id
            FROM meta_social_actions WHERE tenant_id=? ORDER BY updated_at DESC LIMIT 100""", (tenant_id,))
    actions = [row for row in actions if selected.get(row['channel']) == row['asset_id']]
    return {'channels': selected, 'messages': sorted(messages, key=lambda x: x['occurred_at'], reverse=True),
            'comments': comments, 'leads': leads, 'actions': actions, 'automation': config}


@router.post(BASE + '/ads-mcp/test')
def ads_mcp_test(tenant_id: str, user=Depends(core.tenant_writer), read_account: bool = False):
    """Discover capabilities or read the selected account using the workspace token."""
    require_enabled(tenant_id)
    connection = core.meta_ready_connection(tenant_id)
    if not core.meta_owned_binding(tenant_id, 'ad_account', connection['customer_id']):
        raise HTTPException(409, 'Verify the selected Meta ad account first')
    granted = set(json.loads(core.meta_state(tenant_id).get('granted_scopes', '[]')))
    if 'ads_mcp_management' not in granted or not granted.intersection({'ads_read', 'ads_management'}):
        raise HTTPException(409, 'Reconnect Meta Ads to grant Ads MCP access')
    core.meta_guard(tenant_id)
    token = core.meta_access_token(connection)
    account_id = str(connection['customer_id']).removeprefix('act_')
    if not valid_id(account_id):
        raise HTTPException(409, 'Invalid selected Meta ad account')
    method = 'tools/call' if read_account else 'tools/list'
    payload = {'jsonrpc': '2.0', 'method': method, 'id': 1}
    if read_account:
        payload['params'] = {'name': 'ads_get_ad_entities', 'arguments': {
            'ad_account_id': account_id, 'level': 'ad_account', 'fields': ['id', 'name']}}
    endpoint = f'mcp/{method}'
    started = time.monotonic()
    with core._META_CONCURRENCY:
        try:
            scope, connection_ref = core.meta_rate_acquire(tenant_id)
        except core.MetaAPIError as exc:
            raise HTTPException(429, exc.user_message()) from exc
        try:
            response = httpx.post('https://mcp.facebook.com/ads',
                                  headers={'Authorization': f'Bearer {token}',
                                           'Accept': 'application/json, text/event-stream'},
                                  json=payload,
                                  timeout=25, follow_redirects=False)
        except httpx.HTTPError as exc:
            core.meta_request_log(tenant_id, connection_ref, 'POST', endpoint, {}, 1,
                                  'failure', 0, 'network', 0, int((time.monotonic() - started) * 1000), {})
            core.meta_circuit_record(scope, tenant_id, True)
            raise HTTPException(502, 'Meta Ads MCP connection failed') from exc
    core.meta_track_usage(response.headers, tenant_id, 4 if response.status_code == 429 else 0)
    data = {}
    try:
        if 'text/event-stream' in response.headers.get('content-type', ''):
            for line in response.text.splitlines():
                if line.startswith('data:'):
                    event = json.loads(line[5:].strip())
                    if isinstance(event, dict) and event.get('id') == 1:
                        data = event
                        break
        else:
            data = response.json()
    except ValueError:
        pass
    result = data.get('result') if isinstance(data, dict) and data.get('id') == 1 else None
    tools = result.get('tools') if isinstance(result, dict) else None
    names = [item['name'] for item in tools if isinstance(item, dict) and
             isinstance(item.get('name'), str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', item['name'])] if isinstance(tools, list) else []
    account_verified = (read_account and isinstance(result, dict) and not result.get('isError') and
                        bool(re.search(r'(?<!\d)' + re.escape(account_id) + r'(?!\d)',
                                       json.dumps(result))))
    success = response.is_success and (account_verified if read_account else bool(names)) and not data.get('error')
    core.meta_request_log(tenant_id, connection_ref, 'POST', endpoint, {}, 1,
                          'success' if success else 'failure', response.status_code,
                          '' if success else 'mcp_error', 0, int((time.monotonic() - started) * 1000),
                          core.meta_usage_snapshot(response.headers))
    core.meta_circuit_record(scope, tenant_id, not success, response.status_code == 429)
    with core.connect() as db:
        core.audit(db, user['user_id'], tenant_id, 'meta.ads_mcp.test',
                   {'success': success, 'http_status': response.status_code, 'tool_count': len(names),
                    'read_account': read_account})
    if not success:
        status = 429 if response.status_code == 429 else 502
        operation = 'verify the selected account' if read_account else 'return tools'
        raise HTTPException(status, f'Meta Ads MCP did not {operation} (HTTP {response.status_code})')
    if read_account:
        return {'status': 'account_verified', 'account_id': connection['customer_id']}
    return {'status': 'connected', 'tool_count': len(names), 'tools': sorted(set(names))}


class Automation(BaseModel):
    automatic_leads: bool = False
    comment_match: str = Field(default='', max_length=200)
    comment_reply: str = Field(default='', max_length=1000)


@router.post(BASE + '/automation')
def configure_automation(tenant_id: str, body: Automation, user=Depends(core.tenant_writer)):
    require_enabled(tenant_id)
    match, reply = body.comment_match.strip().casefold(), body.comment_reply.strip()
    if bool(match) != bool(reply) or (match and core.meta_classify_comment(match)[0] != 'routine'):
        raise HTTPException(422, 'Provide a routine exact comment match and approved reply, or leave both empty')
    with core.connect() as db:
        db.execute('''INSERT INTO meta_social_settings(tenant_id,automatic_leads,comment_match,comment_reply,updated_by,updated_at)
            VALUES(?,?,?,?,?,?) ON CONFLICT(tenant_id) DO UPDATE SET automatic_leads=excluded.automatic_leads,
            comment_match=excluded.comment_match,comment_reply=excluded.comment_reply,updated_by=excluded.updated_by,updated_at=excluded.updated_at''',
            (tenant_id, int(body.automatic_leads), match, reply, user['user_id'], core.utcnow()))
        core.audit(db, user['user_id'], tenant_id, 'meta.social.automation_updated',
                   {'automatic_leads': body.automatic_leads, 'automatic_comments': bool(match)})
    return {'ok': True}


class Reply(BaseModel):
    request_id: str = Field(pattern=r'^[0-9a-f-]{36}$')
    text: str = Field(min_length=1, max_length=1000)


class Post(BaseModel):
    request_id: str = Field(pattern=r'^[0-9a-f-]{36}$')
    channel: Literal['facebook', 'instagram']
    text: str = Field(min_length=1, max_length=2200)
    image_url: str = Field(default='', max_length=2000)
    due_at: datetime


def enqueue(tenant_id, request_id, channel, kind, target, selected, data, due_at, user):
    require_enabled(tenant_id)
    if not data.get('text', '').strip() or '\0' in data['text']:
        raise HTTPException(422, 'Enter valid message or post text')
    payload = json.dumps(data, sort_keys=True, ensure_ascii=False)
    with core.connect() as db:
        db.execute("""INSERT INTO meta_social_actions(tenant_id,id,channel,asset_id,kind,target_id,
            payload,due_at,status,created_by,updated_at) VALUES(?,?,?,?,?,?,?,?,'queued',?,?)
            ON CONFLICT DO NOTHING""", (tenant_id, request_id, channel, selected, kind, target, payload,
                                       due_at, user['user_id'], core.utcnow()))
        row = core.qrow(db, 'SELECT * FROM meta_social_actions WHERE tenant_id=? AND id=?', (tenant_id, request_id))
        if any(row[key] != value for key, value in (('channel', channel), ('asset_id', selected),
                ('target_id', target), ('kind', kind), ('payload', payload), ('due_at', due_at))):
            raise HTTPException(409, 'Request ID was already used for another action')
        core.audit(db, user['user_id'], tenant_id, 'meta.social.queued', {'action_id': request_id, 'kind': kind})
    return {'id': request_id, 'status': row['status']}


def post_action(tenant_id, item):
    channel, selected = item['channel'], item['asset_id']
    token = channel_token(tenant_id, channel, selected)
    graph = partial(instagram_test_graph, tenant_id) if channel == 'instagram' and instagram_test_config(tenant_id) else core.meta_graph
    data = json.loads(item['payload'])
    if item['kind'] == 'comment':
        edge = 'comments' if channel == 'facebook' else 'replies'
        return graph('POST', f"{item['target_id']}/{edge}", token, {'message': data['text']}).get('id')
    if item['kind'] == 'message':
        if channel == 'whatsapp':
            message = {'messaging_product': 'whatsapp', 'to': item['target_id'], 'type': 'text',
                       'text': json.dumps({'body': data['text']})}
            result = graph('POST', f'{selected}/messages', token, message)
            return (result.get('messages') or [{}])[0].get('id')
        message = {'recipient': json.dumps({'id': item['target_id']}),
                   'message': json.dumps({'text': data['text']})}
        if channel == 'facebook':
            message['messaging_type'] = 'RESPONSE'
        return graph('POST', f'{selected}/messages', token, message).get('message_id')
    if channel == 'facebook':
        if data['image_url']:
            return graph('POST', f'{selected}/photos', token,
                                   {'url': data['image_url'], 'caption': data['text']}).get('id')
        return graph('POST', f'{selected}/feed', token, {'message': data['text']}).get('id')
    container = graph('POST', f'{selected}/media', token,
                                {'image_url': data['image_url'], 'caption': data['text']}).get('id')
    if not container:
        return ''
    return graph('POST', f'{selected}/media_publish', token, {'creation_id': container}).get('id')


def execute(tenant_id, request_id):
    require_enabled(tenant_id)
    with core.connect() as db:
        item = core.qrow(db, 'SELECT * FROM meta_social_actions WHERE tenant_id=? AND id=?', (tenant_id, request_id))
        if not item:
            raise HTTPException(404, 'Social action not found')
        if item['status'] != 'queued':
            return {'id': request_id, 'status': item['status']}
        if item['due_at'] > core.utcnow():
            raise HTTPException(409, 'This publication is not due yet')
        if item['kind'] == 'message':
            incoming = core.qrow(db, """SELECT occurred_at FROM meta_social_messages
                WHERE tenant_id=? AND channel=? AND asset_id=? AND contact_id=?
                ORDER BY occurred_at DESC LIMIT 1""",
                (tenant_id, item['channel'], item['asset_id'], item['target_id']))
            if not core.meta_messenger_reply_window(incoming):
                raise HTTPException(409, 'The 24-hour reply window is closed')
    if asset(tenant_id, item['channel']) != item['asset_id']:
        raise HTTPException(409, 'Selected channel changed')
    core.meta_guard(tenant_id)
    with core.connect() as db:
        claimed = db.execute("""UPDATE meta_social_actions SET status='sending',updated_at=?
            WHERE tenant_id=? AND id=? AND status='queued'""",
            (core.utcnow(), tenant_id, request_id)).rowcount
    if claimed != 1:
        return {'id': request_id, 'status': 'already_claimed'}
    status, remote, error = 'unknown', '', ''
    try:
        result = post_action(tenant_id, item)
        if isinstance(result, str) and result:
            status, remote = 'sent', result
    except core.MetaAPIError as exc:
        error = core.META_ERROR_MESSAGES[exc.kind]
        if exc.code:
            error += f' (Meta error {exc.code})'
        if exc.kind not in ('network', 'temporary'):
            status = 'failed'
    except HTTPException as exc:
        status = 'failed'
        error = f'Social action could not be authorized (HTTP {exc.status_code}).'
    finally:
        with core.connect() as db:
            db.execute('UPDATE meta_social_actions SET status=?,remote_id=?,updated_at=? WHERE tenant_id=? AND id=?',
                       (status, remote, core.utcnow(), tenant_id, request_id))
            core.audit(db, item['created_by'], tenant_id, 'meta.social.delivery', {'action_id': request_id, 'status': status, 'error': error})
    return {'id': request_id, 'status': status, 'error': error}


@router.post(BASE + '/messages/{channel}/{contact_id}/reply')
def reply_message(tenant_id: str, channel: CHANNELS, contact_id: str,
                  body: Reply, user=Depends(core.tenant_writer)):
    require_enabled(tenant_id)
    selected = asset(tenant_id, channel)
    with core.connect() as db:
        incoming = core.qrow(db, """SELECT occurred_at FROM meta_social_messages
            WHERE tenant_id=? AND channel=? AND asset_id=? AND contact_id=?
            ORDER BY occurred_at DESC LIMIT 1""", (tenant_id, channel, selected, contact_id))
    if not core.meta_messenger_reply_window(incoming):
        raise HTTPException(409, 'A recent incoming message is required')
    enqueue(tenant_id, body.request_id, channel, 'message', contact_id, selected,
            {'text': body.text.strip()}, '', user)
    return execute(tenant_id, body.request_id)


@router.post(BASE + '/comments/{comment_id}/reply')
def reply_comment(tenant_id: str, comment_id: str, body: Reply, user=Depends(core.tenant_writer)):
    require_enabled(tenant_id)
    with core.connect() as db:
        row = core.qrow(db, 'SELECT * FROM meta_comment_actions WHERE tenant_id=? AND id=?', (tenant_id, comment_id))
    if not row or row['asset_type'] not in ('facebook', 'instagram'):
        raise HTTPException(404, 'Comment not found')
    if row['status'] != 'awaiting_human':
        raise HTTPException(409, 'Comment already handled')
    channel, selected = row['asset_type'], row['asset_id']
    if asset(tenant_id, channel) != selected or not re.fullmatch(r'[0-9_]{1,100}', row['comment_id']):
        raise HTTPException(409, 'Comment does not belong to the selected account')
    # One deterministic request per comment prevents duplicate replies after an uncertain response.
    request_id = core.hashlib.sha256(f'{tenant_id}:{channel}:{row["comment_id"]}'.encode()).hexdigest()
    enqueue(tenant_id, request_id, channel, 'comment', row['comment_id'], selected,
            {'text': body.text.strip()}, '', user)
    result = execute(tenant_id, request_id)
    with core.connect() as db:
        db.execute('UPDATE meta_comment_actions SET status=?,updated_at=? WHERE tenant_id=? AND id=?',
                   (result['status'], core.utcnow(), tenant_id, comment_id))
    return result


@router.post(BASE + '/posts')
def schedule_post(tenant_id: str, body: Post, user=Depends(core.tenant_writer)):
    require_enabled(tenant_id)
    selected = asset(tenant_id, body.channel)
    if body.due_at.tzinfo is None:
        raise HTTPException(422, 'Specify a timezone for publication')
    if body.image_url:
        url = urlparse(body.image_url)
        if url.scheme != 'https' or not url.hostname or url.username or url.password:
            raise HTTPException(422, 'Provide a public HTTPS image URL')
    if body.channel == 'instagram' and not body.image_url:
        raise HTTPException(422, 'Instagram requires an image')
    due = body.due_at.astimezone(timezone.utc).isoformat(timespec='seconds')
    return enqueue(tenant_id, body.request_id, body.channel, 'post', '', selected,
                   {'text': body.text.strip(), 'image_url': body.image_url}, due, user)


@router.post(BASE + '/posts/{request_id}/cancel')
def cancel_post(tenant_id: str, request_id: str, user=Depends(core.tenant_writer)):
    require_enabled(tenant_id)
    with core.connect() as db:
        count = db.execute("""UPDATE meta_social_actions SET status='cancelled',updated_at=?
            WHERE tenant_id=? AND id=? AND kind='post' AND status='queued'""",
            (core.utcnow(), tenant_id, request_id)).rowcount
        if not count:
            raise HTTPException(409, 'Only queued publications can be cancelled')
        core.audit(db, user['user_id'], tenant_id, 'meta.social.cancelled', {'action_id': request_id})
    return {'ok': True}


@router.post(BASE + '/posts/{request_id}/publish')
def publish_post(tenant_id: str, request_id: str, user=Depends(core.tenant_writer)):
    with core.connect() as db:
        if not core.qrow(db, "SELECT id FROM meta_social_actions WHERE tenant_id=? AND id=? AND kind='post'",
                         (tenant_id, request_id)):
            raise HTTPException(404, 'Publication not found')
    return execute(tenant_id, request_id)


@router.post(BASE + '/leads/{lead_id}/import')
def import_lead(tenant_id: str, lead_id: str, user=Depends(core.tenant_writer)):
    require_enabled(tenant_id)
    selected = asset(tenant_id, 'facebook')
    with core.connect() as db:
        lead = core.qrow(db, """SELECT * FROM meta_social_leads
            WHERE tenant_id=? AND page_id=? AND lead_id=?""", (tenant_id, selected, lead_id))
    if not lead:
        raise HTTPException(404, 'Lead not received for this Page')
    if lead['status'] == 'imported':
        return {'status': 'imported'}
    token = channel_token(tenant_id, 'facebook', selected)
    try:
        result = core.meta_graph('GET', lead_id, token, {'fields': 'id,form_id,field_data'})
    except core.MetaAPIError as exc:
        raise core.meta_failure(tenant_id, exc, 'Lead retrieval failed') from exc
    if str(result.get('id')) != lead_id or str(result.get('form_id')) != lead['form_id']:
        raise HTTPException(502, 'Meta returned an unexpected lead or form')
    fields = result.get('field_data')
    if not isinstance(fields, list):
        raise HTTPException(502, 'Meta did not return lead fields')
    encrypted = core.google_cipher().encrypt(json.dumps(fields, ensure_ascii=False).encode()).decode()
    with core.connect() as db:
        db.execute("""UPDATE meta_social_leads SET status='imported',encrypted_details=?
            WHERE tenant_id=? AND page_id=? AND lead_id=?""", (encrypted, tenant_id, selected, lead_id))
        core.audit(db, user['user_id'], tenant_id, 'meta.social.lead_imported', {})
    return {'status': 'imported'}


@router.post('/api/internal/meta/social-publish')
def publish_due(request: Request):
    secret = os.getenv('META_SOCIAL_SCHEDULE_SECRET', '')
    if not secret or not hmac.compare_digest(request.headers.get('authorization', ''), f'Bearer {secret}'):
        raise HTTPException(401, 'Unauthorized')
    with core.connect() as db:
        due = core.qrows(db, """SELECT tenant_id,id FROM meta_social_actions WHERE kind='post'
            AND status='queued' AND due_at<=? ORDER BY due_at LIMIT 20""", (core.utcnow(),))
    for row in due:
        if not enabled(row['tenant_id']):
            continue
        try:
            require_enabled(row['tenant_id'])
        except HTTPException:
            continue
        # One item per tick; no retry for failed or uncertain deliveries.
        return execute(row['tenant_id'], row['id'])
    with core.connect() as db:
        configs = core.qrows(db, 'SELECT * FROM meta_social_settings')
    for config in configs:
        tenant_id = config['tenant_id']
        if not enabled(tenant_id):
            continue
        try:
            require_enabled(tenant_id)
        except HTTPException:
            continue
        if config['automatic_leads']:
            with core.connect() as db:
                lead = core.qrow(db, """SELECT lead_id FROM meta_social_leads WHERE tenant_id=?
                    AND status='pending' AND received_at>=? ORDER BY received_at LIMIT 1""", (tenant_id, config['updated_at']))
                claimed = 0
                if lead:
                    claimed = db.execute("""UPDATE meta_social_leads SET status='importing'
                        WHERE tenant_id=? AND lead_id=? AND status='pending'""",
                        (tenant_id, lead['lead_id'])).rowcount
            if lead and claimed == 1:
                try:
                    return import_lead(tenant_id, lead['lead_id'], {'user_id': config['updated_by']})
                except Exception:
                    with core.connect() as db:
                        db.execute("UPDATE meta_social_leads SET status='failed' WHERE tenant_id=? AND lead_id=? AND status='importing'",
                                   (tenant_id, lead['lead_id']))
                    raise
        if config['comment_match'] and config['comment_reply']:
            with core.connect() as db:
                candidates = core.qrows(db, """SELECT id,asset_id,author_id,comment_text,asset_type FROM meta_comment_actions
                    WHERE tenant_id=? AND status='awaiting_human' AND classification='routine' AND created_at>=?
                    ORDER BY created_at DESC LIMIT 100""", (tenant_id, config['updated_at']))
            selected_channels = permitted_channels(tenant_id)
            for comment in candidates:
                if (selected_channels.get(comment['asset_type']) == comment['asset_id']
                        and comment['author_id'] and comment['author_id'] != comment['asset_id']
                        and comment['comment_text'].strip().casefold() == config['comment_match']):
                    return reply_comment(tenant_id, comment['id'],
                        Reply(request_id='00000000-0000-4000-8000-000000000000', text=config['comment_reply']),
                        {'user_id': config['updated_by']})
    return {'status': 'nothing_due'}
