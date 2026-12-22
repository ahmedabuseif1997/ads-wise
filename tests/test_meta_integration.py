"""Meta Marketing API integration: OAuth, assets, sync, health, Seed validation, owner approval, isolation.

Every Graph call is served by FakeMeta; no test ever reaches Meta or creates real ads.
"""
import json
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

os.environ.setdefault('ADMIN_EMAIL', 'owner@example.com')
os.environ.setdefault('ADMIN_PASSWORD', 'really-long-integration-password-123')
os.environ.setdefault('COOKIE_SECURE', 'false')

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from app import main

REAL_META_GRAPH = main.meta_graph


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, 'DB_PATH', tmp_path / 'adsagent.db')
    for name in ('AI_API_KEY', 'MINIMAX_API_KEY', 'ARK_API_KEY', 'TIKTOK_APP_ID', 'TIKTOK_APP_SECRET',
                 'TIKTOK_AUTHORIZATION_URL', 'GOOGLE_GROWTH_CLIENT_ID', 'GOOGLE_GROWTH_CLIENT_SECRET',
                 'RESEND_API_KEY'):
        monkeypatch.setattr(main, name, '')
    monkeypatch.setattr(main, 'META_MIN_INTERVAL_SECONDS', 0)
    monkeypatch.setattr(main, 'META_JITTER_MAX_SECONDS', 0)
    monkeypatch.setattr(main, 'META_RATE_REFILL_PER_SECOND', 1000)
    main._LOGIN_ATTEMPTS.clear()
    main.init_db()
    with TestClient(main.app) as c:
        yield c


def session(client):
    r = client.post('/api/login', json={'email': os.environ['ADMIN_EMAIL'], 'password': os.environ['ADMIN_PASSWORD']})
    assert r.status_code == 200
    boot = client.get('/api/bootstrap').json()
    return boot['tenants'][0]['id'], {'X-CSRF-Token': boot['csrf']}


def meta_draft(**overrides):
    body = {'name': 'Wellness weekends', 'provider': 'meta', 'objective': 'bookings',
            'service': 'Spa Massage', 'brief': 'Promote our sessions', 'copy': 'Take time to unwind.',
            'landing_url': 'https://example.com/book', 'budget_aed': '200.00',
            'audience_location': 'Abu Dhabi, UAE', 'audience_age_min': 25, 'audience_age_max': 55,
            'audience_gender': 'all', 'audience_interests': 'massage, wellness',
            'placements': 'Instagram and Facebook feeds',
            'image_urls': 'https://cdn.example.com/massage.jpg', 'call_to_action': 'BOOK_NOW'}
    body.update(overrides)
    return body


def launch(daily='25', days=7):
    return {'version': 1, 'daily_budget_aed': daily, 'duration_days': days, 'countries': ['AE'],
            'interest_ids': [], 'primary_text': 'Book a relaxing massage today.', 'headline': 'Relax at Be Relax',
            'image_url': 'https://example.com/massage.jpg', 'final_url': 'https://example.com/book',
            'call_to_action': 'BOOK_NOW', 'conversion_event': 'SCHEDULE'}


class FakeMeta:
    """In-memory Graph API: two Meta users with their own (partly overlapping) assets."""

    def __init__(self):
        self.calls = []
        self.errors = {}
        self.next_id = 90000
        self.objects = {}
        self.codes = {'code-A': 'token-A', 'code-B': 'token-B'}
        self.users = {
            'token-A': {'user_id': 'meta-user-a', 'scopes': list(main.META_REQUIRED_SCOPES), 'valid': True,
                        'expires_in': 50 * 86400,
                        'ad_accounts': {'act_111': {'name': 'Spa A Ads', 'currency': 'AED',
                                                    'timezone_name': 'Asia/Dubai', 'account_status': 1}},
                        'pages': [{'id': '501', 'name': 'Spa A', 'tasks': ['ADVERTISE', 'ANALYZE']},
                                  {'id': '502', 'name': 'Analytics only', 'tasks': ['ANALYZE']}],
                        'instagram': {'act_111': [{'id': '601', 'username': 'spa_a'}]},
                        'pixels': {'act_111': [{'id': '70100001', 'name': 'Spa A Pixel'}]}},
            # An agency user who can also see Spa A's assets, which must stay exclusive to workspace A.
            'token-B': {'user_id': 'meta-user-b', 'scopes': list(main.META_REQUIRED_SCOPES), 'valid': True,
                        'expires_in': 50 * 86400,
                        'ad_accounts': {'act_222': {'name': 'Spa B Ads', 'currency': 'AED',
                                                    'timezone_name': 'Asia/Dubai', 'account_status': 1},
                                        'act_111': {'name': 'Spa A Ads', 'currency': 'AED',
                                                    'timezone_name': 'Asia/Dubai', 'account_status': 1}},
                        'pages': [{'id': '503', 'name': 'Spa B', 'tasks': ['ADVERTISE']},
                                  {'id': '501', 'name': 'Spa A', 'tasks': ['ADVERTISE']}],
                        'instagram': {'act_222': [], 'act_111': [{'id': '601', 'username': 'spa_a'}]},
                        'pixels': {'act_222': [{'id': '70200002', 'name': 'Spa B Pixel'}],
                                   'act_111': [{'id': '70100001', 'name': 'Spa A Pixel'}]}},
        }
        self.campaign_rows = {'act_111': [{'id': '8001', 'name': 'Existing A', 'status': 'ACTIVE',
                                           'effective_status': 'ACTIVE', 'objective': 'OUTCOME_TRAFFIC'}],
                              'act_222': []}
        self.adset_rows = {'act_111': [{'id': '8101', 'name': 'Existing ad set', 'status': 'ACTIVE',
                                       'effective_status': 'ACTIVE', 'campaign_id': '8001'}],
                           'act_222': []}
        self.ad_rows = {'act_111': [{'id': '8201', 'name': 'Existing ad', 'status': 'ACTIVE',
                                     'effective_status': 'ACTIVE', 'campaign_id': '8001',
                                     'adset_id': '8101'}],
                        'act_222': []}
        self.insight_rows = {'act_111': [{'campaign_id': '8001', 'campaign_name': 'Existing A', 'spend': '120.50',
                                          'impressions': '10000', 'clicks': '250',
                                          'actions': [{'action_type': 'lead', 'value': '7'},
                                                      {'action_type': 'offsite_conversion.fb_pixel_lead', 'value': '7'},
                                                      {'action_type': 'schedule_total', 'value': '3'},
                                                      {'action_type': 'link_click', 'value': '250'}]}],
                             'act_222': []}
        self.daily_rows = {'act_111': [{'date_start': '2026-11-01', 'spend': '120.50', 'impressions': '10000',
                                        'clicks': '250', 'actions': [{'action_type': 'lead', 'value': '7'}]}],
                           'act_222': []}
        self.fail_exchange = False
        self.page_posts = {'501': [{'id': f'501_{1000 + i}', 'message': f'Spa A post {i}: unwind with a 60-minute massage',
                                    'created_time': f'2026-10-{20 - i:02d}T09:00:00+0000',
                                    'full_picture': f'https://scontent.xx.fbcdn.net/v/post{i}.jpg',
                                    'permalink_url': f'https://www.facebook.com/501/posts/{1000 + i}',
                                    'is_eligible_for_promotion': i != 3} for i in range(12)]}
        self.seed_reviews = []
        self.seed_verdict = {'decision': 'pass', 'summary': 'Clear, compliant spa offer.', 'issues': []}
        self.remote = {'8001': {'account': 'act_111', 'status': 'ACTIVE'},
                       '8002': {'account': 'act_222', 'status': 'ACTIVE'}}

    def posts(self):
        return [call for call in self.calls if call[0] == 'POST']

    def __call__(self, method, path, access_token='', params=None, timeout=25, allow_during_cooldown=False):
        params = dict(params or {})
        self.calls.append((method, path, access_token, params))
        if (method, path) in self.errors:
            raise self.errors[(method, path)]
        if path == 'oauth/access_token':
            if 'code' in params:
                assert params['redirect_uri'] == 'https://ads-wise.com/api/integrations/meta/callback'
                token = self.codes.get(params['code'])
                if not token:
                    raise main.MetaAPIError('invalid_request', 'Invalid verification code', 100)
                return {'access_token': f'short-{token}'}
            if self.fail_exchange:
                raise main.MetaAPIError('invalid_request', 'This token type cannot be exchanged', 100)
            return {'access_token': params['fb_exchange_token'].removeprefix('short-'), 'token_type': 'bearer',
                    'expires_in': 60 * 86400}
        if path == 'debug_token':
            assert params['access_token'] == f'{main.META_APP_ID}|{main.META_APP_SECRET}'
            user = self.users.get(params['input_token'])
            if not user:
                return {'data': {'is_valid': False, 'app_id': main.META_APP_ID}}
            return {'data': {'is_valid': user['valid'], 'app_id': user.get('app_id', main.META_APP_ID),
                             'user_id': user['user_id'], 'expires_at': user.get('expires_at', int(time.time()) + user.get('expires_in', 0)),
                             'data_access_expires_at': int(time.time()) + 80 * 86400, 'scopes': user['scopes'],
                             'granular_scopes': user.get('granular', []), 'type': user.get('type', 'USER')}}
        if access_token.startswith('page-token-'):  # Page token issued for one request only
            page_id = access_token.removeprefix('page-token-')
            if path == f'{page_id}/posts':
                return {'data': self.page_posts.get(page_id, [])[:int(params.get('limit', 25))]}
            post = next((item for item in self.page_posts.get(page_id, []) if item['id'] == path), None)
            if post:
                return post
            raise main.MetaAPIError('asset_unavailable', 'Unsupported get request', 100, 33)
        user = self.users.get(access_token)
        if not user:
            raise main.MetaAPIError('token_invalid', 'Invalid OAuth access token', 190)
        page = next((item for item in user['pages'] if item['id'] == path), None)
        if page and method == 'GET':
            data = {'id': page['id'], 'name': page['name'],
                    'picture': {'data': {'url': f"https://scontent.xx.fbcdn.net/v/page{page['id']}.jpg"}}}
            if 'access_token' in params.get('fields', ''):
                data['access_token'] = f"page-token-{page['id']}"
            return data
        granted = set(user['scopes']) | {item['scope'] for item in user.get('granular', [])}
        ad_access = user.get('ads_access', bool(granted & {'ads_read', 'ads_management'}))
        if (path == 'me/adaccounts' or re.match(r'act_\d+', path)) and not ad_access:
            raise main.MetaAPIError('missing_permission', '(#200) Requires ads_read or ads_management', 200)
        if path == 'me/adaccounts':
            return {'data': [{'id': key, 'account_id': key[4:], **value} for key, value in user['ad_accounts'].items()]}
        if path == 'me/accounts':
            return {'data': user['pages']}
        edge = re.fullmatch(r'(act_\d+)/(instagram_accounts|adspixels|campaigns|insights|adsets|adcreatives|ads)', path)
        if edge:
            account, name = edge.groups()
            if account not in user['ad_accounts']:
                raise main.MetaAPIError('asset_unavailable', 'Unsupported get request', 100, 33)
            if method == 'GET':
                if name == 'instagram_accounts':
                    return {'data': user['instagram'].get(account, [])}
                if name == 'adspixels':
                    return {'data': user['pixels'].get(account, [])}
                if name == 'campaigns':
                    return {'data': self.campaign_rows.get(account, [])}
                if name == 'adsets':
                    return {'data': self.adset_rows.get(account, [])}
                if name == 'ads':
                    return {'data': self.ad_rows.get(account, [])}
                if name == 'insights':
                    rows = self.daily_rows if params.get('level') == 'account' else self.insight_rows
                    return {'data': rows.get(account, [])}
            self.next_id += 1
            object_id = str(self.next_id)
            self.objects[object_id] = {'account': account, 'edge': name, 'params': params,
                                       'status': params.get('status', '')}
            if name == 'campaigns':
                self.remote[object_id] = self.objects[object_id]
            return {'id': object_id}
        if re.fullmatch(r'act_\d+', path):
            if path not in user['ad_accounts']:
                raise main.MetaAPIError('asset_unavailable', 'Unsupported get request', 100, 33)
            return {'id': path, **user['ad_accounts'][path]}
        if re.fullmatch(r'\d+', path):
            item = self.remote.get(path) or self.objects.get(path)
            if not item or item['account'] not in user['ad_accounts']:
                raise main.MetaAPIError('asset_unavailable', 'Unsupported get request', 100, 33)
            if method == 'GET':
                return {'id': path, 'account_id': item['account'][4:], 'effective_status': item['status']}
            item.update({key: value for key, value in params.items()
                         if key not in ('access_token', 'appsecret_proof')})
            return {'success': True}
        raise AssertionError(f'Unexpected Graph call {method} {path}')


@pytest.fixture
def fake(monkeypatch):
    graph = FakeMeta()
    monkeypatch.setattr(main, 'PUBLIC_ORIGIN', 'https://ads-wise.com')
    monkeypatch.setattr(main, 'GOOGLE_TOKEN_ENCRYPTION_KEY', Fernet.generate_key().decode())
    monkeypatch.setattr(main, 'META_APP_ID', 'meta-app')
    monkeypatch.setattr(main, 'META_APP_SECRET', 'meta-secret')
    monkeypatch.setattr(main, 'META_LOGIN_CONFIG_ID', 'cfg-123')
    monkeypatch.setattr(main, 'meta_graph', graph)
    monkeypatch.setattr(main, 'ARK_API_KEY', 'ark-test-key')
    monkeypatch.setattr(main, 'ARK_BASE_URL', 'https://ark.ap-southeast.bytepluses.com/api/v3')
    monkeypatch.setattr(main, 'ARK_MODEL', 'seed-2-0-pro-260328')

    def seed_review(review):
        graph.seed_reviews.append(review)
        return graph.seed_verdict
    monkeypatch.setattr(main, 'seed_review_meta_change', seed_review)
    return graph


def connect_meta(client, tid, hdr, code):
    start = client.post(f'/api/workspaces/{tid}/integrations/meta/start', headers=hdr, json={})
    assert start.status_code == 200, start.text
    state = parse_qs(urlparse(start.json()['authorization_url']).query)['state'][0]
    return client.get(f'/api/integrations/meta/callback?code={code}&state={state}', follow_redirects=False)


def select(client, tid, hdr, **assets):
    return client.post(f'/api/workspaces/{tid}/integrations/meta/assets', headers=hdr, json=assets)


def ready_workspace(client, fake, code='code-A'):
    """Owner workspace A with Meta connected and Spa A's assets selected."""
    tid, hdr = session(client)
    assert 'meta=authorized' in connect_meta(client, tid, hdr, code).headers['location']
    assert select(client, tid, hdr, ad_account_id='act_111', page_id='501', instagram_account_id='601',
                  pixel_id='70100001').status_code == 200
    client.post(f'/api/workspaces/{tid}/settings', headers=hdr,
                json={'mode': 'supervised', 'budget_limit_aed': '500'}).raise_for_status()
    return tid, hdr


def pending_campaign(client, tid, hdr, **overrides):
    cid = client.post(f'/api/workspaces/{tid}/campaigns', headers=hdr, json=meta_draft(**overrides)).json()['id']
    assert client.post(f'/api/workspaces/{tid}/campaigns/{cid}/submit', headers=hdr, json={}).status_code == 200
    return cid


def member_client(tid, email, role):
    with main.connect() as db:
        uid = secrets.token_hex(12)
        db.execute('INSERT INTO users VALUES(?,?,?,?)',
                   (uid, email, main.hash_password('member-password-long-123'), main.utcnow()))
        if role:
            db.execute('INSERT INTO memberships VALUES(?,?,?)', (uid, tid, role))
    other = TestClient(main.app)
    assert other.post('/api/login', json={'email': email, 'password': 'member-password-long-123'}).status_code == 200
    return other, {'X-CSRF-Token': other.get('/api/bootstrap').json()['csrf']}


def request_change(client, tid, hdr, body):
    response = client.post(f'/api/workspaces/{tid}/integrations/meta/change-requests', headers=hdr, json=body)
    assert response.status_code == 200, response.text
    return response.json()


def failed_checks(request):
    return {item['key'] for item in request['seed_report']['checks'] if not item['passed']}


# ---------------------------------------------------------------- OAuth -----------------------------------------

def test_oauth_start_uses_login_configuration_callback_and_throttles_attempts(client, fake):
    tid, hdr = session(client)
    first = client.post(f'/api/workspaces/{tid}/integrations/meta/start', headers=hdr, json={})
    url = urlparse(first.json()['authorization_url'])
    query = parse_qs(url.query)
    assert url.netloc == 'www.facebook.com' and url.path == f'/{main.META_GRAPH_VERSION}/dialog/oauth'
    assert query['redirect_uri'] == ['https://ads-wise.com/api/integrations/meta/callback']
    assert query['config_id'] == ['cfg-123'] and query['client_id'] == ['meta-app'] and 'scope' not in query
    for _ in range(main.META_OAUTH_STARTS_PER_WINDOW - 1):
        assert client.post(f'/api/workspaces/{tid}/integrations/meta/start', headers=hdr, json={}).status_code == 200
    blocked = client.post(f'/api/workspaces/{tid}/integrations/meta/start', headers=hdr, json={})
    assert blocked.status_code == 429 and 'Too many Meta login attempts' in blocked.json()['detail']
    assert fake.calls == []


def test_callback_encrypts_token_records_scopes_and_requires_asset_choice(client, fake):
    tid, hdr = session(client)
    response = connect_meta(client, tid, hdr, 'code-A')
    assert response.status_code == 303
    assert response.headers['location'] == (
        f'https://ads-wise.com/app?view=accounts&tenant={tid}&meta=authorized')
    assert [call[1] for call in fake.calls] == ['oauth/access_token', 'oauth/access_token', 'debug_token']
    with main.connect() as db:
        stored = main.qrow(db, "SELECT * FROM provider_connections WHERE tenant_id=? AND provider='meta'", (tid,))
        state = main.qrow(db, 'SELECT * FROM meta_connection_state WHERE tenant_id=?', (tid,))
    assert 'token-A' not in stored['refresh_token_encrypted']
    assert main.meta_access_token(stored) == 'token-A'
    assert stored['status'] == 'authorized' and stored['customer_id'] == ''
    assert state['meta_user_id'] == 'meta-user-a' and json.loads(state['granted_scopes'])
    workspace = client.get(f'/api/workspaces/{tid}')
    assert 'token-A' not in workspace.text and 'refresh_token' not in workspace.text
    assert workspace.json()['meta']['missing_scopes'] == []
    assert 'token-A' not in client.get(f'/api/workspaces/{tid}/integrations/meta/health').text


def test_super_admin_callback_can_finish_workspace_without_membership(client, fake):
    _, hdr = session(client)
    tid = client.post('/api/workspaces', headers=hdr, json={'name': 'Reviewer Workspace'}).json()['id']
    with main.connect() as db:
        db.execute('DELETE FROM memberships WHERE tenant_id=?', (tid,))
    response = connect_meta(client, tid, hdr, 'code-A')
    assert response.headers['location'] == (
        f'https://ads-wise.com/app?view=accounts&tenant={tid}&meta=authorized')
    with main.connect() as db:
        stored = main.qrow(db, "SELECT status FROM provider_connections WHERE tenant_id=? AND provider='meta'",
                           (tid,))
    assert stored['status'] == 'authorized'


def test_callback_rejects_reused_foreign_denied_and_sessionless_states(client, fake):
    tid, hdr = session(client)
    start = client.post(f'/api/workspaces/{tid}/integrations/meta/start', headers=hdr, json={})
    state = parse_qs(urlparse(start.json()['authorization_url']).query)['state'][0]
    other, _ = member_client(tid, 'manager@example.com', 'manager')
    foreign = other.get(f'/api/integrations/meta/callback?code=code-A&state={state}', follow_redirects=False)
    assert foreign.headers['location'].endswith('meta=error&reason=state')
    # A foreign session cannot invalidate the owner's one-time state.
    denied = client.get(f'/api/integrations/meta/callback?error=access_denied&state={state}', follow_redirects=False)
    assert denied.headers['location'].endswith('meta=error&reason=denied')
    assert f'tenant={tid}' in denied.headers['location']
    replay = client.get(f'/api/integrations/meta/callback?code=code-A&state={state}', follow_redirects=False)
    assert replay.headers['location'].endswith('meta=error&reason=state')
    start = client.post(f'/api/workspaces/{tid}/integrations/meta/start', headers=hdr, json={})
    state = parse_qs(urlparse(start.json()['authorization_url']).query)['state'][0]
    invalid = client.get(f'/api/integrations/meta/callback?state={state}', follow_redirects=False)
    assert invalid.headers['location'].endswith('meta=error&reason=invalid')
    assert f'tenant={tid}' in invalid.headers['location']
    anonymous = TestClient(main.app).get('/api/integrations/meta/callback?code=code-A&state=x', follow_redirects=False)
    assert anonymous.headers['location'].endswith('meta=error&reason=session')
    assert fake.calls == []


def test_callback_flags_missing_permissions_and_rejects_other_apps(client, fake):
    tid, hdr = session(client)
    fake.users['token-A']['scopes'] = ['ads_read', 'pages_show_list']
    response = connect_meta(client, tid, hdr, 'code-A')
    assert response.headers['location'].endswith('meta=authorized&reason=permissions')
    health = client.get(f'/api/workspaces/{tid}/integrations/meta/health').json()
    # Reading ad accounts works, which confirms the ad permissions; the Page permission is still missing.
    assert health['permissions']['missing_required'] == ['pages_read_engagement']
    assert health['overall'] == 'attention'
    other = client.post('/api/workspaces', headers=hdr, json={'name': 'Other Business'}).json()['id']
    fake.users['token-B']['app_id'] = 'someone-elses-app'
    mismatch = connect_meta(client, other, hdr, 'code-B')
    assert mismatch.headers['location'].endswith('meta=error&reason=app_mismatch')
    with main.connect() as db:
        assert main.qrow(db, "SELECT 1 AS x FROM provider_connections WHERE tenant_id=? AND provider='meta'",
                         (other,)) is None


def test_reconnect_with_different_meta_user_drops_unverified_assets(client, fake):
    tid, hdr = ready_workspace(client, fake)
    fake.codes['code-A2'] = 'token-B'  # Owner reconnects workspace A as a different Meta user.
    response = connect_meta(client, tid, hdr, 'code-A2')
    assert response.headers['location'].endswith('meta=connected')  # act_111 is still accessible
    meta = client.get(f'/api/workspaces/{tid}').json()['meta']
    assert meta['assets']['page_id'] == '' and meta['assets']['pixel_id'] == ''
    with main.connect() as db:
        kinds = {row['resource_type'] for row in main.qrows(
            db, "SELECT resource_type FROM provider_resource_bindings WHERE tenant_id=? AND provider='meta'", (tid,))}
    assert kinds == {'ad_account'}


# ---------------------------------------------------------------- Assets / isolation ----------------------------

def test_assets_are_verified_live_and_exclusive_to_one_workspace(client, fake):
    tid, hdr = session(client)
    connect_meta(client, tid, hdr, 'code-A')
    assets = client.get(f'/api/workspaces/{tid}/integrations/meta/assets?ad_account_id=act_111').json()
    assert [item['id'] for item in assets['ad_accounts']] == ['act_111']
    assert {item['id']: item['available'] for item in assets['pages']} == {'501': True, '502': False}
    assert assets['instagram_accounts'][0]['id'] == '601' and assets['pixels'][0]['id'] == '70100001'
    assert select(client, tid, hdr, ad_account_id='act_111', page_id='502').status_code == 403
    assert select(client, tid, hdr, ad_account_id='act_999').status_code == 403
    assert select(client, tid, hdr, ad_account_id='act_111', pixel_id='70200002').status_code == 403
    assert select(client, tid, hdr, ad_account_id='act_111', page_id='501', instagram_account_id='601',
                  pixel_id='70100001').status_code == 200
    workspace = client.get(f'/api/workspaces/{tid}').json()
    assert workspace['integrations']['meta']['status'] == 'connected'
    assert workspace['tracking']['meta_pixel_id'] == '70100001'

    other = client.post('/api/workspaces', headers=hdr, json={'name': 'Other Business'}).json()['id']
    connect_meta(client, other, hdr, 'code-B')
    seen = client.get(f'/api/workspaces/{other}/integrations/meta/assets?ad_account_id=act_111').json()
    assert {item['id']: item['available'] for item in seen['ad_accounts']} == {'act_111': False, 'act_222': True}
    assert {item['id']: item['available'] for item in seen['pages']} == {'501': False, '503': True}
    assert all(not item['available'] for item in seen['instagram_accounts'] + seen['pixels'])
    for attempt in ({'ad_account_id': 'act_111'}, {'ad_account_id': 'act_222', 'page_id': '501'}):
        conflict = select(client, other, hdr, **attempt)
        assert conflict.status_code == 409 and 'another workspace' in conflict.json()['detail']
    assert select(client, other, hdr, ad_account_id='act_222', page_id='503', pixel_id='70200002').status_code == 200
    taken_pixel = client.post(f'/api/workspaces/{other}/tracking', headers=hdr,
                              json={'meta_pixel_id': '70100001', 'tiktok_pixel_id': ''})
    assert taken_pixel.status_code == 409
    unverified = client.post(f'/api/workspaces/{tid}/tracking', headers=hdr,
                             json={'meta_pixel_id': '123456789', 'tiktok_pixel_id': ''})
    assert unverified.status_code == 409


def test_only_owners_can_list_or_select_assets(client, fake):
    tid, hdr = session(client)
    connect_meta(client, tid, hdr, 'code-A')
    manager, manager_hdr = member_client(tid, 'manager@example.com', 'manager')
    assert manager.get(f'/api/workspaces/{tid}/integrations/meta/assets').status_code == 403
    assert manager.post(f'/api/workspaces/{tid}/integrations/meta/assets', headers=manager_hdr,
                        json={'ad_account_id': 'act_111'}).status_code == 403
    stranger, stranger_hdr = member_client(tid, 'stranger@example.com', None)
    assert stranger.get(f'/api/workspaces/{tid}/integrations/meta/health').status_code == 404
    assert stranger.get(f'/api/workspaces/{tid}/integrations/meta/change-requests').status_code == 404


def test_disconnect_removes_token_state_bindings_and_open_requests(client, fake):
    tid, hdr = ready_workspace(client, fake)
    cid = pending_campaign(client, tid, hdr)
    request = request_change(client, tid, hdr, {'action': 'publish', 'campaign_id': cid, 'publish': launch()})
    assert request['status'] == 'awaiting_owner'
    assert client.post(f'/api/workspaces/{tid}/integrations/meta/disconnect', headers=hdr, json={}).status_code == 200
    with main.connect() as db:
        assert main.qrows(db, "SELECT * FROM provider_connections WHERE tenant_id=? AND provider='meta'", (tid,)) == []
        assert main.qrows(db, 'SELECT * FROM meta_connection_state WHERE tenant_id=?', (tid,)) == []
        assert main.qrows(db, "SELECT * FROM provider_resource_bindings WHERE tenant_id=? AND provider='meta'",
                          (tid,)) == []
        status = main.qrow(db, 'SELECT status FROM meta_change_requests WHERE id=?', (request['id'],))['status']
    assert status == 'cancelled'


# ---------------------------------------------------------------- Sync / health / errors ------------------------

def test_sync_counts_conversions_once_caches_per_workspace_and_never_leaks(client, fake):
    tid, hdr = ready_workspace(client, fake)
    synced = client.post(f'/api/workspaces/{tid}/integrations/meta/sync?range=last_30_days', headers=hdr, json={})
    assert synced.status_code == 200, synced.text
    data = synced.json()
    assert data['ad_account_id'] == 'act_111' and data['currency'] == 'AED'
    assert data['totals'] == {'impressions': 10000, 'clicks': 250, 'spend': '120.50', 'conversions': 10.0,
                              'ctr_percent': 2.5}
    assert data['campaigns'][0]['conversions_by_event'] == {'lead': 7.0, 'schedule': 3.0}
    assert data['asset_inventory'] == {'campaigns': 1, 'ad_sets': 1, 'ads': 1}
    assert data['delivery_coverage'] == {'campaigns': 1, 'ad_sets': 1, 'ads': 1}
    sync_calls = [(path, params.get('level')) for method, path, _, params in fake.calls
                  if method == 'GET' and path.startswith('act_111/')]
    assert sync_calls[-7:] == [
        ('act_111/campaigns', None), ('act_111/adsets', None), ('act_111/ads', None),
        ('act_111/insights', 'campaign'), ('act_111/insights', 'adset'),
        ('act_111/insights', 'ad'), ('act_111/insights', 'account')]
    calls = len(fake.calls)
    assert client.post(f'/api/workspaces/{tid}/integrations/meta/sync?range=last_30_days', headers=hdr,
                       json={}).json() == data
    assert len(fake.calls) == calls  # served from this workspace's fresh cache
    other = client.post('/api/workspaces', headers=hdr, json={'name': 'Other Business'}).json()['id']
    connect_meta(client, other, hdr, 'code-B')
    select(client, other, hdr, ad_account_id='act_222', page_id='503')
    assert client.get(f'/api/workspaces/{other}').json()['meta']['metrics'] is None
    other_data = client.post(f'/api/workspaces/{other}/integrations/meta/sync', headers=hdr, json={}).json()
    assert other_data['ad_account_id'] == 'act_222' and other_data['totals']['impressions'] == 0
    with main.connect() as db:  # a snapshot for a different ad account is never shown
        db.execute("UPDATE provider_snapshots SET payload=? WHERE tenant_id=? AND provider='meta'",
                   (json.dumps({**data, 'ad_account_id': 'act_222'}), tid))
    assert client.get(f'/api/workspaces/{tid}').json()['meta']['metrics'] is None


def test_developer_mcp_meta_refresh_is_guarded_read_only_and_tenant_scoped(client, fake, monkeypatch):
    tid, hdr = ready_workspace(client, fake)
    monkeypatch.setattr(main, 'MCP_AGENT_TOKEN', 'test-mcp-token')
    headers = {'Authorization': 'Bearer test-mcp-token'}
    _, connection_ref = main.meta_request_identity(tid)
    main.meta_request_log(tid, connection_ref, 'GET', 'act_111/campaigns', {}, 1, 'success',
                          200, '', 0, 1, {}, '')
    listed = client.post('/mcp/developer', headers=headers, json={
        'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
    assert 'run_safe_meta_refresh' in listed.text
    too_soon = client.post('/mcp/developer', headers=headers, json={
        'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {
            'name': 'run_safe_meta_refresh', 'arguments': {'tenant_id': tid}}})
    assert too_soon.status_code == 429
    with main.connect() as db:
        db.execute("UPDATE meta_api_requests SET created_at='2026-01-01T00:00:00+00:00' WHERE tenant_id=?", (tid,))
    def graph_get(url, *, params, timeout):
        return httpx.Response(200, json=fake('GET', url.split('/', 4)[4], params['access_token'], params))

    monkeypatch.setattr(main, 'meta_graph', REAL_META_GRAPH)
    monkeypatch.setattr(main.httpx, 'get', graph_get)
    before = len(fake.calls)
    refreshed = client.post('/mcp/developer', headers=headers, json={
        'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {
            'name': 'run_safe_meta_refresh', 'arguments': {'tenant_id': tid, 'range': 'last_30_days'}}})
    assert refreshed.status_code == 200, refreshed.text
    payload = json.loads(refreshed.json()['result']['content'][0]['text'])
    assert payload['tenant_id'] == tid and payload['request_count'] == 7
    assert all(item['outcome'] == 'success' and item['status_code'] == 200 for item in payload['requests'])
    assert len(fake.calls) - before == 7
    assert fake.posts() == []


@pytest.mark.parametrize('case,stop_at,status', [
    ('temporary', 1, 503),
    ('expired', 1, 409),
    ('pagination', 1, 409),
    ('throttle', 7, 429),
])
def test_guarded_refresh_stops_and_keeps_existing_snapshot(client, fake, monkeypatch, case, stop_at, status):
    tid, _ = ready_workspace(client, fake)
    monkeypatch.setattr(main, 'MCP_AGENT_TOKEN', 'test-mcp-token')
    monkeypatch.setattr(main, 'META_MAX_READ_RETRIES', 2)
    monkeypatch.setattr(main, 'meta_graph', REAL_META_GRAPH)
    calls = []

    def graph_get(url, *, params, timeout):
        calls.append(url.split('/', 4)[4])
        if len(calls) != stop_at:
            return httpx.Response(200, json={'data': []})
        if case == 'temporary':
            return httpx.Response(503, json={'error': {'code': 2}})
        if case == 'expired':
            return httpx.Response(400, json={'error': {'code': 190, 'error_subcode': 463}})
        if case == 'pagination':
            return httpx.Response(200, json={'data': [], 'paging': {'next': 'next-page'}})
        return httpx.Response(200, json={'data': []},
                              headers={'x-fb-ads-insights-throttle': '{"acc_id_util_pct":90}'})

    monkeypatch.setattr(main.httpx, 'get', graph_get)
    with main.connect() as db:
        db.execute("INSERT INTO provider_snapshots(tenant_id,provider,payload,updated_at) VALUES(?,?,?,?)",
                   (tid, 'meta', '{}', '2026-01-01T00:00:00+00:00'))
    result = client.post('/mcp/developer', headers={'Authorization': 'Bearer test-mcp-token'}, json={
        'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {
            'name': 'run_safe_meta_refresh', 'arguments': {'tenant_id': tid}}})
    assert result.status_code == status, result.text
    assert len(calls) == stop_at and all(path.startswith('act_111/') for path in calls)
    with main.connect() as db:
        snapshot = main.qrow(db, "SELECT payload FROM provider_snapshots WHERE tenant_id=? AND provider='meta'", (tid,))
        connection = main.qrow(db, "SELECT status FROM provider_connections WHERE tenant_id=? AND provider='meta'", (tid,))
        requests = main.qrows(db, 'SELECT attempt,usage,cooling_decision FROM meta_api_requests WHERE tenant_id=?', (tid,))
    assert snapshot['payload'] == '{}' and connection['status'] == 'connected'
    assert len(requests) == stop_at and all(row['attempt'] == 1 for row in requests)
    if case == 'throttle':
        assert any(json.loads(row['usage']).get('insights_account_percent') == 90 and row['cooling_decision']
                   for row in requests)


def test_cloud_meta_schedule_is_authenticated_scoped_and_cools_between_batches(client, fake, monkeypatch):
    tid, _ = ready_workspace(client, fake)
    monkeypatch.setenv('META_REFRESH_SCHEDULE_SECRET', 'test-scheduler-secret')
    monkeypatch.setenv('META_REFRESH_CLOUDFLARE_SECRET', 'test-cloudflare-secret')
    monkeypatch.setenv('META_REFRESH_SCHEDULE_TENANT', tid)
    monkeypatch.setenv('META_REFRESH_SCHEDULE_ACCOUNT', 'act_222')
    endpoint = '/api/internal/meta/scheduled-refresh'
    headers = {'Authorization': 'Bearer test-scheduler-secret'}
    cloudflare_headers = {'Authorization': 'Bearer test-cloudflare-secret'}
    initial = len(fake.calls)
    assert client.post(endpoint).status_code == 401
    assert client.post(endpoint, headers={'Authorization': 'Bearer wrong-secret'}).status_code == 401
    assert client.post(endpoint, headers=headers).status_code == 409
    monkeypatch.setenv('META_REFRESH_SCHEDULE_ACCOUNT', 'act_111')
    assert client.post(endpoint, headers=headers).status_code == 409
    assert len(fake.calls) == initial
    old = (datetime.now(timezone.utc) - timedelta(hours=4)).isoformat(timespec='seconds')
    with main.connect() as db:
        db.execute("INSERT INTO provider_snapshots(tenant_id,provider,payload,updated_at) VALUES(?,?,?,?)",
                   (tid, 'meta', '{"ad_account_id":"act_111","range":"last_30_days"}', old))
    assert client.post(endpoint, headers=headers).status_code == 409
    assert len(fake.calls) == initial
    _, ref = main.meta_request_identity(tid)
    for _ in range(7):
        main.meta_request_log(tid, ref, 'GET', 'act_111/insights', {}, 1, 'success', 200, '', 0, 1, {}, '')
    with main.connect() as db:
        db.execute("UPDATE meta_api_requests SET created_at=? WHERE tenant_id=?", (old, tid))
    monkeypatch.setattr(main, 'meta_graph', REAL_META_GRAPH)
    monkeypatch.setattr(main.httpx, 'get', lambda url, *, params, timeout:
                        httpx.Response(200, json=fake('GET', url.split('/', 4)[4], params['access_token'], params)))
    result = client.post(endpoint, headers=cloudflare_headers)
    assert result.status_code == 200, result.text
    assert result.json()['request_count'] == 7 and len(fake.calls) == initial + 7
    assert client.post(endpoint, headers=headers).status_code == 204
    monkeypatch.delenv('META_REFRESH_CLOUDFLARE_SECRET')
    assert client.post(endpoint, headers=cloudflare_headers).status_code == 401
    assert client.post(endpoint, headers=headers).status_code == 204
    assert len(fake.calls) == initial + 7 and not fake.posts()


def test_meta_errors_are_classified_and_expired_tokens_require_reconnect(client, fake):
    assert main.meta_error_kind(190, 463) == 'token_expired'
    assert main.meta_error_kind(190, 460) == 'token_invalid'
    assert main.meta_error_kind(200, 0) == main.meta_error_kind(10, 0) == 'missing_permission'
    assert main.meta_error_kind(100, 33) == 'asset_unavailable'
    assert {main.meta_error_kind(code, 0) for code in (4, 17, 32, 613, 80004)} == {'rate_limited'}
    tid, hdr = ready_workspace(client, fake)
    fake.errors[('GET', 'act_111/campaigns')] = main.MetaAPIError('missing_permission', '(#200) Requires ads_read', 200)
    missing = client.post(f'/api/workspaces/{tid}/integrations/meta/sync?force=true', headers=hdr, json={})
    assert missing.status_code == 409 and 'permission' in missing.json()['detail']
    fake.errors[('GET', 'act_111/campaigns')] = main.MetaAPIError('token_expired', 'Session has expired', 190, 463)
    expired = client.post(f'/api/workspaces/{tid}/integrations/meta/sync?force=true', headers=hdr, json={})
    assert expired.status_code == 409 and 'Reconnect Meta Ads' in expired.json()['detail']
    workspace = client.get(f'/api/workspaces/{tid}').json()
    assert workspace['integrations']['meta']['status'] == 'reauth_required'
    assert client.get(f'/api/workspaces/{tid}/integrations/meta/health').json()['overall'] == 'reauth_required'


def test_live_health_reports_assets_and_is_throttled(client, fake):
    tid, hdr = ready_workspace(client, fake)
    with main.connect() as db:
        db.execute("UPDATE meta_connection_state SET last_checked_at='' WHERE tenant_id=?", (tid,))
    fake.users['token-A']['pixels']['act_111'] = []
    health = client.get(f'/api/workspaces/{tid}/integrations/meta/health?live=true').json()
    assert health['assets']['page']['available'] is True and health['assets']['pixel']['available'] is False
    assert health['overall'] == 'attention' and health['token']['days_left'] >= 49
    debug_calls = sum(call[1] == 'debug_token' for call in fake.calls)
    client.get(f'/api/workspaces/{tid}/integrations/meta/health?live=true')
    assert sum(call[1] == 'debug_token' for call in fake.calls) == debug_calls


def test_rate_limits_start_shared_cooldown_without_retrying(client, monkeypatch):
    """Uses the real Graph client with a stubbed transport to prove headers and cool-downs are honoured."""
    monkeypatch.setattr(main, 'PUBLIC_ORIGIN', 'https://ads-wise.com')
    monkeypatch.setattr(main, 'GOOGLE_TOKEN_ENCRYPTION_KEY', Fernet.generate_key().decode())
    monkeypatch.setattr(main, 'META_APP_ID', 'meta-app')
    monkeypatch.setattr(main, 'META_APP_SECRET', 'meta-secret')
    monkeypatch.setattr(main, 'META_LOGIN_CONFIG_ID', 'cfg-123')
    tid, hdr = session(client)
    sent = []

    def fake_get(url, params=None, timeout=None):
        sent.append((url, dict(params or {})))
        if len(sent) == 1:
            return httpx.Response(200, json={'data': []}, headers={'x-app-usage': json.dumps({'call_count': 10})})
        return httpx.Response(400, json={'error': {'code': 17, 'message': 'User request limit reached'}}, headers={
            'x-business-use-case-usage': json.dumps({'111': [{'type': 'ads_management', 'call_count': 100,
                                                              'estimated_time_to_regain_access': 12}]})})

    monkeypatch.setattr(main.httpx, 'get', fake_get)
    main.meta_set_scope(tid)
    main.meta_graph('GET', 'me/adaccounts', 'user-token')
    assert sent[0][1]['appsecret_proof'] == main.meta_appsecret_proof('user-token')
    with pytest.raises(main.MetaAPIError) as limited:
        main.meta_graph('GET', 'me/adaccounts', 'user-token')
    assert limited.value.kind == 'rate_limited'
    until = main.meta_cooldown_until(tid)
    assert until and until > main.utcnow()
    with pytest.raises(main.MetaAPIError) as cooling:
        main.meta_graph('GET', 'me/adaccounts', 'user-token')
    assert cooling.value.kind == 'cooling_down' and len(sent) == 2  # refused locally, Meta never called
    blocked = client.post(f'/api/workspaces/{tid}/integrations/meta/start', headers=hdr, json={})
    assert blocked.status_code == 429 and 'Retry after' in blocked.json()['detail']
    other = client.post('/api/workspaces', headers=hdr, json={'name': 'Other Business'}).json()['id']
    assert main.meta_cooldown_until(other) == ''  # another workspace's ad account is not throttled
    main.meta_set_scope('')
    main.meta_track_usage({'x-app-usage': json.dumps({'call_count': 91})}, '')
    assert main.meta_cooldown_until(other)  # app-wide usage ceiling pauses every workspace


def test_meta_controller_retries_reads_redacts_secrets_and_isolates_connections(client, monkeypatch):
    monkeypatch.setattr(main, 'META_APP_SECRET', 'never-log-this-secret')
    monkeypatch.setattr(main, 'META_MAX_READ_RETRIES', 2)
    tid, _ = session(client)
    sleeps, responses = [], [
        httpx.Response(503, json={'error': {'code': 2, 'message': 'Temporary'}}),
        httpx.Response(200, json={'data': []}, headers={'x-app-usage': '{"call_count":12}'})]
    monkeypatch.setattr(main.time, 'sleep', lambda seconds: sleeps.append(seconds))
    monkeypatch.setattr(main.httpx, 'get', lambda *args, **kwargs: responses.pop(0))
    main.meta_set_scope(tid)
    assert main.meta_graph('GET', 'act_123456789/campaigns', 'private-user-token',
                           {'fields': 'id,name', 'after': 'private-cursor'}) == {'data': []}
    assert sleeps and sleeps[0] >= 2
    with main.connect() as db:
        logs = main.qrows(db, 'SELECT * FROM meta_api_requests WHERE tenant_id=? ORDER BY created_at', (tid,))
    serialized = json.dumps(logs)
    assert len(logs) == 2 and {row['outcome'] for row in logs} == {'failure', 'success'}
    assert ':id/campaigns' in serialized
    assert all(secret not in serialized for secret in ('private-user-token', 'private-cursor',
                                                        'never-log-this-secret', '123456789'))
    other = client.post('/api/workspaces', headers=session(client)[1], json={'name': 'Other'}).json()['id']
    main.meta_set_scope(other)
    scope_other, _ = main.meta_rate_acquire(other)
    with main.connect() as db:
        scopes = {row['scope'] for row in main.qrows(db, 'SELECT scope FROM meta_rate_state')}
    assert scope_other in scopes and len(scopes) >= 2


def test_meta_circuit_breaker_opens_after_abnormal_failures(client, monkeypatch):
    monkeypatch.setattr(main, 'META_APP_SECRET', 'meta-secret')
    monkeypatch.setattr(main, 'META_MAX_READ_RETRIES', 0)
    tid, _ = session(client)
    monkeypatch.setattr(main.httpx, 'get', lambda *args, **kwargs:
                        httpx.Response(400, json={'error': {'code': 100, 'message': 'Bad request'}}))
    main.meta_set_scope(tid)
    for _ in range(3):
        with pytest.raises(main.MetaAPIError):
            main.meta_graph('GET', 'act_111/campaigns', 'token')
    assert main.meta_cooldown_until(tid)
    with pytest.raises(main.MetaAPIError) as blocked:
        main.meta_graph('GET', 'act_111/campaigns', 'token')
    assert blocked.value.kind == 'cooling_down'


def test_meta_webhook_signature_deduplication_and_tenant_resolution(client, monkeypatch):
    monkeypatch.setattr(main, 'META_APP_SECRET', 'webhook-secret')
    monkeypatch.setattr(main, 'META_WEBHOOK_VERIFY_TOKEN', 'verify-me')
    tid, _ = session(client)
    with main.connect() as db:
        db.execute('''INSERT INTO meta_connection_state(tenant_id,page_id,updated_at)
                      VALUES(?,?,?) ON CONFLICT(tenant_id) DO UPDATE SET page_id=excluded.page_id''',
                   (tid, '501', main.utcnow()))
    verified = client.get('/api/integrations/meta/webhook', params={
        'hub.mode': 'subscribe', 'hub.verify_token': 'verify-me', 'hub.challenge': 'challenge-123'})
    assert verified.status_code == 200 and verified.text == 'challenge-123'
    payload = {'object': 'page', 'entry': [{'id': '501', 'changes': [{'field': 'feed', 'value': {
        'item': 'comment', 'verb': 'add', 'comment_id': 'comment-1', 'message': 'I need a refund',
        'from': {'id': 'person-1'}}}]}]}
    raw = json.dumps(payload, separators=(',', ':')).encode()
    signature = 'sha256=' + main.hmac.new(b'webhook-secret', raw, main.hashlib.sha256).hexdigest()
    first = client.post('/api/integrations/meta/webhook', content=raw,
                        headers={'X-Hub-Signature-256': signature, 'Content-Type': 'application/json'})
    second = client.post('/api/integrations/meta/webhook', content=raw,
                         headers={'X-Hub-Signature-256': signature, 'Content-Type': 'application/json'})
    assert first.json()['accepted'] == 1 and second.json()['duplicates'] == 1
    with main.connect() as db:
        actions = main.qrows(db, 'SELECT * FROM meta_comment_actions WHERE tenant_id=?', (tid,))
    assert len(actions) == 1 and actions[0]['classification'] == 'sensitive'
    assert actions[0]['status'] == 'awaiting_human' and not actions[0]['remote_reply_id']
    unknown = {**payload, 'entry': [{**payload['entry'][0], 'id': '999'}]}
    unknown_raw = json.dumps(unknown, separators=(',', ':')).encode()
    unknown_sig = 'sha256=' + main.hmac.new(b'webhook-secret', unknown_raw, main.hashlib.sha256).hexdigest()
    ignored = client.post('/api/integrations/meta/webhook', content=unknown_raw,
                          headers={'X-Hub-Signature-256': unknown_sig, 'Content-Type': 'application/json'})
    assert ignored.json()['ignored'] == 1


# ---------------------------------------------------------------- Seed + owner approval -------------------------

def test_launch_needs_seed_pass_then_owner_approval_and_goes_live_active(client, fake):
    tid, hdr = ready_workspace(client, fake)
    cid = pending_campaign(client, tid, hdr)
    manager, manager_hdr = member_client(tid, 'manager@example.com', 'manager')
    request = request_change(manager, tid, manager_hdr,
                             {'action': 'publish', 'campaign_id': cid, 'publish': {**launch(), 'page_id': '999'}})
    assert request['status'] == 'awaiting_owner' and request['seed_report']['passed'] is True
    assert request['seed_report']['engine'] == main.META_SEED_ENGINE and failed_checks(request) == set()
    assert fake.posts() == []  # nothing is sent to Meta before the owner approves
    approve = f'/api/workspaces/{tid}/integrations/meta/change-requests/{request["id"]}/approve'
    assert manager.post(approve, headers=manager_hdr, json={}).status_code == 403
    approved = client.post(approve, headers=hdr, json={})
    assert approved.status_code == 200, approved.text
    assert approved.json()['status'] == 'executed' and approved.json()['result']['status'] == 'ACTIVE'
    created = {item['edge']: item['params'] for item in fake.objects.values()}
    assert created['campaigns']['status'] == created['adsets']['status'] == created['ads']['status'] == 'ACTIVE'
    story = json.loads(created['adcreatives']['object_story_spec'])
    assert story['page_id'] == '501' and story['instagram_user_id'] == '601'  # never the request's page_id
    assert json.loads(created['adsets']['promoted_object'])['pixel_id'] == '70100001'
    assert created['adsets']['daily_budget'] == '2500'
    assert all(call[1].startswith('act_111/') for call in fake.posts())
    workspace = client.get(f'/api/workspaces/{tid}').json()
    campaign = next(item for item in workspace['campaigns'] if item['id'] == cid)
    assert campaign['status'] == 'approved' and campaign['publication']['status'] == 'active'
    actions = {item['action'] for item in workspace['audit']}
    assert {'meta.change_requested', 'meta.change_executed_live', 'campaign.published_meta_active'} <= actions
    assert client.post(approve, headers=hdr, json={}).status_code == 409


def test_seed_blocks_unsafe_requests_before_the_owner_is_asked(client, fake):
    tid, hdr = ready_workspace(client, fake)
    cid = pending_campaign(client, tid, hdr)
    over = request_change(client, tid, hdr, {'action': 'publish', 'campaign_id': cid, 'publish': launch('40', 7)})
    assert over['status'] == 'seed_failed' and 'budget_upper_bounds' in failed_checks(over)
    blocked = client.post(f'/api/workspaces/{tid}/integrations/meta/change-requests/{over["id"]}/approve',
                          headers=hdr, json={})
    assert blocked.status_code == 409
    select(client, tid, hdr, ad_account_id='act_111')  # Page and Pixel removed
    incomplete = request_change(client, tid, hdr, {'action': 'publish', 'campaign_id': cid, 'publish': launch()})
    assert 'payload_complete' in failed_checks(incomplete)
    select(client, tid, hdr, ad_account_id='act_111', page_id='501', pixel_id='70100001')
    fake.users['token-A']['scopes'] = ['ads_read']
    unscoped = request_change(client, tid, hdr, {'action': 'publish', 'campaign_id': cid, 'publish': launch()})
    assert 'permissions' in failed_checks(unscoped)
    fake.users['token-A'].update({'scopes': list(main.META_REQUIRED_SCOPES), 'valid': False, 'expires_in': -60})
    expired = request_change(client, tid, hdr, {'action': 'publish', 'campaign_id': cid, 'publish': launch()})
    assert 'token_valid' in failed_checks(expired)
    fake.users['token-A'].update({'valid': True, 'expires_in': 50 * 86400})
    client.post(f'/api/workspaces/{tid}/emergency-stop', headers=hdr, json={}).raise_for_status()
    stopped = request_change(client, tid, hdr, {'action': 'publish', 'campaign_id': cid, 'publish': launch()})
    assert 'workspace_controls' in failed_checks(stopped)
    assert fake.posts() == []


def test_seed_rechecks_at_approval_and_emergency_stop_pauses_live_campaigns(client, fake):
    tid, hdr = ready_workspace(client, fake)
    cid = pending_campaign(client, tid, hdr)
    request = request_change(client, tid, hdr, {'action': 'publish', 'campaign_id': cid, 'publish': launch()})
    client.post(f'/api/workspaces/{tid}/emergency-stop', headers=hdr, json={}).raise_for_status()
    approve = f'/api/workspaces/{tid}/integrations/meta/change-requests/{request["id"]}/approve'
    late = client.post(approve, headers=hdr, json={})
    assert late.status_code == 409 and 'Seed validation failed at approval' in late.json()['detail']
    assert fake.posts() == []
    client.post(f'/api/workspaces/{tid}/resume-automation', headers=hdr, json={}).raise_for_status()
    request = request_change(client, tid, hdr, {'action': 'publish', 'campaign_id': cid, 'publish': launch()})
    live = client.post(f'/api/workspaces/{tid}/integrations/meta/change-requests/{request["id"]}/approve',
                       headers=hdr, json={}).json()
    meta_campaign = live['result']['campaign_id']
    stop = client.post(f'/api/workspaces/{tid}/emergency-stop', headers=hdr, json={}).json()
    assert stop['external_accounts_paused'] is True and stop['meta'] == {'paused': 1, 'failed': 0}
    assert fake.remote[meta_campaign]['status'] == 'PAUSED'
    assert fake.remote['8001']['status'] == 'ACTIVE'  # campaigns not launched by Adswise are left alone


def test_status_and_budget_changes_are_owner_approved_and_scoped_to_own_campaigns(client, fake):
    tid, hdr = ready_workspace(client, fake)
    cid = pending_campaign(client, tid, hdr)
    request = request_change(client, tid, hdr, {'action': 'publish', 'campaign_id': cid, 'publish': launch()})
    meta_campaign = client.post(f'/api/workspaces/{tid}/integrations/meta/change-requests/{request["id"]}/approve',
                                headers=hdr, json={}).json()['result']['campaign_id']
    enable_external = request_change(client, tid, hdr, {'action': 'set_status', 'target_id': '8001', 'status': 'ACTIVE'})
    assert 'managed_campaign' in failed_checks(enable_external)
    pause_external = request_change(client, tid, hdr, {'action': 'set_status', 'target_id': '8001', 'status': 'PAUSED'})
    assert pause_external['status'] == 'awaiting_owner'
    foreign = request_change(client, tid, hdr, {'action': 'set_status', 'target_id': '8002', 'status': 'PAUSED'})
    assert foreign['status'] == 'seed_failed'
    too_high = request_change(client, tid, hdr, {'action': 'set_budget', 'target_id': meta_campaign,
                                                 'daily_budget_aed': '30'})
    assert 'budget_upper_bounds' in failed_checks(too_high)
    budget = request_change(client, tid, hdr, {'action': 'set_budget', 'target_id': meta_campaign,
                                               'daily_budget_aed': '20'})
    assert budget['status'] == 'awaiting_owner'
    done = client.post(f'/api/workspaces/{tid}/integrations/meta/change-requests/{budget["id"]}/approve',
                       headers=hdr, json={})
    assert done.status_code == 200 and done.json()['result']['daily_budget_aed'] == '20.00'
    adset = next(item for item in fake.objects.values() if item['edge'] == 'adsets')
    assert adset['daily_budget'] == '2000'
    rejected = client.post(f'/api/workspaces/{tid}/integrations/meta/change-requests/{pause_external["id"]}/reject',
                           headers=hdr, json={})
    assert rejected.status_code == 200 and fake.remote['8001']['status'] == 'ACTIVE'


def test_change_requests_cannot_cross_workspaces(client, fake):
    tid, hdr = ready_workspace(client, fake)
    cid = pending_campaign(client, tid, hdr)
    request = request_change(client, tid, hdr, {'action': 'publish', 'campaign_id': cid, 'publish': launch()})
    other = client.post('/api/workspaces', headers=hdr, json={'name': 'Other Business'}).json()['id']
    connect_meta(client, other, hdr, 'code-B')
    select(client, other, hdr, ad_account_id='act_222', page_id='503', pixel_id='70200002')
    client.post(f'/api/workspaces/{other}/settings', headers=hdr,
                json={'mode': 'supervised', 'budget_limit_aed': '500'}).raise_for_status()
    cross = client.post(f'/api/workspaces/{other}/integrations/meta/change-requests/{request["id"]}/approve',
                        headers=hdr, json={})
    assert cross.status_code == 404
    assert client.get(f'/api/workspaces/{other}/integrations/meta/change-requests').json()['requests'] == []
    stolen = request_change(client, other, hdr, {'action': 'publish', 'campaign_id': cid, 'publish': launch()})
    assert 'campaign' in failed_checks(stolen)
    assert fake.posts() == []


def test_legacy_publish_route_only_creates_a_seed_validated_request(client, fake):
    tid, hdr = ready_workspace(client, fake)
    cid = pending_campaign(client, tid, hdr)
    response = client.post(f'/api/workspaces/{tid}/campaigns/{cid}/publish/meta', headers=hdr, json=launch())
    assert response.status_code == 200 and response.json()['status'] == 'awaiting_owner'
    assert fake.posts() == []


# ---------------------------------------------------------------- Seed AI review ------------------------------

def test_seed_ai_review_is_obligatory_fail_closed_and_reused_at_approval(client, fake, monkeypatch):
    tid, hdr = ready_workspace(client, fake)
    cid = pending_campaign(client, tid, hdr)
    fake.seed_verdict = {'decision': 'fail', 'summary': 'Health claim.', 'issues': ['"Cures back pain" is a medical claim']}
    rejected = request_change(client, tid, hdr, {'action': 'publish', 'campaign_id': cid, 'publish': launch()})
    assert rejected['status'] == 'seed_failed' and failed_checks(rejected) == {'seed_ai_review'}
    assert 'medical claim' in next(item['detail'] for item in rejected['seed_report']['checks']
                                   if item['key'] == 'seed_ai_review')
    review = fake.seed_reviews[-1]
    assert review['creative']['headline'] == 'Relax at Be Relax' and 'token' not in json.dumps(review).lower()
    fake.seed_verdict = {'decision': 'pass', 'summary': 'ok', 'issues': []}
    request = request_change(client, tid, hdr, {'action': 'publish', 'campaign_id': cid,
                                                'publish': {**launch(), 'headline': 'Unwind at Be Relax'}})
    assert request['status'] == 'awaiting_owner'
    reviews = len(fake.seed_reviews)
    approved = client.post(f'/api/workspaces/{tid}/integrations/meta/change-requests/{request["id"]}/approve',
                           headers=hdr, json={})
    assert approved.status_code == 200 and len(fake.seed_reviews) == reviews  # verdict reused, rules re-run
    monkeypatch.setattr(main, 'ARK_API_KEY', '')
    unconfigured = request_change(client, tid, hdr, {'action': 'set_budget', 'target_id': approved.json()['result']['campaign_id'],
                                                     'daily_budget_aed': '20'})
    assert unconfigured['status'] == 'seed_failed' and failed_checks(unconfigured) == {'seed_ai_review'}
    pause = request_change(client, tid, hdr, {'action': 'set_status', 'target_id': '8001', 'status': 'PAUSED'})
    assert pause['status'] == 'awaiting_owner'  # pausing reduces risk and never depends on the AI
    assert all(item['key'] != 'seed_ai_review' for item in pause['seed_report']['checks'])


def test_seed_review_client_sends_server_side_key_and_validates_answer(monkeypatch):
    monkeypatch.setattr(main, 'ARK_API_KEY', 'ark-test-key')
    monkeypatch.setattr(main, 'ARK_BASE_URL', 'https://ark.ap-southeast.bytepluses.com/api/v3')
    monkeypatch.setattr(main, 'ARK_MODEL', 'seed-2-0-pro-260328')
    sent = {}

    def fake_post(url, **kwargs):
        sent.update(url=url, **kwargs)
        return httpx.Response(200, request=httpx.Request('POST', url), json={'choices': [{'message': {
            'content': '```json\n{"decision":"pass","summary":"fine","issues":[]}\n```'}}]})

    monkeypatch.setattr(main.httpx, 'post', fake_post)
    assert main.seed_review_meta_change({'action': 'publish'})['decision'] == 'pass'
    assert sent['url'] == 'https://ark.ap-southeast.bytepluses.com/api/v3/chat/completions'
    assert sent['headers']['Authorization'] == 'Bearer ark-test-key' and sent['json']['model'] == 'seed-2-0-pro-260328'
    monkeypatch.setattr(main.httpx, 'post', lambda url, **kwargs: httpx.Response(
        200, request=httpx.Request('POST', url), json={'choices': [{'message': {'content': '{"decision":"maybe"}'}}]}))
    with pytest.raises(ValueError):
        main.seed_review_meta_change({'action': 'publish'})


def test_business_management_is_not_required_or_requested(client, fake):
    assert 'business_management' not in main.META_REQUIRED_SCOPES
    assert fake.users['token-A']['scopes'] == list(main.META_REQUIRED_SCOPES)  # granted without it
    tid, hdr = ready_workspace(client, fake)
    adaccount_fields = [call[3]['fields'] for call in fake.calls if call[1] == 'me/adaccounts']
    assert adaccount_fields and all('business' not in fields for fields in adaccount_fields)
    cid = pending_campaign(client, tid, hdr)
    request = request_change(client, tid, hdr, {'action': 'publish', 'campaign_id': cid, 'publish': launch()})
    assert request['status'] == 'awaiting_owner' and failed_checks(request) == set()
    health = client.get(f'/api/workspaces/{tid}/integrations/meta/health').json()
    assert health['permissions']['missing_required'] == []


# ---------------------------------------------------------------- Permission detection (debug_token) ----------

ARKS_ACCOUNT = 'act_2005981653917424'


def arks_system_user(fake, granular=True, ads_access=None):
    """Login for Business system-user token: business permissions only in granular_scopes, Pages without tasks."""
    user = {'user_id': 'system-user-arks', 'valid': True, 'expires_at': 0, 'type': 'SYSTEM_USER',  # 0 = never expires
            'scopes': ['pages_read_engagement', 'pages_show_list', 'public_profile'],
            'granular': ([{'scope': 'ads_read', 'target_ids': [ARKS_ACCOUNT[4:]]},
                          {'scope': 'ads_management', 'target_ids': [ARKS_ACCOUNT[4:]]},
                          {'scope': 'pages_show_list', 'target_ids': ['9001', '9002']}] if granular else []),
            'ad_accounts': {ARKS_ACCOUNT: {'name': 'ARKS investment Holding LTD', 'currency': 'AED',
                                           'timezone_name': 'Asia/Dubai', 'account_status': 1}},
            'pages': [{'id': '9001', 'name': 'ARKS Investment Holding Ltd'}, {'id': '9002', 'name': 'Trainsyou.com'}],
            'instagram': {ARKS_ACCOUNT: []}, 'pixels': {ARKS_ACCOUNT: []}}
    if ads_access is not None:
        user['ads_access'] = ads_access
    fake.users['token-ARKS'] = user
    fake.codes['code-ARKS'] = 'token-ARKS'


def live_health(client, tid):
    with main.connect() as db:
        db.execute("UPDATE meta_connection_state SET last_checked_at='' WHERE tenant_id=?", (tid,))
    return client.get(f'/api/workspaces/{tid}/integrations/meta/health?live=true').json()


def test_full_debug_token_scopes_report_nothing_missing(client, fake):
    tid, hdr = session(client)
    assert fake.users['token-A']['scopes'] == ['ads_read', 'ads_management', 'pages_show_list', 'pages_read_engagement']
    assert connect_meta(client, tid, hdr, 'code-A').headers['location'].endswith('meta=authorized')
    assert not any(call[1] == 'me/adaccounts' for call in fake.calls)  # no extra Meta call needed
    health = live_health(client, tid)
    assert health['permissions']['missing_required'] == []
    assert set(health['permissions']) == {'required', 'optional', 'granted', 'missing_required'}  # shape unchanged
    assert health['permissions']['required'] == ['ads_read', 'ads_management', 'pages_show_list', 'pages_read_engagement']
    assert health['permissions']['optional'] == ['pages_manage_ads']


def test_system_user_token_ad_permissions_come_from_granular_scopes(client, fake):
    """Regression: ads_read/ads_management were reported missing for Login for Business system-user tokens."""
    tid, hdr = session(client)
    arks_system_user(fake)
    response = connect_meta(client, tid, hdr, 'code-ARKS')
    assert response.headers['location'].endswith('meta=authorized')  # no reason=permissions
    health = live_health(client, tid)
    assert health['permissions']['missing_required'] == []
    assert {'ads_read', 'ads_management', 'pages_show_list', 'pages_read_engagement'} <= set(health['permissions']['granted'])
    assert 'business_management' not in health['permissions']['required']
    assert health['token']['never_expires'] is True
    assert client.get(f'/api/workspaces/{tid}').json()['meta']['missing_scopes'] == []


def test_ad_access_check_confirms_permissions_debug_token_does_not_list(client, fake):
    tid, hdr = session(client)
    arks_system_user(fake, granular=False, ads_access=True)
    response = connect_meta(client, tid, hdr, 'code-ARKS')
    assert response.headers['location'].endswith('meta=authorized')
    check = next(call for call in fake.calls if call[1] == 'me/adaccounts')
    assert check[3]['fields'] == 'id,name,account_status'
    assert len([call for call in fake.calls if call[0] == 'GET']) <= 4  # callback stays within four Meta calls
    assert live_health(client, tid)['permissions']['missing_required'] == []


def test_token_missing_ads_read_is_reported_missing(client, fake):
    tid, hdr = session(client)
    arks_system_user(fake, granular=False)  # Page permissions only and no working ad account access
    response = connect_meta(client, tid, hdr, 'code-ARKS')
    assert response.headers['location'].endswith('meta=authorized&reason=permissions')
    health = live_health(client, tid)
    assert health['permissions']['missing_required'] == ['ads_read', 'ads_management']
    assert health['overall'] == 'attention'


def test_choose_assets_lists_arks_ad_account_and_both_pages(client, fake):
    tid, hdr = session(client)
    arks_system_user(fake)
    connect_meta(client, tid, hdr, 'code-ARKS')
    assets = client.get(f'/api/workspaces/{tid}/integrations/meta/assets').json()
    assert [(item['id'], item['name'], item['available']) for item in assets['ad_accounts']] == [
        (ARKS_ACCOUNT, 'ARKS investment Holding LTD', True)]
    assert {(item['name'], item['available']) for item in assets['pages']} == {
        ('ARKS Investment Holding Ltd', True), ('Trainsyou.com', True)}
    saved = select(client, tid, hdr, ad_account_id=ARKS_ACCOUNT, page_id='9002')
    assert saved.status_code == 200 and saved.json()['page']['name'] == 'Trainsyou.com'
    serialized = json.dumps(assets) + client.get(f'/api/workspaces/{tid}').text
    assert 'token-ARKS' not in serialized and main.META_APP_SECRET not in serialized


def test_pages_with_tasks_but_no_advertise_role_stay_blocked(client, fake):
    tid, hdr = session(client)
    connect_meta(client, tid, hdr, 'code-A')
    pages = client.get(f'/api/workspaces/{tid}/integrations/meta/assets?ad_account_id=act_111').json()['pages']
    assert {item['id']: item['available'] for item in pages} == {'501': True, '502': False}


# ---------------------------------------------------------------- Deploy indicator and permission diagnostics ----

def permission_logs(capsys, stage):
    lines = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith('{')]
    return [line for line in lines if line.get('event') == 'meta.permission_check' and line.get('stage') == stage]


def test_health_reports_deployed_commit(client, monkeypatch):
    for name in ('VERCEL_GIT_COMMIT_SHA', 'SOURCE_VERSION', 'GITHUB_SHA', 'VERCEL_GIT_COMMIT_REF', 'VERCEL_ENV'):
        monkeypatch.delenv(name, raising=False)
    assert client.get('/api/health').json() == {'status': 'ok', 'service': 'spa-ads-agent', 'commit': 'unknown',
                                                 'branch': '', 'environment': ''}
    monkeypatch.setenv('VERCEL_GIT_COMMIT_SHA', '731b84d5e92b4981c5dee8b114bf877a2d97e6ff')
    monkeypatch.setenv('VERCEL_GIT_COMMIT_REF', 'main')
    monkeypatch.setenv('VERCEL_ENV', 'production')
    assert client.get('/api/health').json() == {'status': 'ok', 'service': 'spa-ads-agent', 'commit': '731b84d',
                                                 'branch': 'main', 'environment': 'production'}


def test_reconnect_logs_permission_source_scopes_and_ad_check_without_secrets(client, fake, capsys):
    tid, hdr = session(client)
    arks_system_user(fake, granular=False, ads_access=False)
    capsys.readouterr()
    connect_meta(client, tid, hdr, 'code-ARKS')
    output = capsys.readouterr().err
    [log] = [json.loads(line) for line in output.splitlines() if '"stage":"oauth_callback"' in line]
    assert log['permission_source'] == 'debug_token'
    assert log['debug_scopes'] == ['pages_read_engagement', 'pages_show_list', 'public_profile']
    assert log['debug_granular_scopes'] == []
    assert log['ad_access_check'] == 'me_adaccounts_failed:missing_permission:200:0'
    assert log['missing_required'] == ['ads_read', 'ads_management'] and log['redirect_reason'] == 'permissions'
    for secret in ('token-ARKS', 'short-token-ARKS', main.META_APP_SECRET, 'code-ARKS'):
        assert secret not in output
    audit = next(item for item in client.get(f'/api/workspaces/{tid}').json()['audit']
                 if item['action'] == 'integration.meta_authorized')
    assert audit['detail']['permission_diagnostics']['ad_access_check'] == log['ad_access_check']
    health = client.get(f'/api/workspaces/{tid}/integrations/meta/health').json()
    assert health['last_error']['kind'] == 'missing_permission' and 'Requires ads_read' in health['last_error']['message']


def test_reconnect_logs_which_source_granted_the_ad_permissions(client, fake, capsys):
    tid, hdr = session(client)
    arks_system_user(fake)  # ad permissions listed in granular_scopes
    capsys.readouterr()
    connect_meta(client, tid, hdr, 'code-ARKS')
    [log] = permission_logs(capsys, 'oauth_callback')
    assert log['debug_granular_scopes'] == ['ads_management', 'ads_read', 'pages_show_list']
    assert (log['permission_source'], log['ad_access_check'], log['missing_required']) == ('debug_token', 'not_needed', [])
    other = client.post('/api/workspaces', headers=hdr, json={'name': 'Other Business'}).json()['id']
    arks_system_user(fake, granular=False, ads_access=True)
    fake.codes['code-ARKS-2'] = 'token-ARKS'
    connect_meta(client, other, hdr, 'code-ARKS-2')
    [log] = permission_logs(capsys, 'oauth_callback')
    assert (log['permission_source'], log['ad_access_check'], log['missing_required']) == (
        'debug_token+me_adaccounts', 'me_adaccounts_ok', [])


def test_unfinished_permission_check_is_rechecked_not_served_from_cache(client, fake, capsys):
    tid, hdr = session(client)
    arks_system_user(fake, granular=False, ads_access=True)
    fake.errors[('GET', 'me/adaccounts')] = main.MetaAPIError('rate_limited', 'User request limit reached', 17)
    response = connect_meta(client, tid, hdr, 'code-ARKS')
    assert response.headers['location'].endswith('meta=authorized&reason=rate_limited')
    assert main.meta_state(tid)['last_checked_at'] == ''
    del fake.errors[('GET', 'me/adaccounts')]
    debug_calls = sum(call[1] == 'debug_token' for call in fake.calls)
    capsys.readouterr()
    health = client.get(f'/api/workspaces/{tid}/integrations/meta/health?live=true').json()
    assert sum(call[1] == 'debug_token' for call in fake.calls) == debug_calls + 1  # asked Meta again immediately
    assert health['permissions']['missing_required'] == []
    [log] = permission_logs(capsys, 'health_live')
    assert log['ad_access_check'] == 'me_adaccounts_ok'
    client.get(f'/api/workspaces/{tid}/integrations/meta/health?live=true')
    [skipped] = permission_logs(capsys, 'health_live_skipped')
    assert skipped['reason'] == 'checked_under_60s_ago' and 'ads_read' in skipped['stored_granted']


# ---------------------------------------------------------------- Owner diagnostics ---------------------------

def diagnostics(client, tid, ad_account=ARKS_ACCOUNT):
    return client.get(f'/api/workspaces/{tid}/integrations/meta/diagnostics?ad_account_id={ad_account}')


def test_diagnostics_show_what_meta_returns_when_it_omits_ad_permissions(client, fake, capsys):
    tid, hdr = session(client)
    arks_system_user(fake, granular=False)  # Meta withholds ad permissions entirely
    connect_meta(client, tid, hdr, 'code-ARKS')
    response = diagnostics(client, tid)
    assert response.status_code == 200, response.text
    report = response.json()
    assert report['debug_token'] == {'is_valid': True, 'app_id': 'meta-app', 'app_id_matches': True,
                                     'type': 'SYSTEM_USER', 'expires_at': 'never',
                                     'scopes': ['pages_read_engagement', 'pages_show_list', 'public_profile'],
                                     'granular_scopes': []}
    assert report['me_adaccounts'] == {'ok': False, 'error': {
        'kind': 'missing_permission', 'code': 200, 'subcode': 0, 'message': '(#200) Requires ads_read or ads_management'}}
    assert report['ad_accounts'][ARKS_ACCOUNT]['ok'] is False
    assert report['ad_accounts'][ARKS_ACCOUNT]['error']['code'] == 200
    assert report['stored']['granted'] == ['pages_read_engagement', 'pages_show_list', 'public_profile']
    assert report['stored']['missing_required'] == ['ads_read', 'ads_management']
    assert report['conclusion'].startswith('Meta omits ads_read/ads_management')
    output = response.text + capsys.readouterr().err
    for secret in ('token-ARKS', main.META_APP_SECRET, 'meta-app|'):
        assert secret not in output
    again = diagnostics(client, tid)
    assert again.status_code == 429 and 'once a minute' in again.json()['detail']


def test_diagnostics_report_granular_targets_and_working_ad_reads(client, fake):
    tid, hdr = session(client)
    arks_system_user(fake)
    connect_meta(client, tid, hdr, 'code-ARKS')
    report = diagnostics(client, tid).json()
    assert {'scope': 'ads_management', 'target_ids': [ARKS_ACCOUNT[4:]]} in report['debug_token']['granular_scopes']
    assert report['me_adaccounts']['accounts'] == [{'id': ARKS_ACCOUNT, 'name': 'ARKS investment Holding LTD'}]
    assert report['ad_accounts'] == {ARKS_ACCOUNT: {'ok': True, 'id': ARKS_ACCOUNT, 'name': 'ARKS investment Holding LTD'}}
    assert report['conclusion'] == 'debug_token lists the ad permissions'
    other = client.post('/api/workspaces', headers=hdr, json={'name': 'Other Business'}).json()['id']
    arks_system_user(fake, granular=False, ads_access=True)
    fake.codes['code-ARKS-2'] = 'token-ARKS'
    connect_meta(client, other, hdr, 'code-ARKS-2')
    assert diagnostics(client, other).json()['conclusion'] == \
        'debug_token omits the ad permissions, but reading ad accounts works'


def test_diagnostics_are_owner_only_and_workspace_scoped(client, fake):
    tid, hdr = session(client)
    connect_meta(client, tid, hdr, 'code-A')
    manager, _ = member_client(tid, 'manager@example.com', 'manager')
    assert diagnostics(manager, tid).status_code == 403
    stranger, _ = member_client(tid, 'stranger@example.com', None)
    assert diagnostics(stranger, tid).status_code == 404
    assert client.get(f'/api/workspaces/{tid}/integrations/meta/diagnostics?ad_account_id=../me').status_code == 422
    other = client.post('/api/workspaces', headers=hdr, json={'name': 'Other Business'}).json()['id']
    assert diagnostics(client, other).status_code == 409  # never falls back to another workspace's token


# ---------------------------------------------------------------- USER access token configuration -------------

USER_CONFIG_ID = '1671511114491688'


def user_token_config(fake, monkeypatch):
    """Facebook Login for Business with a USER access token, no Meta-side asset selection."""
    monkeypatch.setattr(main, 'META_LOGIN_CONFIG_ID', USER_CONFIG_ID)
    base = {'user_id': 'meta-user-owner', 'valid': True, 'type': 'USER',
            'scopes': ['ads_management', 'ads_read', 'pages_read_engagement', 'pages_show_list', 'public_profile'],
            'ad_accounts': {ARKS_ACCOUNT: {'name': 'ARKS investment Holding LTD', 'currency': 'AED',
                                           'timezone_name': 'Asia/Dubai', 'account_status': 1}},
            'pages': [{'id': '9001', 'name': 'ARKS Investment Holding Ltd',
                       'tasks': ['ADVERTISE', 'ANALYZE', 'CREATE_CONTENT', 'MESSAGING', 'MODERATE', 'MANAGE']},
                      {'id': '9002', 'name': 'Trainsyou.com', 'tasks': ['ADVERTISE', 'ANALYZE']}],
            'instagram': {ARKS_ACCOUNT: []}, 'pixels': {ARKS_ACCOUNT: []}}
    fake.users['token-USER'] = {**base, 'expires_in': 60 * 86400}      # long-lived after the exchange
    fake.users['short-token-USER'] = {**base, 'expires_in': 3600}     # what the login itself returns
    fake.codes['code-USER'] = 'token-USER'


def test_user_token_is_exchanged_long_lived_with_60_day_expiry_and_lists_assets(client, fake, monkeypatch, capsys):
    tid, hdr = session(client)
    user_token_config(fake, monkeypatch)
    start = client.post(f'/api/workspaces/{tid}/integrations/meta/start', headers=hdr, json={}).json()
    assert parse_qs(urlparse(start['authorization_url']).query)['config_id'] == [USER_CONFIG_ID]
    capsys.readouterr()
    response = connect_meta(client, tid, hdr, 'code-USER')
    assert response.headers['location'].endswith('meta=authorized')  # no permission or token warnings
    exchange = next(call for call in fake.calls if call[3].get('grant_type') == 'fb_exchange_token')
    assert exchange[3]['fb_exchange_token'] == 'short-token-USER'
    debug = next(call for call in fake.calls if call[1] == 'debug_token')
    assert debug[3]['input_token'] == 'token-USER'  # the long-lived token is what gets verified and stored
    assert not any(call[1] == 'me/adaccounts' for call in fake.calls)  # permissions listed; no extra call
    with main.connect() as db:
        stored = main.qrow(db, "SELECT * FROM provider_connections WHERE tenant_id=? AND provider='meta'", (tid,))
    assert main.meta_access_token(stored) == 'token-USER'
    [log] = permission_logs(capsys, 'oauth_callback')
    assert (log['token_type'], log['long_lived_exchange'], log['missing_required']) == ('USER', 'ok', [])
    assert 'token-USER' not in json.dumps(log)
    health = client.get(f'/api/workspaces/{tid}/integrations/meta/health').json()
    assert health['token']['expires_at'] != 'never' and health['token']['never_expires'] is False
    assert 58 <= health['token']['days_left'] <= 60
    assert health['permissions']['missing_required'] == []
    assets = client.get(f'/api/workspaces/{tid}/integrations/meta/assets').json()
    assert [(item['id'], item['available']) for item in assets['ad_accounts']] == [(ARKS_ACCOUNT, True)]
    assert {(item['name'], item['available']) for item in assets['pages']} == {
        ('ARKS Investment Holding Ltd', True), ('Trainsyou.com', True)}
    assert select(client, tid, hdr, ad_account_id=ARKS_ACCOUNT, page_id='9001').status_code == 200
    health = client.get(f'/api/workspaces/{tid}/integrations/meta/health').json()
    assert health['overall'] == 'healthy' and health['assets']['ad_account']['id'] == ARKS_ACCOUNT
    report = diagnostics(client, tid).json()
    assert report['debug_token']['type'] == 'USER' and report['debug_token']['expires_at'] != 'never'
    assert report['me_adaccounts']['ok'] is True and report['ad_accounts'][ARKS_ACCOUNT]['ok'] is True


def test_user_token_that_stays_short_lived_is_flagged_not_hidden(client, fake, monkeypatch):
    tid, hdr = session(client)
    user_token_config(fake, monkeypatch)
    fake.fail_exchange = True
    response = connect_meta(client, tid, hdr, 'code-USER')
    assert response.headers['location'].endswith('meta=authorized&reason=short_lived_token')
    health = client.get(f'/api/workspaces/{tid}/integrations/meta/health').json()
    assert health['last_error']['kind'] == 'short_lived_token'
    assert 'META_APP_SECRET' in health['last_error']['message'] and 'token-USER' not in json.dumps(health)
    assert health['token']['days_left'] == 0 and health['overall'] == 'attention'


def test_system_user_token_is_not_treated_as_short_lived(client, fake):
    tid, hdr = session(client)
    arks_system_user(fake)
    fake.users['short-token-ARKS'] = fake.users['token-ARKS']  # the login's token is the final token
    fake.fail_exchange = True  # Meta does not exchange business integration tokens
    response = connect_meta(client, tid, hdr, 'code-ARKS')
    assert response.headers['location'].endswith('meta=authorized')  # connected, no short-lived warning
    assert client.get(f'/api/workspaces/{tid}/integrations/meta/health').json()['token']['never_expires'] is True


def test_health_days_left_warns_then_requires_reconnect(client, fake, monkeypatch):
    tid, hdr = session(client)
    user_token_config(fake, monkeypatch)
    connect_meta(client, tid, hdr, 'code-USER')
    select(client, tid, hdr, ad_account_id=ARKS_ACCOUNT, page_id='9001')
    soon = (main.datetime.now(main.timezone.utc) + main.timedelta(days=3, hours=1)).isoformat(timespec='seconds')
    with main.connect() as db:
        db.execute('UPDATE meta_connection_state SET token_expires_at=? WHERE tenant_id=?', (soon, tid))
    health = client.get(f'/api/workspaces/{tid}/integrations/meta/health').json()
    assert (health['token']['days_left'], health['overall']) == (3, 'attention')
    past = (main.datetime.now(main.timezone.utc) - main.timedelta(hours=1)).isoformat(timespec='seconds')
    with main.connect() as db:
        db.execute('UPDATE meta_connection_state SET token_expires_at=? WHERE tenant_id=?', (past, tid))
    assert client.get(f'/api/workspaces/{tid}/integrations/meta/health').json()['overall'] == 'reauth_required'


# ---------------------------------------------------------------- Page posts (pages_read_engagement) ------------

def page_posts(client, tid):
    return client.get(f'/api/workspaces/{tid}/integrations/meta/page-posts')


def test_studio_page_posts_read_only_the_selected_page_and_store_nothing(client, fake):
    tid, hdr = ready_workspace(client, fake)  # Page 501 selected for this workspace
    with main.connect() as db:
        stored_before = main.qrow(db, 'SELECT COUNT(*) AS n FROM provider_snapshots')['n']
    response = page_posts(client, tid)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data['page'] == {'id': '501', 'name': 'Spa A', 'picture': 'https://scontent.xx.fbcdn.net/v/page501.jpg'}
    assert len(data['posts']) == 10 and all(post['id'].startswith('501_') for post in data['posts'])
    first = data['posts'][0]
    assert set(first) == {'id', 'message', 'created_time', 'picture', 'permalink', 'eligible_for_promotion'}
    assert next(post for post in data['posts'] if post['id'] == '501_1003')['eligible_for_promotion'] is False
    page_call = next(call for call in fake.calls if call[1] == '501')
    posts_call = next(call for call in fake.calls if call[1] == '501/posts')
    assert page_call[2] == 'token-A' and 'access_token' in page_call[3]['fields']
    assert posts_call[2] == 'page-token-501' and posts_call[3]['limit'] == 10
    assert 'followers' not in json.dumps([call[3] for call in fake.calls])  # no follower data requested
    assert 'page-token' not in response.text and 'token-A' not in response.text
    with main.connect() as db:
        assert main.qrow(db, 'SELECT COUNT(*) AS n FROM provider_snapshots')['n'] == stored_before
    manager, _ = member_client(tid, 'manager@example.com', 'manager')
    assert page_posts(manager, tid).status_code == 200
    viewer, _ = member_client(tid, 'viewer@example.com', 'viewer')
    assert page_posts(viewer, tid).status_code == 403
    stranger, _ = member_client(tid, 'stranger@example.com', None)
    assert page_posts(stranger, tid).status_code == 404


def test_page_posts_need_a_page_selected_for_this_workspace(client, fake):
    tid, hdr = session(client)
    connect_meta(client, tid, hdr, 'code-A')
    select(client, tid, hdr, ad_account_id='act_111')  # ad account only, no Page
    response = page_posts(client, tid)
    assert response.status_code == 409 and 'Choose the Facebook Page' in response.json()['detail']
    assert not any(call[1].endswith('/posts') for call in fake.calls)


def test_launch_with_a_page_post_reviews_its_real_text_and_uses_object_story_id(client, fake):
    tid, hdr = ready_workspace(client, fake)
    cid = pending_campaign(client, tid, hdr)
    publish = {**launch(), 'object_story_id': '501_1001', 'headline': '', 'primary_text': 'client-supplied text',
               'image_url': ''}
    request = request_change(client, tid, hdr, {'action': 'publish', 'campaign_id': cid, 'publish': publish})
    assert request['status'] == 'awaiting_owner', request['seed_report']
    assert 'page_post_live' in {item['key'] for item in request['seed_report']['checks']}
    reviewed = fake.seed_reviews[-1]['creative']
    assert reviewed['existing_page_post_text'] == 'Spa A post 1: unwind with a 60-minute massage'
    assert 'client-supplied text' not in json.dumps(reviewed)  # Seed reviews what Meta holds, not the browser
    approved = client.post(f'/api/workspaces/{tid}/integrations/meta/change-requests/{request["id"]}/approve',
                           headers=hdr, json={})
    assert approved.status_code == 200, approved.text
    creative = next(item['params'] for item in fake.objects.values() if item['edge'] == 'adcreatives')
    assert creative['object_story_id'] == '501_1001' and 'object_story_spec' not in creative


def test_page_posts_from_other_pages_or_not_promotable_are_blocked(client, fake):
    tid, hdr = ready_workspace(client, fake)
    cid = pending_campaign(client, tid, hdr)
    foreign = request_change(client, tid, hdr, {'action': 'publish', 'campaign_id': cid,
                                                'publish': {**launch(), 'object_story_id': '503_1'}})
    assert 'payload_complete' in failed_checks(foreign)
    blocked = request_change(client, tid, hdr, {'action': 'publish', 'campaign_id': cid,
                                                'publish': {**launch(), 'object_story_id': '501_1003'}})
    assert 'page_post_live' in failed_checks(blocked)
    assert fake.posts() == []


def test_new_image_ads_still_need_text_and_image(client, fake):
    tid, hdr = ready_workspace(client, fake)
    cid = pending_campaign(client, tid, hdr)
    response = client.post(f'/api/workspaces/{tid}/integrations/meta/change-requests', headers=hdr, json={
        'action': 'publish', 'campaign_id': cid, 'publish': {**launch(), 'headline': '', 'image_url': ''}})
    assert response.status_code == 422


def test_content_security_policy_allows_only_meta_image_hosts(client):
    policy = client.get('/app').headers['content-security-policy']
    img_src = next(part for part in policy.split(';') if part.strip().startswith('img-src'))
    assert 'https://*.fbcdn.net' in img_src and 'https://*.fbsbx.com' in img_src
    script_src = next(part for part in policy.split(';') if part.strip().startswith('script-src'))
    assert 'fbcdn' not in script_src and 'fbsbx' not in script_src


# ---------------------------------------------------------------- Launch blockers explain the fix ---------------

def test_budget_cap_messages_tell_the_owner_what_to_change(client, fake):
    tid, hdr = session(client)
    cid = pending_campaign(client, tid, hdr)  # AED 200 campaign, workspace cap still AED 0.00
    zero = client.post(f'/api/workspaces/{tid}/campaigns/{cid}/approve', headers=hdr, json={})
    assert zero.status_code == 409 and 'Set a Maximum approved budget in Controls & Budgets' in zero.json()['detail']
    client.post(f'/api/workspaces/{tid}/settings', headers=hdr,
                json={'mode': 'supervised', 'budget_limit_aed': '150'}).raise_for_status()
    low = client.post(f'/api/workspaces/{tid}/campaigns/{cid}/approve', headers=hdr, json={})
    assert low.status_code == 409
    assert low.json()['detail'] == ('Approving this AED 200.00 campaign would exceed the Maximum approved budget '
                                    '(AED 0.00 of AED 150.00 already approved). Raise it in Controls & Budgets.')
    connect_meta(client, tid, hdr, 'code-A')
    select(client, tid, hdr, ad_account_id='act_111', page_id='501', pixel_id='70100001')
    blocked = request_change(client, tid, hdr, {'action': 'publish', 'campaign_id': cid, 'publish': launch()})
    detail = next(item['detail'] for item in blocked['seed_report']['checks'] if item['key'] == 'budget_upper_bounds')
    assert 'Raise it in Controls & Budgets' in detail


def test_missing_pixel_message_explains_how_to_fix_it(client, fake):
    tid, hdr = session(client)
    connect_meta(client, tid, hdr, 'code-A')
    select(client, tid, hdr, ad_account_id='act_111', page_id='501')  # no Pixel
    client.post(f'/api/workspaces/{tid}/settings', headers=hdr,
                json={'mode': 'supervised', 'budget_limit_aed': '500'}).raise_for_status()
    cid = pending_campaign(client, tid, hdr)  # bookings objective
    blocked = request_change(client, tid, hdr, {'action': 'publish', 'campaign_id': cid, 'publish': launch()})
    detail = next(item['detail'] for item in blocked['seed_report']['checks'] if item['key'] == 'payload_complete')
    assert 'Choose Meta assets' in detail and 'Website traffic' in detail
    traffic = pending_campaign(client, tid, hdr, objective='traffic')
    allowed = request_change(client, tid, hdr, {'action': 'publish', 'campaign_id': traffic, 'publish': launch()})
    assert allowed['status'] == 'awaiting_owner'


def test_messenger_webhook_and_reply_are_scoped_and_idempotent(client, monkeypatch):
    from uuid import uuid4

    tenant, csrf = session(client)
    page, contact = '1401569339703445', '123456789'
    monkeypatch.setattr(main, 'META_APP_SECRET', 'messenger-test-secret')
    monkeypatch.setattr(main, 'META_WEBHOOK_VERIFY_TOKEN', 'messenger-verify-test')
    monkeypatch.setattr(main, 'META_MESSENGER_WORKSPACE_ID', tenant)
    monkeypatch.setattr(main, 'META_MESSENGER_PAGE_ID', page)
    monkeypatch.setattr(main, 'META_MESSENGER_PAGE_TOKEN', 'test-page-token')

    def event(mid, text, **extra):
        return {'sender': {'id': contact}, 'recipient': {'id': page},
                'message': {'mid': mid, 'text': text, **extra}, 'timestamp': int(time.time() * 1000)}

    raw = json.dumps({'object': 'page', 'entry': [
        {'id': '9999999', 'messaging': [event('wrong-page', 'Wrong Page')]},
        {'id': page, 'messaging': [
            event('in-1', 'Opening hours?'), event('echo-1', 'From the Page', is_echo=True)
        ]},
    ]}).encode()
    webhook = '/api/integrations/meta/webhook'
    assert client.post(webhook, content=raw).status_code == 401
    signature = 'sha256=' + main.hmac.new(b'messenger-test-secret', raw, main.hashlib.sha256).hexdigest()
    headers = {'X-Hub-Signature-256': signature}
    assert client.post(webhook, content=raw, headers=headers).json()['accepted'] == 1
    assert client.post(webhook, content=raw, headers=headers).json()['accepted'] == 0

    base = f'/api/workspaces/{tenant}/integrations/meta/messenger'
    conversations = client.get(base).json()['conversations']
    assert [(item['contact_id'], item['preview']) for item in conversations] == [(contact, 'Opening hours?')]
    thread = f'{base}/{contact}'
    assert client.get(thread).json()['can_reply'] is True
    assert client.get(f'{base}/123').status_code == 404

    calls = []

    def graph(method, path, token, params, **kwargs):
        calls.append((method, path, token, params))
        return {'message_id': 'out-1'}

    monkeypatch.setattr(main, 'meta_graph', graph)
    reply = {'text': 'We open at 10 AM.', 'request_id': str(uuid4())}
    assert client.post(f'{thread}/reply', json=reply).status_code == 403
    assert client.post(f'{thread}/reply', json=reply, headers=csrf).json() == {'status': 'sent'}
    assert client.post(f'{thread}/reply', json=reply, headers=csrf).json() == {'status': 'sent'}
    assert len(calls) == 1
    method, path, token, params = calls[0]
    assert (method, path, token) == ('POST', f'{page}/messages', 'test-page-token')
    assert params['messaging_type'] == 'RESPONSE'
    assert json.loads(params['recipient']) == {'id': contact}
    assert [(m['direction'], m['body']) for m in client.get(thread).json()['messages']] == [
        ('incoming', 'Opening hours?'), ('outgoing', 'We open at 10 AM.')]

    with main.connect() as db:
        db.execute("UPDATE meta_messenger_messages SET occurred_at=? WHERE direction='incoming'",
                   ((datetime.now(timezone.utc) - timedelta(hours=25)).isoformat(),))
    assert client.get(thread).json()['can_reply'] is False
    assert client.post(f'{thread}/reply', json={**reply, 'request_id': str(uuid4())}, headers=csrf).status_code == 409

    other = 'another-workspace'
    with main.connect() as db:
        db.execute('INSERT INTO tenants VALUES(?,?,?)', (other, 'Other workspace', main.utcnow()))
    assert client.get(base.replace(tenant, other)).status_code == 404


def test_messenger_reviewer_only_sees_challenge_and_can_reply_once(client, monkeypatch):
    tenant, _ = session(client)
    page = '1401569339703445'
    code = 'd2d67235de29ab359e60b902'
    password = 'a-long-generated-reviewer-password'
    config = {
        'META_APP_SECRET': 'test-secret', 'META_WEBHOOK_VERIFY_TOKEN': 'test-token',
        'META_MESSENGER_WORKSPACE_ID': tenant, 'META_MESSENGER_PAGE_ID': page,
        'META_MESSENGER_PAGE_TOKEN': 'test-page-token', 'META_MESSENGER_REVIEW_PASSWORD': password,
        'META_MESSENGER_REVIEW_CODE': code,
        'META_MESSENGER_REVIEW_EXPIRES_AT': (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
    }
    for key, value in config.items():
        monkeypatch.setattr(main, key, value)
    client.cookies.clear()
    client.auth = ('meta-messenger-review', password)
    message_path = '/review/messenger/messages'
    reply_path = '/review/messenger/reply'
    assert client.get('/review/messenger').status_code == 200
    assert client.get(message_path, auth=('meta-messenger-review', 'wrong')).status_code == 401
    assert client.get(f'/api/workspaces/{tenant}/integrations/meta/messenger').status_code == 401

    challenge = f'Adswise Meta review {code}'
    now = int(time.time() * 1000)
    assert main.meta_messenger_ingest(page, [
        {'message': {'mid': 'test', 'text': challenge}, 'sender': {'id': '123'},
         'recipient': {'id': page}, 'timestamp': now},
        {'message': {'mid': 'private', 'text': 'Private customer chat'}, 'sender': {'id': '456'},
         'recipient': {'id': page}, 'timestamp': now},
    ]) == 2
    inbox = client.get(message_path).json()
    assert inbox['challenge'] == challenge
    assert [message['body'] for message in inbox['messages']] == [challenge]

    calls = []

    def graph(method, path, token, params, **kwargs):
        calls.append(json.loads(params['recipient']))
        return {'message_id': 'review-reply'}

    monkeypatch.setattr(main, 'meta_graph', graph)
    with main.connect() as db:
        private = main.qrow(db, "SELECT id FROM meta_messenger_messages WHERE remote_id='private'")
    headers = {'X-Adswise-Review': '1'}
    assert client.post(reply_path, json={'message_id': private['id'], 'text': 'Hello'},
                       headers=headers).status_code == 404
    reply = {'message_id': inbox['messages'][0]['id'], 'text': 'Review reply'}
    assert client.post(reply_path, json=reply).status_code == 403
    assert client.post(reply_path, json=reply, headers=headers).json()['status'] == 'sent'
    assert client.post(reply_path, json=reply, headers=headers).json()['status'] == 'sent'
    assert calls == [{'id': '123'}]
    assert client.get(message_path).json()['messages'][0]['reply'] == {'body': 'Review reply', 'status': 'sent'}
    monkeypatch.setattr(main, 'META_MESSENGER_REVIEW_EXPIRES_AT', '2000-01-01T00:00:00+00:00')
    assert client.get(message_path).status_code == 404


@pytest.mark.parametrize('platform,asset,comment_id,endpoint,token,scopes', [
    ('facebook', '501', '501_123', '501_123/comments', 'page-token', ['pages_manage_engagement']),
    ('instagram', '601', '123', '123/replies', 'page-token', ['instagram_basic', 'instagram_manage_comments']),
])
@pytest.mark.parametrize('uncertain', [False, True])
def test_manual_comment_reply_is_scoped_and_deduplicated(
    client, fake, monkeypatch, platform, asset, comment_id, endpoint, token, scopes, uncertain,
):
    tenant, headers = ready_workspace(client, fake)
    action_ids = []
    for binding in ('999', asset, asset):
        payload = {'id': comment_id, 'sequence': len(action_ids)}
        event, _ = main.meta_store_webhook_event(tenant, platform, binding, 'comment', payload)
        main.meta_process_comment_event(event, tenant, {
            'comment_id': comment_id, 'asset_type': platform, 'asset_id': binding,
            'author_id': 'commenter', 'text': 'What time do you open?',
        })
        with main.connect() as db:
            action_ids.append(main.qrow(db, 'SELECT id FROM meta_comment_actions WHERE event_id=?', (event,))['id'])

    calls = []

    def graph(method, path, access_token, params, timeout=None):
        if method == 'GET':
            assert (platform, path, access_token) == ('instagram', '501', 'token-A')
            assert params == {'fields': 'id,access_token,instagram_business_account{id}'}
            return {'id': '501', 'access_token': 'page-token', 'instagram_business_account': {'id': asset}}
        assert (method, path, access_token, params) == ('POST', endpoint, token, {'message': 'We open at nine.'})
        calls.append(path)
        if uncertain:
            raise main.MetaAPIError('network')
        return {'id': '85329'}

    monkeypatch.setattr(main, 'meta_graph', graph)
    monkeypatch.setattr(main, 'meta_page_context', lambda *_: ({'id': '501'}, 'page-token'))
    base = f'/api/workspaces/{tenant}/integrations/meta/comments'
    message = {'text': 'We open at nine.'}
    assert client.post(f'{base}/{action_ids[0]}/reply', headers=headers, json=message).status_code == 404
    assert client.post(f'{base}/{action_ids[1]}/reply', headers=headers, json=message).status_code == 403
    main.meta_save_granted_scopes(tenant, [*main.META_REQUIRED_SCOPES, *scopes])
    viewer, viewer_headers = member_client(tenant, 'comment-viewer@example.com', 'viewer')
    assert viewer.post(f'{base}/{action_ids[1]}/reply', headers=viewer_headers, json=message).status_code == 403
    expected = 'unknown' if uncertain else 'sent'
    for action_id in action_ids[1:]:
        response = client.post(f'{base}/{action_id}/reply', headers=headers, json=message)
        assert response.status_code == 200, response.text
        assert response.json() == {'status': expected}
    rows = client.get(base).json()['comments']
    assert [row['reply_status'] for row in rows if row['asset_id'] == asset] == [expected, expected]
    assert calls == [endpoint]
