import hashlib
import json
import os
import secrets
from urllib.parse import parse_qs, urlparse

os.environ.setdefault('ADMIN_EMAIL','owner@example.com')
os.environ.setdefault('ADMIN_PASSWORD','really-long-integration-password-123')
os.environ.setdefault('COOKIE_SECURE','false')

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from app import main


@pytest.fixture
def client(tmp_path,monkeypatch):
    monkeypatch.setattr(main,'DB_PATH',tmp_path/'adsagent.db')
    monkeypatch.setattr(main,'AI_API_KEY','')
    monkeypatch.setattr(main,'AI_BASE_URL','')
    monkeypatch.setattr(main,'MINIMAX_API_KEY','')
    monkeypatch.setattr(main,'ARK_API_KEY','')
    monkeypatch.setattr(main,'ARK_BASE_URL','https://ark.cn-beijing.volces.com/api/v3')
    monkeypatch.setattr(main,'ARK_MODEL','doubao-seed-2-1-pro-260915')
    monkeypatch.setattr(main,'META_APP_ID','')
    monkeypatch.setattr(main,'META_APP_SECRET','')
    monkeypatch.setattr(main,'META_LOGIN_CONFIG_ID','')
    monkeypatch.setattr(main,'TIKTOK_APP_ID','')
    monkeypatch.setattr(main,'TIKTOK_APP_SECRET','')
    monkeypatch.setattr(main,'TIKTOK_AUTHORIZATION_URL','')
    monkeypatch.setattr(main,'GOOGLE_GROWTH_CLIENT_ID','')
    monkeypatch.setattr(main,'GOOGLE_GROWTH_CLIENT_SECRET','')
    main._LOGIN_ATTEMPTS.clear()
    main._HEATMAP_BATCHES.clear()
    main.init_db()
    with TestClient(main.app) as c:
        yield c


def session(client):
    r=client.post('/api/login',json={'email':os.environ['ADMIN_EMAIL'],'password':os.environ['ADMIN_PASSWORD']})
    assert r.status_code == 200
    boot=client.get('/api/bootstrap').json()
    return boot['tenants'][0]['id'], {'X-CSRF-Token':boot['csrf']}


def draft():
    return {'name':'Wellness weekends','provider':'meta','objective':'bookings',
            'service':'Spa Massage','brief':'Promote our sessions','copy':'Take time to unwind.',
            'landing_url':'https://example.com/book','budget_aed':'200.00',
            'audience_location':'Abu Dhabi, UAE','audience_age_min':25,'audience_age_max':55,
            'audience_gender':'all','audience_interests':'massage, wellness',
            'placements':'Instagram and Facebook feeds',
            'image_urls':'https://cdn.example.com/massage.jpg','call_to_action':'BOOK_NOW'}


def test_health_and_static(client):
    assert client.get('/api/health').json()['status']=='ok'
    homepage=client.get('/')
    assert homepage.status_code==200
    assert 'Every signal. One clear move.' in homepage.text
    assert 'Clearer campaigns.' in homepage.text
    assert 'info@ads-wise.com' in homepage.text
    assert 'aria-label="adswise"' in homepage.text
    assert 'href="/terms">Terms</a>' in homepage.text
    assert 'href="/data-deletion">Data Deletion</a>' in homepage.text
    assert 'href="/public-authority-data-requests">Authority Requests</a>' in homepage.text
    assert 'data-theme="dark"' in homepage.text
    cinematic_js=client.get('/assets/cinematic.js')
    assert cinematic_js.status_code==200
    assert 'sg("adw2_theme")||"dark"' in cinematic_js.text
    assert 'const LOGIN_URL = "/app"' in cinematic_js.text
    assert client.get('/app').status_code==200
    assert client.get('/signup').status_code==200
    assert client.get('/reset-password').status_code==200
    assert client.get('/privacy').status_code==200
    terms=client.get('/terms')
    assert terms.status_code==200
    assert 'IMPZ, GAL Building 16, Unit 403, Dubai, United Arab Emirates' in terms.text
    assert client.get('/data-deletion').status_code==200
    authority=client.get('/public-authority-data-requests')
    assert authority.status_code==200
    assert 'Public Authority Data Request Policy' in authority.text
    assert 'info@ads-wise.com' in authority.text
    assert client.get('/assets/style.css').status_code==200
    assert client.get('/assets/analytics.css').status_code==200
    app_js=client.get('/assets/app.js')
    assert app_js.status_code==200
    assert 'tenantLoading:false' in app_js.text
    assert 'workspace?.tenant?.id===id' in app_js.text
    assert 'tenantReady(tenant)' in app_js.text
    assert 'Meta refreshes only when the owner explicitly chooses Sync Meta' in app_js.text
    assert client.get('/assets/workspace-isolation.js').status_code==200
    assert client.get('/assets/landing.css').status_code==200
    assert client.get('/assets/cinematic.css').status_code==200
    assert client.get('/assets/landing-footer.css').status_code==200
    assert client.get('/assets/brand-palette.css').status_code==200
    assert client.get('/assets/landing.js').status_code==200
    analytics_tag=client.get('/assets/analytics-tag.js')
    assert analytics_tag.status_code==200
    assert 'G-4F7P3370QN' in analytics_tag.text
    assert 'G-4F7P3370QN' in homepage.text
    assert client.get('/assets/responsive-fixes.css').status_code==200
    assert client.get('/assets/dashboard-redesign.css').status_code==200
    assert client.get('/assets/adwise-mark.svg').status_code==200
    assert client.get('/assets/adwise-ad-mark-v2.png').status_code==200
    assert client.get('/assets/adwise-icon-192.png').status_code==200
    assert client.get('/assets/adwise-icon-512.png').status_code==200
    assert '/assets/adwise-ad-mark-v2.png' in client.get('/').text
    assert client.get('/manifest.webmanifest').status_code==200
    assert client.get('/service-worker.js').status_code==200
    assert client.get('/assets/signup.js').status_code==200
    assert client.get('/assets/reset-password.js').status_code==200
    assert client.get('/assets/privacy.css').status_code==200
    assert "frame-ancestors 'none'" in client.get('/').headers['content-security-policy']
    assert 'Forgot password?' in client.get('/app').text


def test_login_required(client):
    assert client.get('/api/bootstrap').status_code==401
    assert client.get('/api/workspaces/bad').status_code==401
    assert client.post('/api/login',json={'email':'owner@example.com','password':'not-it'}).status_code==401


def test_password_reset_and_successful_logins_do_not_lock(client, monkeypatch):
    sent = []
    monkeypatch.setattr(main, 'send_registration_email',
                        lambda to, subject, text: sent.append((to, subject, text)) or True)
    unknown = client.post('/api/forgot-password', json={'email': 'missing@example.com'})
    known = client.post('/api/forgot-password', json={'email': os.environ['ADMIN_EMAIL']})
    assert unknown.status_code == known.status_code == 200
    assert unknown.json()['message'] == known.json()['message']
    assert len(sent) == 1 and sent[0][0] == os.environ['ADMIN_EMAIL']
    token = parse_qs(urlparse(sent[0][2].splitlines()[2]).query)['token'][0]
    new_password = 'new-secure-owner-password-456'
    reset = client.post('/api/reset-password', json={'token': token, 'password': new_password})
    assert reset.status_code == 200
    assert client.post('/api/reset-password', json={'token': token, 'password': new_password}).status_code == 400
    assert client.post('/api/login', json={'email': os.environ['ADMIN_EMAIL'],
                                            'password': os.environ['ADMIN_PASSWORD']}).status_code == 401
    for _ in range(10):
        assert client.post('/api/login', json={'email': os.environ['ADMIN_EMAIL'],
                                                'password': new_password}).status_code == 200


def test_csrf_and_authenticated_session(client):
    tid, hdr=session(client)
    assert client.post('/api/workspaces',json={'name':'New Spa'}).status_code==403
    assert client.get(f'/api/workspaces/{tid}').status_code==200
    assert client.post('/api/workspaces',headers=hdr,json={'name':'New Spa'}).status_code==200
    assert len(client.get('/api/bootstrap').json()['tenants'])==2


def test_tenant_tracking_configuration(client):
    tid, headers = session(client)
    initial = client.get(f'/api/workspaces/{tid}').json()
    assert initial['tracking']['meta_pixel_id'] == ''
    saved = client.post(f'/api/workspaces/{tid}/tracking', headers=headers, json={
        'meta_pixel_id': '123456789012345', 'tiktok_pixel_id': 'CABC12345',
        'lead_event': 'Lead', 'booking_event': 'Schedule'})
    assert saved.status_code == 200
    workspace = client.get(f'/api/workspaces/{tid}').json()
    assert workspace['tracking']['meta_pixel_id'] == '123456789012345'
    assert workspace['tracking']['tiktok_pixel_id'] == 'CABC12345'
    assert workspace['tracking']['events']['booking'] == 'Schedule'
    assert client.post(f'/api/workspaces/{tid}/tracking', headers=headers, json={
        'meta_pixel_id': 'not-a-number', 'tiktok_pixel_id': ''}).status_code == 422


def test_tenant_tracking_script_is_scoped_and_contains_no_secrets(client):
    tid, headers = session(client)
    assert client.get(f'/tracking/{tid}.js').status_code == 404
    client.post(f'/api/workspaces/{tid}/tracking', headers=headers, json={
        'meta_pixel_id': '123456789012345', 'tiktok_pixel_id': 'CABC12345',
        'lead_event': 'Lead', 'booking_event': 'Schedule'}).raise_for_status()
    response = client.get(f'/tracking/{tid}.js')
    assert response.status_code == 200
    assert response.headers['content-type'].startswith('application/javascript')
    assert '123456789012345' in response.text and 'CABC12345' in response.text
    assert 'adwiseTrack' in response.text and 'PageView' in response.text
    assert 'APP_SECRET' not in response.text and 'refresh_token' not in response.text
    assert client.get('/tracking/not-a-workspace.js').status_code == 404


def test_tenant_heatmap_is_consent_gated_domain_scoped_and_private(client):
    tid, headers = session(client)
    saved = client.post(f'/api/workspaces/{tid}/tracking', headers=headers, json={
        'meta_pixel_id': '', 'tiktok_pixel_id': '', 'heatmaps_enabled': True,
        'allowed_domains': 'tenant.example\nwww.tenant.example'})
    assert saved.status_code == 200
    script = client.get(f'/tracking/{tid}.js')
    assert script.status_code == 200
    assert 'adwiseAnalyticsConsent===true' in script.text
    assert 'data-adwise-private' in script.text
    assert 'visitor' not in script.text.lower()
    batch = {'events': [
        {'type': 'pageview', 'path': '/book?secret=removed', 'device': 'mobile'},
        {'type': 'click', 'path': '/book', 'device': 'mobile', 'x': 525, 'y': 175},
        {'type': 'engagement', 'path': '/book', 'device': 'mobile', 'value': 30},
        {'type': 'scroll', 'path': '/book', 'device': 'mobile', 'value': 80},
    ]}
    rejected = client.post(f'/heatmap/{tid}', headers={'Origin': 'https://attacker.example'}, json=batch)
    assert rejected.status_code == 403
    accepted = client.post(f'/heatmap/{tid}', headers={'Origin': 'https://tenant.example'}, json=batch)
    assert accepted.status_code == 204
    report = client.get(f'/api/workspaces/{tid}/heatmap').json()
    assert report['selected_page'] == '/book'
    assert report['pages'][0] == {'page_path': '/book', 'views': 1, 'clicks': 1,
                                  'active_seconds': 30, 'max_scroll': 80}
    assert report['points'][0]['x_bucket'] == 10
    assert report['points'][0]['y_bucket'] == 3
    assert report['forecast']['next_period_views'] == 1
    assert report['forecast']['confidence'] == 'low'
    assert report['recommendations']
    assert 'email' not in json.dumps(report).lower()


def test_heatmap_reports_are_workspace_isolated_and_can_be_cleared(client):
    tid, headers = session(client)
    client.post(f'/api/workspaces/{tid}/tracking', headers=headers, json={
        'heatmaps_enabled': True, 'allowed_domains': 'one.example'}).raise_for_status()
    client.post(f'/heatmap/{tid}', headers={'Origin': 'https://one.example'}, json={
        'events': [{'type': 'click', 'path': '/private-one', 'device': 'desktop', 'x': 1, 'y': 1}]
    }).raise_for_status()
    second = client.post('/api/workspaces', headers=headers, json={'name': 'Second'}).json()['id']
    assert client.get(f'/api/workspaces/{second}/heatmap').json()['pages'] == []
    cleared = client.delete(f'/api/workspaces/{tid}/heatmap', headers=headers)
    assert cleared.status_code == 200 and cleared.json()['events_removed'] == 1
    assert client.get(f'/api/workspaces/{tid}/heatmap').json()['pages'] == []


def test_seed_performance_analysis_is_advisory_cached_and_tenant_isolated(client, monkeypatch):
    tid, headers = session(client)
    monkeypatch.setattr(main, 'ARK_API_KEY', 'test-key-never-persisted')
    captured = []

    async def fake_seed(dataset):
        captured.append(dataset)
        return {
            'executive_summary': 'Traffic is stable; collect more conversion data.',
            'confidence': 'low',
            'forecast': {'next_30_day_clicks': 12, 'next_30_day_conversions': None,
                         'predicted_cpa_aed': None, 'basis': 'Limited aggregate history.'},
            'findings': ['No conversion history is available.'],
            'recommendations': [{'priority': 'high', 'title': 'Verify conversion tracking',
                                 'action': 'Test the booking conversion tag.',
                                 'rationale': 'Forecasting requires reliable outcomes.',
                                 'expected_impact': 'Better measurement confidence.',
                                 'metric_to_watch': 'Recorded conversions',
                                 'requires_approval': True}],
            'experiments': ['Test one CTA variation.'],
            'data_quality_notes': ['Sample size is small.'],
        }

    monkeypatch.setattr(main, 'seed_analyze_performance', fake_seed)
    first = client.post(f'/api/workspaces/{tid}/agent/performance-analysis', headers=headers, json={})
    assert first.status_code == 200
    assert first.json()['provider'] == 'seed' and first.json()['cached'] is False
    assert captured[0]['constraints']['no_automatic_campaign_changes'] is True
    assert 'token' not in json.dumps(captured[0]).lower()
    second = client.post(f'/api/workspaces/{tid}/agent/performance-analysis', headers=headers, json={})
    assert second.status_code == 200 and second.json()['cached'] is True
    assert len(captured) == 1
    workspace = client.get(f'/api/workspaces/{tid}').json()
    assert workspace['seed_analysis']['analysis']['recommendations'][0]['requires_approval'] is True
    other = client.post('/api/workspaces', headers=headers, json={'name': 'Other tenant'}).json()['id']
    assert client.get(f'/api/workspaces/{other}').json()['seed_analysis'] is None


def test_seed_response_normalizes_content_parts_and_schema_drift():
    payload = {'choices': [{'message': {'content': [{'type': 'text', 'text': json.dumps({
        'executive_summary': 'Useful analysis',
        'confidence': 'MEDIUM',
        'forecast': {'next_30_day_clicks': '12', 'next_30_day_conversions': -2,
                     'predicted_cpa_aed': 'not-known'},
        'findings': ['Finding'],
        'recommendations': [{'priority': 'URGENT', 'title': 'Test landing page',
                             'action': 'Run an A/B test.', 'rationale': 'Bounce rate may improve.',
                             'metric_to_watch': 'Conversion rate', 'requires_approval': False}],
        'experiments': ['A/B test'], 'data_quality_notes': [],
    })}]}}]}
    normalized = main.normalize_seed_analysis(main.parse_model_json_object(main.seed_response_text(payload)))
    assert normalized['confidence'] == 'medium'
    assert normalized['forecast']['next_30_day_clicks'] == 12
    assert normalized['forecast']['next_30_day_conversions'] is None
    assert normalized['forecast']['basis']
    assert normalized['recommendations'][0]['priority'] == 'medium'
    assert normalized['recommendations'][0]['requires_approval'] is True
    assert normalized['recommendations'][0]['expected_impact']


def test_sitemap_submission_is_limited_to_connected_tenant_property(client, monkeypatch):
    class PutResponse:
        status_code = 200

        def raise_for_status(self):
            return None

    tid, headers = session(client)
    monkeypatch.setattr(main, 'GOOGLE_TOKEN_ENCRYPTION_KEY', Fernet.generate_key().decode())
    main.save_provider_connection(tid, 'google_growth', 'refresh-token', 'accounts/1', 'Business Profile')
    with main.connect() as db:
        db.execute('INSERT INTO provider_snapshots(tenant_id,provider,payload,updated_at) VALUES(?,?,?,?)',
                   (tid, 'google_growth', '{"search_console_sites":[{"siteUrl":"https://example.com/"}]}',
                    main.utcnow()))
    monkeypatch.setattr(main, 'google_growth_access_token', lambda connection: 'access-token')
    calls = []
    def fake_put(url, **kwargs):
        calls.append((url, kwargs))
        return PutResponse()
    monkeypatch.setattr(main.httpx, 'put', fake_put)
    result = client.post(f'/api/workspaces/{tid}/integrations/google-growth/sitemaps', headers=headers,
                         json={'site_url': 'https://example.com/',
                               'sitemap_url': 'https://example.com/sitemap.xml'})
    assert result.status_code == 200 and result.json()['submitted'] is True
    assert len(calls) == 1 and calls[0][1]['headers']['Authorization'] == 'Bearer access-token'
    denied = client.post(f'/api/workspaces/{tid}/integrations/google-growth/sitemaps', headers=headers,
                         json={'site_url': 'https://other.example/',
                               'sitemap_url': 'https://other.example/sitemap.xml'})
    assert denied.status_code == 409


def test_tenant_registration_and_team_invitation(client):
    registration = client.post('/api/register', json={
        'email': 'newtenant@example.com', 'password': 'new-tenant-password-12345',
        'business_name': 'New Wellness Tenant'})
    assert registration.status_code == 200 and registration.json()['status'] == 'pending'
    _, admin_headers = session(client)
    overview = client.get('/api/admin/overview').json()
    request_id = next(x['id'] for x in overview['registration_requests']
                      if x['email'] == 'newtenant@example.com')
    approved = client.post(f'/api/admin/registration-requests/{request_id}/approve',
                           headers=admin_headers, json={})
    assert approved.status_code == 200
    client.post('/api/logout', headers=admin_headers, json={})
    login = client.post('/api/login', json={'email': 'newtenant@example.com',
                                             'password': 'new-tenant-password-12345'})
    assert login.status_code == 200
    boot = client.get('/api/bootstrap').json()
    assert boot['tenants'][0]['name'] == 'New Wellness Tenant'
    tid, csrf = boot['tenants'][0]['id'], {'X-CSRF-Token': boot['csrf']}
    invitation = client.post(f'/api/workspaces/{tid}/invitations', headers=csrf,
                             json={'email': 'manager@example.com', 'role': 'manager'})
    assert invitation.status_code == 200
    invite_token = parse_qs(urlparse(invitation.json()['invite_url']).query)['invite'][0]
    client.post('/api/logout', headers=csrf, json={})
    accepted = client.post('/api/register', json={
        'email': 'manager@example.com', 'password': 'manager-password-12345',
        'business_name': '', 'invite_token': invite_token})
    assert accepted.status_code == 200 and accepted.json()['tenant_id'] == tid
    manager_boot = client.get('/api/bootstrap').json()
    manager_headers = {'X-CSRF-Token': manager_boot['csrf']}
    assert manager_boot['tenants'][0]['role'] == 'manager'
    campaign = client.post(f'/api/workspaces/{tid}/campaigns', headers=manager_headers, json=draft())
    assert campaign.status_code == 200
    assert client.post(f"/api/workspaces/{tid}/campaigns/{campaign.json()['id']}/approve",
                       headers=manager_headers, json={}).status_code == 403


def _member_workspace(name, members):
    """A workspace with the given (email, role) members; returns its id. Every password is the same."""
    tid = secrets.token_hex(12)
    with main.connect() as db:
        db.execute('INSERT INTO tenants VALUES(?,?,?)', (tid, name, main.utcnow()))
        db.execute('INSERT INTO tenant_settings(tenant_id) VALUES(?)', (tid,))
        for email, role in members:
            user = main.qrow(db, 'SELECT id FROM users WHERE email=?', (email,))
            uid = user['id'] if user else secrets.token_hex(12)
            if not user:
                db.execute('INSERT INTO users VALUES(?,?,?,?)',
                           (uid, email, main.hash_password('member-password-long-123'), main.utcnow()))
            db.execute('INSERT INTO memberships VALUES(?,?,?)', (uid, tid, role))
    return tid


def _sign_in(client, email):
    client.post('/api/logout', json={})
    assert client.post('/api/login', json={'email': email, 'password': 'member-password-long-123'}).status_code == 200
    return {'X-CSRF-Token': client.get('/api/bootstrap').json()['csrf']}


def test_owner_removes_member_and_access_ends_immediately(client):
    arks = _member_workspace('ARKS', [('ahmed@example.com', 'owner'), ('reviewer@example.com', 'owner'),
                                       ('viewer@example.com', 'viewer')])
    review = _member_workspace('Reviewer Workspace', [('reviewer@example.com', 'owner')])
    owner = _sign_in(client, 'ahmed@example.com')
    with main.connect() as db:
        inviter = main.qrow(db, 'SELECT id FROM users WHERE email=?', ('ahmed@example.com',))['id']
        db.execute('''INSERT INTO invitations(token_hash,tenant_id,email,role,invited_by,expires_at,accepted_at)
                      VALUES(?,?,?,?,?,?,NULL)''', ('unused-link', arks, 'reviewer@example.com', 'manager',
                                                    inviter, '2999-01-01T00:00:00+00:00'))
    removed = client.post(f'/api/workspaces/{arks}/members/remove', headers=owner,
                          json={'email': ' Reviewer@Example.com '})
    assert removed.status_code == 200
    members = client.get(f'/api/workspaces/{arks}').json()['members']
    assert [m['email'] for m in members] == ['ahmed@example.com', 'viewer@example.com']
    audit = client.get(f'/api/workspaces/{arks}').json()['audit']
    assert audit[0]['action'] == 'member.removed' and audit[0]['detail'] == {'email': 'reviewer@example.com',
                                                                               'role': 'owner'}
    with main.connect() as db:
        assert not main.qrow(db, 'SELECT 1 AS x FROM invitations WHERE tenant_id=? AND email=?',
                             (arks, 'reviewer@example.com'))
    # The removed person loses this workspace on their next request, and keeps their other workspace.
    reviewer = _sign_in(client, 'reviewer@example.com')
    assert [t['id'] for t in client.get('/api/bootstrap').json()['tenants']] == [review]
    assert client.get(f'/api/workspaces/{arks}').status_code == 404
    assert client.post(f'/api/workspaces/{arks}/settings', headers=reviewer, json={}).status_code == 404
    assert client.get(f'/api/workspaces/{review}').status_code == 200


def test_member_removal_guards(client):
    arks = _member_workspace('ARKS', [('ahmed@example.com', 'owner'), ('manager@example.com', 'manager')])
    other = _member_workspace('Other', [('someone@example.com', 'owner'), ('kept@example.com', 'viewer')])
    manager = _sign_in(client, 'manager@example.com')
    assert client.post(f'/api/workspaces/{arks}/members/remove', headers=manager,
                       json={'email': 'ahmed@example.com'}).status_code == 403
    owner = _sign_in(client, 'ahmed@example.com')
    myself = client.post(f'/api/workspaces/{arks}/members/remove', headers=owner, json={'email': 'ahmed@example.com'})
    assert myself.status_code == 409 and 'yourself' in myself.json()['detail']
    # Tenant isolation: an owner of one workspace cannot remove anyone from another workspace.
    assert client.post(f'/api/workspaces/{other}/members/remove', headers=owner,
                       json={'email': 'kept@example.com'}).status_code == 404
    assert client.post(f'/api/workspaces/{arks}/members/remove', headers=owner,
                       json={'email': 'kept@example.com'}).status_code == 404
    with main.connect() as db:
        assert main.qrow(db, 'SELECT COUNT(*) AS n FROM memberships WHERE tenant_id=?', (other,))['n'] == 2
    # The platform admin can act on any workspace, but never leaves it without an owner.
    _, admin = session(client)
    last = client.post(f'/api/workspaces/{arks}/members/remove', headers=admin, json={'email': 'ahmed@example.com'})
    assert last.status_code == 409 and 'only owner' in last.json()['detail']
    assert client.post(f'/api/workspaces/{arks}/members/remove', headers=admin,
                       json={'email': 'manager@example.com'}).status_code == 200
    # No CSRF token, no change.
    assert client.post(f'/api/workspaces/{arks}/members/remove', json={'email': 'ahmed@example.com'}).status_code == 403


def test_workspace_isolation(client):
    _, hdr=session(client)
    # Create another user without membership and give them an authorized session.
    with main.connect() as db:
        uid=secrets.token_hex(12)
        db.execute('INSERT INTO users VALUES(?,?,?,?)',
                   (uid,'other@example.com',main.hash_password('second-owner-password-long'),main.utcnow()))
    client.post('/api/logout',json={},headers=hdr)
    assert client.post('/api/login',json={'email':'other@example.com','password':'second-owner-password-long'}).status_code==200
    b=client.get('/api/bootstrap').json()
    assert b['tenants']==[]
    with main.connect() as db:
        tenant=main.qrow(db,'SELECT id FROM tenants LIMIT 1')['id']
    assert client.get(f'/api/workspaces/{tenant}').status_code==404
    assert client.post(f'/api/workspaces/{tenant}/campaigns',json=draft(),
                       headers={'X-CSRF-Token':b['csrf']}).status_code==404


def test_super_admin_can_access_and_manage_every_tenant(client):
    tid, headers = session(client)
    with main.connect() as db:
        other_tid = secrets.token_hex(12)
        db.execute('INSERT INTO tenants VALUES(?,?,?)', (other_tid, 'Unassigned Tenant', main.utcnow()))
        db.execute('INSERT INTO tenant_settings(tenant_id,mode,budget_limit_fils,stopped) VALUES(?,?,?,?)',
                   (other_tid, 'manual', 0, 0))
    boot = client.get('/api/bootstrap').json()
    assert boot['super_admin'] is True
    assert {tenant['id'] for tenant in boot['tenants']} == {tid, other_tid}
    workspace = client.get(f'/api/workspaces/{other_tid}')
    assert workspace.status_code == 200
    assert workspace.json()['current_role'] == 'owner'
    updated = client.post(f'/api/workspaces/{other_tid}/settings', headers=headers,
                          json={'mode':'supervised','budget_limit_aed':'500'})
    assert updated.status_code == 200


def test_super_admin_health_controls_and_developer_queue(client,monkeypatch):
    tenant_id,headers=session(client)
    assert client.get('/admin').status_code==200
    legacy=client.get('/super-admin',follow_redirects=False)
    assert legacy.status_code==308 and legacy.headers['location']=='/admin'
    overview=client.get('/api/admin/overview')
    assert overview.status_code==200
    payload=overview.json()
    assert payload['platform']['app_name']=='Ads-Wise — AI Marketing OS'
    assert payload['health']['database']=='healthy'
    assert {item['name'] for item in payload['health']['apis']} >= {
        'Google Ads API','Meta Marketing API','TikTok Marketing API','Resend Email API'}

    paused=client.post(f'/api/admin/tenants/{tenant_id}/controls',headers=headers,
                       json={'ai_paused':True})
    assert paused.status_code==200
    plan=client.post(f'/api/workspaces/{tenant_id}/agent/plan',headers=headers,json={
        'service':'Massage','provider':'meta','objective':'bookings','budget_aed':'100',
        'brief':'Create a booking campaign'})
    assert plan.status_code==423
    global_pause=client.post('/api/admin/ai-control',headers=headers,json={'paused':True})
    assert global_pause.status_code==200 and global_pause.json()['paused'] is True
    queued=client.post('/api/admin/developer-agent-requests',headers=headers,json={
        'agent':'codex','instructions':'Add a tested accessibility improvement to the admin dashboard.'})
    assert queued.status_code==200 and queued.json()['status']=='awaiting_runner'
    assert client.post('/mcp/developer',json={'jsonrpc':'2.0','id':1,'method':'tools/list'}).status_code==401
    monkeypatch.setattr(main,'MCP_AGENT_TOKEN','test-mcp-token')
    mcp_headers={'Authorization':'Bearer test-mcp-token'}
    listed=client.post('/mcp/developer',headers=mcp_headers,json={
        'jsonrpc':'2.0','id':2,'method':'tools/call','params':{
            'name':'list_development_tasks','arguments':{'agent':'codex'}}})
    assert listed.status_code==200 and queued.json()['id'] in listed.json()['result']['content'][0]['text']
    heartbeat=client.post('/mcp/developer',headers=mcp_headers,json={
        'jsonrpc':'2.0','id':3,'method':'tools/call','params':{
            'name':'report_runner_status','arguments':{
                'agent':'codex','status':'ready','runner_name':'test-runner'}}})
    assert heartbeat.status_code==200
    updated=client.post('/mcp/developer',headers=mcp_headers,json={
        'jsonrpc':'2.0','id':4,'method':'tools/call','params':{'name':'update_development_task','arguments':{
            'id':queued.json()['id'],'status':'needs_approval','branch_name':'codex/admin-a11y',
            'pull_request_url':'https://github.com/ahmedabuseif1997/ads-wise/pull/123'}}})
    assert updated.status_code==200
    refreshed=client.get('/api/admin/overview').json()
    assert refreshed['health']['global_ai_paused'] is True
    assert refreshed['agent_requests'][0]['agent']=='codex'
    assert next(item for item in refreshed['health']['developer_agents']
                if item['key']=='codex')['configured'] is True
    with main.connect() as db:
        member_id=secrets.token_hex(12)
        db.execute('INSERT INTO users VALUES(?,?,?,?)',
                   (member_id,'paused@example.com',main.hash_password('paused-tenant-password-123'),main.utcnow()))
        db.execute('INSERT INTO memberships VALUES(?,?,?)',(member_id,tenant_id,'owner'))
    assert client.post(f'/api/admin/tenants/{tenant_id}/controls',headers=headers,
                       json={'tenant_paused':True}).status_code==200
    client.post('/api/logout',headers=headers,json={})
    assert client.post('/api/login',json={'email':'paused@example.com',
                                           'password':'paused-tenant-password-123'}).status_code==200
    assert client.get(f'/api/workspaces/{tenant_id}').status_code==423


def test_approval_budget_and_audit(client):
    tid,hdr=session(client)
    r=client.post(f'/api/workspaces/{tid}/campaigns',json=draft(),headers=hdr)
    assert r.status_code==200
    cid=r.json()['id']
    assert client.post(f'/api/workspaces/{tid}/campaigns/{cid}/approve',json={},headers=hdr).status_code==409
    assert client.post(f'/api/workspaces/{tid}/campaigns/{cid}/submit',json={},headers=hdr).status_code==200
    assert client.post(f'/api/workspaces/{tid}/campaigns/{cid}/approve',json={},headers=hdr).status_code==409
    assert client.post(f'/api/workspaces/{tid}/settings',headers=hdr,
                       json={'mode':'supervised','budget_limit_aed':'100'}).status_code==200
    assert client.post(f'/api/workspaces/{tid}/campaigns/{cid}/approve',json={},headers=hdr).status_code==409
    assert client.post(f'/api/workspaces/{tid}/settings',headers=hdr,
                       json={'mode':'supervised','budget_limit_aed':'200'}).status_code==200
    res=client.post(f'/api/workspaces/{tid}/campaigns/{cid}/approve',json={},headers=hdr)
    assert res.status_code==200 and res.json()['published'] is False
    assert client.post(f'/api/workspaces/{tid}/campaigns/{cid}/approve',json={},headers=hdr).status_code==409
    w=client.get(f'/api/workspaces/{tid}').json()
    assert w['settings']['approved_budget_aed']=='200.00'
    assert w['live_metrics_available'] is False
    assert any(a['action']=='campaign.approved_internal_only' for a in w['audit'])


def test_stop_prevents_approval_and_ai(client):
    tid,hdr=session(client)
    res=client.post(f'/api/workspaces/{tid}/emergency-stop',json={},headers=hdr)
    assert res.status_code==200 and res.json()['external_accounts_paused'] is False
    ai=client.post(f'/api/workspaces/{tid}/agent/plan',headers=hdr,json={
       'brief':'Help promote spa weekend relaxation sessions',
       'service':'Hot stone massage', 'budget_aed':'500','objective':'bookings','provider':'meta'})
    assert ai.status_code==409
    assert client.post(f'/api/workspaces/{tid}/resume-automation',json={},headers=hdr).status_code==200
    ai=client.post(f'/api/workspaces/{tid}/agent/plan',headers=hdr,json={
       'brief':'Help promote spa weekend relaxation sessions',
       'service':'Hot stone massage', 'budget_aed':'500','objective':'bookings','provider':'meta'})
    assert ai.status_code==200
    assert ai.json()['mode'].startswith('Template only')
    assert ai.json()['published'] is False


def test_campaign_research_is_source_grounded_and_draft_only(client, monkeypatch):
    tid, hdr = session(client)
    payload = {'provider': 'meta', 'objective': 'bookings', 'service': 'Swedish massage',
               'budget_aed': '500', 'audience_location': 'Abu Dhabi, UAE',
               'landing_url': 'https://example.com/book', 'brief': 'Weekend appointments'}
    unavailable = client.post(f'/api/workspaces/{tid}/agent/recommend-campaign', headers=hdr, json=payload)
    assert unavailable.status_code == 503

    monkeypatch.setattr(main, 'AI_API_KEY', 'configured')
    monkeypatch.setattr(main, 'AI_BASE_URL', 'https://api.openai.com/v1')
    monkeypatch.setattr(main, 'AI_MODEL', 'test-model')

    async def fake_research(tenant_name, body):
        assert tenant_name and body.provider == 'meta'
        return ({'audience_summary': 'Broad local booking-intent audience',
                 'audience_age_min': 25, 'audience_age_max': 55, 'audience_gender': 'all',
                 'audience_interests': ['massage', 'wellness'],
                 'placements': ['Instagram Feed', 'Instagram Reels'],
                 'call_to_action': 'BOOK_NOW', 'asset_requirements': ['Licensed treatment image'],
                 'creative_angles': ['Quiet weekend reset'], 'missing_inputs': ['Current availability'],
                 'assumptions': ['Service is available in Abu Dhabi'], 'confidence': 'medium',
                 'research_summary': 'Provisional local-service recommendation.'},
                [{'title': 'Meta Advertising Standards',
                  'url': 'https://transparency.meta.com/policies/ad-standards/'}],
                'openai_web_search')

    monkeypatch.setattr(main, 'research_campaign', fake_research)
    response = client.post(f'/api/workspaces/{tid}/agent/recommend-campaign', headers=hdr, json=payload)
    assert response.status_code == 200
    data = response.json()
    assert data['published'] is False
    assert data['recommendation']['confidence'] == 'medium'
    assert data['evidence']['research_mode'] == 'openai_web_search'
    assert data['evidence']['sources'][0]['url'].startswith('https://')
    workspace = client.get(f'/api/workspaces/{tid}').json()
    assert any(item['action'] == 'agent.campaign_researched' for item in workspace['audit'])


def test_meta_and_tiktok_oauth_start_are_scoped(client, monkeypatch):
    tid, hdr = session(client)
    assert client.post(f'/api/workspaces/{tid}/integrations/meta/start', headers=hdr, json={}).status_code == 503
    assert client.post(f'/api/workspaces/{tid}/integrations/tiktok/start', headers=hdr, json={}).status_code == 503
    monkeypatch.setattr(main, 'PUBLIC_ORIGIN', 'https://spa-ads-agent.vercel.app')
    monkeypatch.setattr(main, 'GOOGLE_TOKEN_ENCRYPTION_KEY', Fernet.generate_key().decode())
    monkeypatch.setattr(main, 'META_APP_ID', 'meta-app')
    monkeypatch.setattr(main, 'META_APP_SECRET', 'meta-secret')
    monkeypatch.setattr(main, 'META_LOGIN_CONFIG_ID', '1685284999828927')
    monkeypatch.setattr(main, 'TIKTOK_APP_ID', 'tiktok-app')
    monkeypatch.setattr(main, 'TIKTOK_APP_SECRET', 'tiktok-secret')
    monkeypatch.setattr(main, 'TIKTOK_AUTHORIZATION_URL', 'https://business-api.tiktok.com/authorize?app_id=tiktok-app')
    meta = client.post(f'/api/workspaces/{tid}/integrations/meta/start', headers=hdr, json={})
    tiktok = client.post(f'/api/workspaces/{tid}/integrations/tiktok/start', headers=hdr, json={})
    assert meta.status_code == 200 and 'facebook.com/' in meta.json()['authorization_url']
    assert 'state=' in meta.json()['authorization_url']
    assert 'config_id=1685284999828927' in meta.json()['authorization_url']
    assert 'scope=' not in meta.json()['authorization_url']
    assert tiktok.status_code == 200 and 'business-api.tiktok.com/authorize' in tiktok.json()['authorization_url']
    assert 'state=' in tiktok.json()['authorization_url']


def test_tiktok_marketing_api_authorizes_selects_account_and_syncs_read_only(client, monkeypatch):
    tid, hdr = session(client)
    monkeypatch.setattr(main, 'PUBLIC_ORIGIN', 'https://ads-wise.com')
    monkeypatch.setattr(main, 'GOOGLE_TOKEN_ENCRYPTION_KEY', Fernet.generate_key().decode())
    monkeypatch.setattr(main, 'TIKTOK_APP_ID', 'tiktok-app')
    monkeypatch.setattr(main, 'TIKTOK_APP_SECRET', 'tiktok-secret')
    monkeypatch.setattr(main, 'TIKTOK_AUTHORIZATION_URL',
                        'https://business-api.tiktok.com/authorize?app_id=tiktok-app')

    class FakeResponse:
        def __init__(self, payload): self.payload = payload
        def raise_for_status(self): return None
        def json(self): return self.payload

    token_calls = []
    def exchange(*args, **kwargs):
        token_calls.append(kwargs['json'])
        return FakeResponse({'code': 0, 'data': {'access_token': 'long-term-token',
                            'advertiser_ids': ['7001', '7002']}})
    monkeypatch.setattr(main.httpx, 'post', exchange)
    started = client.post(f'/api/workspaces/{tid}/integrations/tiktok/start', headers=hdr, json={}).json()
    state = parse_qs(urlparse(started['authorization_url']).query)['state'][0]
    callback = client.get('/api/integrations/tiktok/callback',
                          params={'auth_code': 'one-time-code', 'state': state})
    assert callback.status_code == 200
    assert 'tiktok=authorized' in str(callback.url)
    assert token_calls[0]['is_long_term'] is True
    assert token_calls[0]['return_advertiser_ids'] is True
    accounts = client.get(f'/api/workspaces/{tid}/integrations/tiktok/accounts').json()['accounts']
    assert [item['advertiser_id'] for item in accounts] == ['7001', '7002']

    calls = []
    def marketing_get(url, **kwargs):
        calls.append((url, kwargs))
        if url.endswith('/advertiser/info/'):
            return FakeResponse({'code': 0, 'data': {'list': [{
                'advertiser_id': '7002', 'name': 'Adswise UAE', 'currency': 'AED',
                'timezone': 'Asia/Dubai'}]}})
        if url.endswith('/campaign/get/'):
            return FakeResponse({'code': 0, 'data': {'list': [{'campaign_id': 'c1'}]}})
        if url.endswith('/adgroup/get/'):
            return FakeResponse({'code': 0, 'data': {'list': [{'adgroup_id': 'g1'}]}})
        if url.endswith('/ad/get/'):
            return FakeResponse({'code': 0, 'data': {'list': [{'ad_id': 'a1'}]}})
        return FakeResponse({'code': 0, 'data': {'list': [{
            'dimensions': {'campaign_id': 'c1'},
            'metrics': {'spend': '12.50', 'impressions': '1000', 'clicks': '50', 'conversion': '4'}}]}})
    monkeypatch.setattr(main.httpx, 'get', marketing_get)
    selected = client.post(f'/api/workspaces/{tid}/integrations/tiktok/account', headers=hdr,
                           json={'advertiser_id': '7002'})
    assert selected.status_code == 200 and selected.json()['account_name'] == 'Adswise UAE'
    workspace = client.get(f'/api/workspaces/{tid}').json()
    assert workspace['integrations']['tiktok']['customer_id'] == '7002'
    assert workspace['integrations']['tiktok']['status'] == 'connected'

    synced = client.post(f'/api/workspaces/{tid}/integrations/tiktok/sync', headers=hdr, json={})
    assert synced.status_code == 200
    assert synced.json()['totals'] == {'campaigns': 1, 'ad_groups': 1, 'ads': 1,
                                      'spend': 12.5, 'impressions': 1000,
                                      'clicks': 50, 'conversions': 4.0}
    assert all(call[1]['headers'] == {'Access-Token': 'long-term-token'} for call in calls)
    assert all('long-term-token' not in str(call[1].get('params')) for call in calls)


def test_minimax_is_primary_provider(client, monkeypatch):
    tid, hdr = session(client)
    monkeypatch.setattr(main, 'MINIMAX_API_KEY', 'configured')
    monkeypatch.setattr(main, 'MINIMAX_BASE_URL', 'https://api.minimax.io/v1')
    monkeypatch.setattr(main, 'MINIMAX_MODEL', 'MiniMax-M3')
    called = []

    async def fake_minimax(tenant_name, body):
        called.append((tenant_name, body.provider))
        return ({'audience_summary': 'Broad local audience', 'audience_age_min': 18,
                 'audience_age_max': 65, 'audience_gender': 'all', 'audience_interests': [],
                 'placements': ['Google Search'], 'call_to_action': 'BOOK_NOW',
                 'asset_requirements': ['Verified service details'], 'creative_angles': ['Convenient booking'],
                 'missing_inputs': [], 'assumptions': [], 'confidence': 'medium',
                 'research_summary': 'Source-grounded draft.'}, [], 'minimax_official_sources')

    monkeypatch.setattr(main, 'research_campaign_minimax', fake_minimax)
    response = client.post(f'/api/workspaces/{tid}/agent/recommend-campaign', headers=hdr, json={
        'provider': 'google', 'objective': 'bookings', 'service': 'Massage', 'budget_aed': '500',
        'audience_location': 'Abu Dhabi, UAE', 'landing_url': '', 'brief': 'Booking campaign'})
    assert response.status_code == 200
    assert called and response.json()['evidence']['ai_provider'] == 'minimax'


def test_malformed_urls_and_precision_rejected(client):
    tid,hdr=session(client)
    body=draft();body['landing_url']='javascript:alert(1)'
    assert client.post(f'/api/workspaces/{tid}/campaigns',headers=hdr,json=body).status_code==422
    body=draft();body['budget_aed']='200.0001'
    assert client.post(f'/api/workspaces/{tid}/campaigns',headers=hdr,json=body).status_code==422
    body=draft();body['budget_aed']='-10'
    assert client.post(f'/api/workspaces/{tid}/campaigns',headers=hdr,json=body).status_code==422


def test_logout_revokes_session(client):
    tid,hdr=session(client)
    assert client.post('/api/logout',headers=hdr,json={}).status_code==200
    assert client.get(f'/api/workspaces/{tid}').status_code==401


def test_google_oauth_connects_and_encrypts_refresh_token(client,monkeypatch):
    tid,hdr=session(client)
    key=Fernet.generate_key().decode()
    monkeypatch.setattr(main,'PUBLIC_ORIGIN','https://spa-ads-agent.vercel.app')
    monkeypatch.setattr(main,'GOOGLE_CLIENT_ID','client-id')
    monkeypatch.setattr(main,'GOOGLE_CLIENT_SECRET','client-secret')
    monkeypatch.setattr(main,'GOOGLE_TOKEN_ENCRYPTION_KEY',key)
    assert client.post(f'/api/workspaces/{tid}/integrations/google/start',json={}).status_code==403
    start=client.post(f'/api/workspaces/{tid}/integrations/google/start',headers=hdr,json={})
    assert start.status_code==200
    query=parse_qs(urlparse(start.json()['authorization_url']).query)
    assert query['scope']==[main.GOOGLE_ADS_SCOPE]
    assert query['prompt']==['select_account consent']
    assert query['redirect_uri']==['https://spa-ads-agent.vercel.app/api/integrations/google/callback']

    class FakeResponse:
        def __init__(self,data,ok=True): self._data,self.is_success=data,ok
        def raise_for_status(self): return None
        def json(self): return self._data

    responses=iter([FakeResponse({'access_token':'access-token','refresh_token':'refresh-token'})])
    monkeypatch.setattr(main.httpx,'post',lambda *args,**kwargs: next(responses))
    callback=client.get('/api/integrations/google/callback',params={'code':'code','state':query['state'][0]},
                        follow_redirects=False)
    assert callback.status_code==303 and 'google=authorized' in callback.headers['location']
    workspace=client.get(f'/api/workspaces/{tid}').json()
    assert workspace['integrations']['google']['status']=='authorized'
    assert workspace['integrations']['google']['customer_id']==''
    with main.connect() as db:
        stored=main.qrow(db,"SELECT refresh_token_encrypted FROM provider_connections WHERE tenant_id=?",(tid,))
    assert 'refresh-token' not in stored['refresh_token_encrypted']
    assert Fernet(key.encode()).decrypt(stored['refresh_token_encrypted'].encode())==b'refresh-token'

    account={'customer_id':'111','login_customer_id':'222','account_name':'Tenant Ads',
             'currency_code':'AED','time_zone':'Asia/Dubai'}
    real_google_access_token=main.google_access_token
    monkeypatch.setattr(main,'google_access_token',lambda connection:'refreshed-access-token')
    monkeypatch.setattr(main,'google_accessible_accounts',lambda token:[account])
    listed=client.get(f'/api/workspaces/{tid}/integrations/google/accounts',headers=hdr)
    assert listed.status_code==200 and listed.json()['accounts']==[account]
    selected=client.post(f'/api/workspaces/{tid}/integrations/google/account',headers=hdr,
                         json={'customer_id':'111','login_customer_id':'222'})
    assert selected.status_code==200
    workspace=client.get(f'/api/workspaces/{tid}').json()
    assert workspace['integrations']['google']['status']=='connected'
    assert workspace['integrations']['google']['customer_id']=='111'
    monkeypatch.setattr(main,'google_access_token',real_google_access_token)

    assert client.post(f'/api/workspaces/{tid}/integrations/google/sync',json={}).status_code==403
    responses=iter([
        FakeResponse({'access_token':'refreshed-access-token'}),
        FakeResponse([{'results':[{'campaign':{'id':'123','name':'Massage Search','status':'ENABLED',
            'advertisingChannelType':'SEARCH'},'segments':{'date':'2026-10-16'},
            'metrics':{'impressions':'1000','clicks':'50',
            'costMicros':'2500000','conversions':3.5}}]}]),
        FakeResponse([{'results':[]}]),
    ])
    breakdown_results = {
        'ad_group_criterion.age_range.type': FakeResponse([{'results':[
            {'adGroupCriterion':{'ageRange':{'type':'AGE_RANGE_25_34'}},
             'metrics':{'impressions':'100','clicks':'12','costMicros':'6000000','conversions':1}},
            {'adGroupCriterion':{'ageRange':{'type':'AGE_RANGE_25_34'}},
             'metrics':{'impressions':'50','clicks':'3','costMicros':'1500000','conversions':0.5}}]}]),
        'ad_group_criterion.gender.type': FakeResponse([{'results':[]}]),
        'user_location_view.country_criterion_id': FakeResponse([{'results':[{'userLocationView':{'countryCriterionId':'2036'},
                                   'metrics':{'impressions':'100','clicks':'10'}}]}]),
        'geo_target_constant.id': FakeResponse([{'results':[{'geoTargetConstant':{'id':'2036','name':'Australia'}}]}]),
        'segments.device': FakeResponse([{'results':[{'segments':{'device':'MOBILE'},'metrics':{'clicks':'7'}}]}]),
        'segments.ad_network_type': FakeResponse([{'results':[{'segments':{'adNetworkType':'SEARCH'},'metrics':{'clicks':'4'}}]}]),
    }
    def report_post(*args, **kwargs):
        query = (kwargs.get('json') or {}).get('query', '')
        field = query.split(' ', 2)[1].rstrip(',') if query.startswith('SELECT ') else ''
        return breakdown_results[field] if field in breakdown_results else next(responses)
    monkeypatch.setattr(main.httpx, 'post', report_post)
    sync=client.post(f'/api/workspaces/{tid}/integrations/google/sync',headers=hdr,json={})
    assert sync.status_code==200
    assert sync.json()['totals']=={'impressions':1000,'clicks':50,'cost_aed':'2.50',
                                   'conversions':3.5,'ctr_percent':5.0}
    assert sync.json()['daily'][0]['date']=='2026-10-16'
    breakdown = sync.json()['audience_breakdowns']
    assert breakdown['age']['rows'][0] == {'key':'AGE_RANGE_25_34','label':'25–34',
        'impressions':150,'clicks':15,'conversions':1.5,'cost':'7.50','ctr_percent':10.0,'average_cpc':'0.50'}
    assert breakdown['location']['rows'][0]['label']=='Australia'
    assert breakdown['device']['rows'][0]['label']=='Mobile'
    assert breakdown['network']['rows'][0]['clicks']==4 and breakdown['gender']['status']=='empty'
    workspace=client.get(f'/api/workspaces/{tid}').json()
    assert workspace['live_metrics_available'] is True
    assert workspace['google_metrics']['campaigns'][0]['name']=='Massage Search'
    assert client.get(f'/api/workspaces/{tid}?include_heatmap=false').json()['heatmap'] is None
    monkeypatch.setattr(main, 'google_access_token', lambda connection: 'read-token')
    with monkeypatch.context() as patch:
        def fake_status(connection, token, path, payload, message):
            assert connection['customer_id'] == '111' and token == 'read-token'
            assert 'ad_group_ad.primary_status' in payload['query']
            return [{'results': [{'campaign': {'name': 'Massage Search'}, 'adGroupAd': {
                'ad': {'id': '55'}, 'status': 'ENABLED', 'primaryStatus': 'NOT_ELIGIBLE'}}]}]
        patch.setattr(main, 'google_post', fake_status)
        status = client.get(f'/api/workspaces/{tid}/integrations/google/ad-status')
        assert status.status_code == 200
        assert status.json()['ads'][0]['primary_status'] == 'NOT_ELIGIBLE'
        assert status.json()['ads'][0]['status'] == 'ENABLED'
    monkeypatch.setattr(main, 'google_access_token', real_google_access_token)
    monkeypatch.setattr(main.httpx, 'post', lambda *args, **kwargs: next(responses))

    calls=[]
    conversion_rows=[{'conversionAction':{'id':'11','name':'Spa Ads Agent — Completed Booking',
        'status':'ENABLED','type':'WEBPAGE','category':'BOOK_APPOINTMENT','primaryForGoal':True}},
        {'conversionAction':{'id':'12','name':'Spa Ads Agent — WhatsApp Click','status':'ENABLED',
        'type':'WEBPAGE','category':'MESSAGE_LEAD','primaryForGoal':True}},
        {'conversionAction':{'id':'13','name':'Spa Ads Agent — Phone Call','status':'ENABLED',
        'type':'WEBSITE_CALL','category':'PHONE_CALL_LEAD','primaryForGoal':True}}]
    responses=iter([
        FakeResponse({'access_token':'token'}), FakeResponse([{'results':[]}]),
        FakeResponse({'results':[{'resourceName':'customers/1/conversionActions/11'}]}),
        FakeResponse([{'results':conversion_rows}]),
        FakeResponse({'access_token':'token'}), FakeResponse({'results':[]}),
    ])
    def record_post(*args,**kwargs):
        calls.append((args,kwargs))
        return next(responses)
    monkeypatch.setattr(main.httpx,'post',record_post)
    setup=client.post(f'/api/workspaces/{tid}/integrations/google/conversions/setup',headers=hdr,json={})
    assert setup.status_code==200 and setup.json()['created']==3
    mutate=[x for x in calls if x[0][0].endswith('/conversionActions:mutate')][0]
    assert [op['create']['type'] for op in mutate[1]['json']['operations']]==[
        'WEBPAGE','WEBPAGE','WEBSITE_CALL']
    status=client.post(f'/api/workspaces/{tid}/integrations/google/campaigns/123/status',headers=hdr,
                       json={'status':'PAUSED'})
    assert status.status_code==200 and status.json()['status']=='PAUSED'
    campaign_mutate=[x for x in calls if x[0][0].endswith('/campaigns:mutate')][0]
    assert campaign_mutate[1]['json']['operations'][0]['updateMask']=='status'


def test_ad_account_cannot_be_connected_to_two_workspaces(client, monkeypatch):
    tenant_id,headers=session(client)
    other=client.post('/api/workspaces',headers=headers,json={'name':'Other Business'}).json()['id']
    monkeypatch.setattr(main,'GOOGLE_TOKEN_ENCRYPTION_KEY',Fernet.generate_key().decode())
    main.save_provider_connection(tenant_id,'google','first-token','111','First Business')
    main.save_provider_connection(other,'google','second-token','','Google Ads')
    account={'customer_id':'111','login_customer_id':'222','account_name':'First Business',
             'currency_code':'AED','time_zone':'Asia/Dubai'}
    monkeypatch.setattr(main,'google_access_token',lambda connection:'access-token')
    monkeypatch.setattr(main,'google_accessible_accounts',lambda token:[account])

    response=client.post(f'/api/workspaces/{other}/integrations/google/account',headers=headers,
                         json={'customer_id':'111','login_customer_id':'222'})

    assert response.status_code==409
    assert response.json()['detail']=='This external account is already connected to another workspace'
    with main.connect() as db:
        connection=main.qrow(db,"SELECT customer_id FROM provider_connections "
                                "WHERE tenant_id=? AND provider='google'",(other,))
        bindings=main.qrows(db,"SELECT tenant_id FROM provider_resource_bindings "
                                "WHERE provider='google' AND resource_id='111'")
    assert connection['customer_id']==''
    assert bindings==[{'tenant_id':tenant_id}]


def test_google_auto_sync_reuses_only_current_tenant_fresh_cache(client, monkeypatch):
    tenant_id, headers = session(client)
    other = client.post('/api/workspaces', headers=headers,
                        json={'name': 'Other Business'}).json()['id']
    monkeypatch.setattr(main, 'GOOGLE_TOKEN_ENCRYPTION_KEY', Fernet.generate_key().decode())
    main.save_provider_connection(tenant_id, 'google', 'first-token', '111', 'First Ads', 'AED', 'Asia/Dubai')
    main.save_provider_connection(other, 'google', 'second-token', '222', 'Other Ads', 'AED', 'Asia/Dubai')
    main.save_provider_connection(tenant_id, 'google_growth', 'growth-token', 'accounts/1', 'First Growth')
    first_ads = {'range': 'last_30_days', 'period': 'Last 30 days', 'synced_at': main.utcnow(),
                 'customer_id': '111', 'audience_breakdowns': {},
                 'totals': {'impressions': 111}, 'campaigns': [], 'daily': [], 'conversion_actions': []}
    other_ads = {**first_ads, 'customer_id': '222', 'totals': {'impressions': 999}}
    growth = {'synced_at': main.utcnow(), 'errors': [], 'locations': [],
              'business_accounts': [{'name': 'accounts/1', 'accountName': 'First Growth'}],
              'search_console_sites': [], 'analytics_properties': []}
    with main.connect() as db:
        for tid, provider, payload in ((tenant_id, 'google', first_ads),
                                       (other, 'google', other_ads),
                                       (tenant_id, 'google_growth', growth)):
            db.execute('INSERT INTO provider_snapshots(tenant_id,provider,payload,updated_at) VALUES(?,?,?,?)',
                       (tid, provider, json.dumps(payload), main.utcnow()))
    monkeypatch.setattr(main, 'google_access_token',
                        lambda connection: pytest.fail('fresh Google Ads cache should avoid an API call'))
    monkeypatch.setattr(main, 'google_growth_access_token',
                        lambda connection: pytest.fail('fresh Google Growth cache should avoid an API call'))

    ads = client.post(f'/api/workspaces/{tenant_id}/integrations/google/sync',
                      headers=headers, json={})
    google_growth = client.post(f'/api/workspaces/{tenant_id}/integrations/google-growth/sync',
                                headers=headers, json={})

    assert ads.status_code == 200 and ads.json()['totals']['impressions'] == 111
    assert google_growth.status_code == 200
    assert google_growth.json()['business_accounts'] == [
        {'name': 'accounts/1', 'accountName': 'First Growth'}]

    monkeypatch.setattr(main, 'google_access_token', lambda connection: 'access-token')
    monkeypatch.setattr(main, 'google_post', lambda *args, **kwargs: [])
    monkeypatch.setattr(main, 'google_conversion_actions', lambda *args: [])
    forced = client.post(f'/api/workspaces/{tenant_id}/integrations/google/sync?force=true',
                         headers=headers, json={})

    assert forced.status_code == 200
    assert forced.json()['totals']['impressions'] == 0


def test_all_external_resource_types_are_exclusive_to_one_workspace(client):
    tenant_id,headers=session(client)
    other=client.post('/api/workspaces',headers=headers,json={'name':'Other Business'}).json()['id']
    resources=[('meta','ad_account'),('tiktok','ad_account'),
               ('google_growth','analytics_property'),
               ('google_growth','search_console_site'),
               ('google_growth','business_account')]
    with main.connect() as db:
        for provider,resource_type in resources:
            resource_id=f'{provider}-{resource_type}'
            main.bind_provider_resource(db,tenant_id,provider,resource_type,resource_id)
            with pytest.raises(main.ProviderResourceConflict):
                main.bind_provider_resource(db,other,provider,resource_type,resource_id)


def test_approved_google_search_campaign_is_created_paused_with_assets_and_audience(client, monkeypatch):
    tid,hdr=session(client)
    body=draft();body.update({'provider':'google','name':'Be Relax Search','service':'Massage Abu Dhabi',
                              'budget_aed':'500.00'})
    cid=client.post(f'/api/workspaces/{tid}/campaigns',headers=hdr,json=body).json()['id']
    client.post(f'/api/workspaces/{tid}/campaigns/{cid}/submit',headers=hdr,json={})
    client.post(f'/api/workspaces/{tid}/settings',headers=hdr,
                json={'mode':'supervised','budget_limit_aed':'500'}).raise_for_status()
    client.post(f'/api/workspaces/{tid}/campaigns/{cid}/approve',headers=hdr,json={}).raise_for_status()
    with main.connect() as db:
        db.execute('''INSERT INTO provider_connections(
                      tenant_id,provider,refresh_token_encrypted,customer_id,login_customer_id,account_name,
                      currency_code,time_zone,status,connected_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
                   (tid,'google','encrypted','3021854998','4822753321','Be Relax','AED','Asia/Dubai',
                    'connected',main.utcnow(),main.utcnow()))
    monkeypatch.setattr(main,'google_access_token',lambda connection:'token')
    calls=[]
    def fake_google_post(connection, token, path, payload, error_message, timeout=30):
        calls.append((path,payload))
        if path=='googleAds:searchStream': return []
        if payload.get('validateOnly'): return {}
        return {'mutateOperationResponses':[{}, {'campaignResult': {
            'resourceName':'customers/3021854998/campaigns/987'}}]}
    monkeypatch.setattr(main,'google_post',fake_google_post)
    publish={'version':2,'daily_budget_aed':'70.00','duration_days':7,
             'bidding_strategy':'MAXIMIZE_CONVERSIONS','target_cpa_aed':'25.00',
             'search_partners':True,'content_network':False,
             'location_ids':['2784'],'excluded_location_ids':['2100'],
             'language_ids':['1000','1019'],
             'ad_schedules':[{'day_of_week':'MONDAY','start_hour':9,'start_minute':'ZERO',
                              'end_hour':18,'end_minute':'ZERO'}],
             'excluded_devices':['TABLET'],'excluded_age_ranges':['AGE_RANGE_18_24'],
             'excluded_genders':['UNDETERMINED'],
             'keywords':['massage abu dhabi','massage near me'],'keyword_match_type':'EXACT',
             'negative_keywords':['jobs'],'negative_keyword_match_type':'BROAD',
             'headlines':[{'text':'Be Relax Massage','pinned_field':'HEADLINE_1'},
                          {'text':'Massage in Abu Dhabi'},{'text':'Book Your Massage Today'}],
             'descriptions':[{'text':'Professional massage treatments in Abu Dhabi.',
                              'pinned_field':'DESCRIPTION_1'},
                             {'text':'Book your relaxing visit online today.'}],
             'path1':'massage','path2':'book','callouts':['Easy Online Booking'],
             'sitelinks':[{'text':'Book Now','final_url':'https://example.com/book',
                           'description1':'Reserve online','description2':'Choose your treatment'}],
             'structured_snippets':[{'header':'Service catalog',
                                     'values':['Massage','Facial','Hammam']}],
             'image_asset_ids':['456'],'audience_mode':'OBSERVATION',
             'audience_segments':[{'kind':'user_interest','id':'80408'},
                                  {'kind':'user_list','id':'123'}],
             'phone_number':'+971501234567','phone_country_code':'AE',
             'final_url':'https://example.com/book',
             'tracking_url_template':'https://tracker.example/?url={lpurl}',
             'final_url_suffix':'utm_source=google&utm_medium=cpc'}
    result=client.post(f'/api/workspaces/{tid}/campaigns/{cid}/publish/google-search',
                       headers=hdr,json=publish)
    assert result.status_code==200 and result.json()['status']=='PAUSED'
    mutate=[payload for path,payload in calls if path=='googleAds:mutate' and not payload['validateOnly']][0]
    operations=mutate['mutateOperations']
    campaign_create=operations[1]['campaignOperation']['create']
    assert campaign_create['status']=='PAUSED'
    assert campaign_create['maximizeConversions']=={'targetCpaMicros':'25000000'}
    assert campaign_create['networkSettings']['targetSearchNetwork'] is True
    assert campaign_create['trackingUrlTemplate'].endswith('{lpurl}')
    assert campaign_create['finalUrlSuffix']=='utm_source=google&utm_medium=cpc'
    assert any('adGroupAdOperation' in operation for operation in operations)
    assert any(operation.get('assetOperation',{}).get('create',{}).get('calloutAsset')
               for operation in operations)
    assert any(operation.get('assetOperation',{}).get('create',{}).get('callAsset')
               for operation in operations)
    assert any(operation.get('assetOperation',{}).get('create',{}).get('sitelinkAsset')
               for operation in operations)
    assert any(operation.get('assetOperation',{}).get('create',{}).get('structuredSnippetAsset')
               for operation in operations)
    assert any(operation.get('campaignAssetOperation',{}).get('create',{}).get('fieldType')=='AD_IMAGE'
               for operation in operations)
    ad_group=next(operation['adGroupOperation']['create'] for operation in operations
                  if 'adGroupOperation' in operation)
    assert ad_group['targetingSetting']['targetRestrictions'][0]['bidOnly'] is True
    criteria=[operation['campaignCriterionOperation']['create'] for operation in operations
              if 'campaignCriterionOperation' in operation]
    assert any(item.get('negative') and item.get('location') for item in criteria)
    assert any(item.get('adSchedule',{}).get('dayOfWeek')=='MONDAY' for item in criteria)
    assert any(item.get('device',{}).get('type')=='TABLET' and item.get('bidModifier')==0
               for item in criteria)
    keyword_criteria=[operation['adGroupCriterionOperation']['create'] for operation in operations
                      if 'adGroupCriterionOperation' in operation and
                      operation['adGroupCriterionOperation']['create'].get('keyword')]
    assert any(not item['negative'] and item['keyword']['matchType']=='EXACT'
               for item in keyword_criteria)
    assert any(item['negative'] and item['keyword']['text']=='jobs' for item in keyword_criteria)
    rsa=next(operation['adGroupAdOperation']['create']['ad']['responsiveSearchAd']
             for operation in operations if 'adGroupAdOperation' in operation)
    assert rsa['headlines'][0]['pinnedField']=='HEADLINE_1'
    assert rsa['descriptions'][0]['pinnedField']=='DESCRIPTION_1'
    assert rsa['path1']=='massage' and rsa['path2']=='book'
    call_count=len(calls)
    retry=client.post(f'/api/workspaces/{tid}/campaigns/{cid}/publish/google-search',
                      headers=hdr,json=publish)
    assert retry.status_code==200 and retry.json()['idempotent'] is True
    assert len(calls)==call_count
    saved=client.get(f'/api/workspaces/{tid}').json()['campaigns'][0]['publication']
    assert saved['status']=='created' and saved['remote_resource'].endswith('/987')


@pytest.mark.parametrize(('strategy', 'extra', 'expected_key'), [
    ('MAXIMIZE_CONVERSION_VALUE', {'target_roas': 3.0}, 'maximizeConversionValue'),
    ('MAXIMIZE_CLICKS', {'max_cpc_bid_aed': '5.00'}, 'targetSpend'),
    ('MANUAL_CPC', {'max_cpc_bid_aed': '5.00'}, 'manualCpc'),
    ('TARGET_IMPRESSION_SHARE', {'max_cpc_bid_aed': '5.00'}, 'targetImpressionShare'),
])
def test_google_search_supports_selectable_bidding_strategies(strategy, extra, expected_key):
    body = main.GoogleSearchPublishBody(
        daily_budget_aed='70.00', bidding_strategy=strategy,
        keywords=['massage'], headlines=['One', 'Two', 'Three'],
        descriptions=['First description', 'Second description'],
        final_url='https://example.com/book', **extra)
    operations = main.google_search_operations(
        '123', {'landing_url': 'https://example.com/book', 'service': 'Massage', 'name': 'Search'},
        body, 'Search campaign', 7000)
    campaign = operations[1]['campaignOperation']['create']

    assert expected_key in campaign
    if strategy == 'MANUAL_CPC':
        ad_group = next(item['adGroupOperation']['create'] for item in operations
                        if 'adGroupOperation' in item)
        assert ad_group['cpcBidMicros'] == '5000000'


def test_google_search_rejects_unsafe_targeting_and_manual_cpc_without_bid():
    common = {'daily_budget_aed': '70.00', 'keywords': ['massage'],
              'headlines': ['One', 'Two', 'Three'],
              'descriptions': ['First description', 'Second description'],
              'final_url': 'https://example.com/book'}
    campaign = {'landing_url': 'https://example.com/book', 'service': 'Massage', 'name': 'Search'}
    with pytest.raises(main.HTTPException, match='Manual CPC requires'):
        main.google_search_operations('123', campaign,
                                      main.GoogleSearchPublishBody(**common, bidding_strategy='MANUAL_CPC'),
                                      'Search campaign', 7000)
    with pytest.raises(main.HTTPException, match='both targeted and excluded'):
        main.google_search_operations(
            '123', campaign,
            main.GoogleSearchPublishBody(**common, location_ids=['2784'],
                                         excluded_location_ids=['2784']),
            'Search campaign', 7000)


def test_google_post_parses_stream_error_list(monkeypatch):
    response=main.httpx.Response(
        403,
        request=main.httpx.Request('POST','https://googleads.googleapis.com/v26/test'),
        json=[{'error':{'message':'Developer token is not approved'}}],
    )
    monkeypatch.setattr(main.httpx,'post',lambda *args,**kwargs: response)
    with pytest.raises(main.HTTPException) as exc:
        main.google_post({'customer_id':'123','login_customer_id':'123'},'token',
                         'googleAds:searchStream',{},'Account lookup failed')
    assert exc.value.status_code==502
    assert 'Developer token is not approved' in exc.value.detail


def test_google_publish_requires_approved_budget(client, monkeypatch):
    tid,hdr=session(client)
    body=draft();body['provider']='google'
    cid=client.post(f'/api/workspaces/{tid}/campaigns',headers=hdr,json=body).json()['id']
    payload={'daily_budget_aed':'70','keywords':['massage'],'headlines':['One','Two','Three'],
             'descriptions':['First description','Second description']}
    response=client.post(f'/api/workspaces/{tid}/campaigns/{cid}/publish/google-search',
                         headers=hdr,json=payload)
    assert response.status_code==409 and 'Approve' in response.json()['detail']


def test_meta_and_tiktok_campaign_requirements_are_persisted(client):
    tid,hdr=session(client)
    meta=draft()
    created=client.post(f'/api/workspaces/{tid}/campaigns',headers=hdr,json=meta)
    assert created.status_code==200
    workspace=client.get(f'/api/workspaces/{tid}').json()
    assert workspace['campaigns'][0]['spec']['audience_location']=='Abu Dhabi, UAE'
    assert workspace['campaigns'][0]['spec']['image_urls']==['https://cdn.example.com/massage.jpg']
    tiktok=draft();tiktok.update({'provider':'tiktok','image_urls':'','video_urls':''})
    cid=client.post(f'/api/workspaces/{tid}/campaigns',headers=hdr,json=tiktok).json()['id']
    missing=client.post(f'/api/workspaces/{tid}/campaigns/{cid}/submit',headers=hdr,json={})
    assert missing.status_code==422 and 'video asset' in missing.json()['detail']


def test_google_analytics_supports_all_requested_ranges(client, monkeypatch):
    tid,hdr=session(client)
    connection={'customer_id':'3021854998','login_customer_id':'4822753321','currency_code':'AED',
                'time_zone':'Asia/Dubai'}
    monkeypatch.setattr(main,'google_connection',lambda tenant_id:connection)
    monkeypatch.setattr(main,'google_access_token',lambda value:'token')
    queries=[]
    def fake_post(connection, token, path, payload, error_message, timeout=30):
        queries.append(payload['query'])
        return []
    monkeypatch.setattr(main,'google_post',fake_post)
    monkeypatch.setattr(main,'google_conversion_actions',lambda connection,token:[])
    labels={'yesterday':'Yesterday','this_week':'This week','last_week':'Last week',
            'last_30_days':'Last 30 days'}
    for key,label in labels.items():
        response=client.post(f'/api/workspaces/{tid}/integrations/google/sync?range={key}',headers=hdr,json={})
        assert response.status_code==200 and response.json()['period']==label
        assert 'segments.date BETWEEN' in queries[-1]


def test_google_growth_requests_and_loads_tenant_ga4(client, monkeypatch):
    tid,headers=session(client)
    monkeypatch.setattr(main,'GOOGLE_GROWTH_CLIENT_ID','client-id')
    monkeypatch.setattr(main,'GOOGLE_GROWTH_CLIENT_SECRET','client-secret')
    monkeypatch.setattr(main,'GOOGLE_TOKEN_ENCRYPTION_KEY',Fernet.generate_key().decode())
    monkeypatch.setattr(main,'PUBLIC_ORIGIN','https://ads-wise.com')
    start=client.post(f'/api/workspaces/{tid}/integrations/google-growth/start',headers=headers,json={})
    scopes=parse_qs(urlparse(start.json()['authorization_url']).query)['scope'][0]
    assert 'analytics.readonly' in scopes

    class Response:
        def __init__(self,payload): self.payload=payload
        def raise_for_status(self): return None
        def json(self): return self.payload

    def fake_get(url,**kwargs):
        if 'mybusinessaccountmanagement' in url: return Response({'accounts':[]})
        if 'searchconsole' in url: return Response({'siteEntry':[]})
        return Response({'accountSummaries':[{'displayName':'Tenant account','propertySummaries':[
            {'property':'properties/123','displayName':'Tenant website'}]}]})

    reports=[]
    def fake_post(url,**kwargs):
        reports.append(kwargs['json'])
        if 'dimensions' not in kwargs['json']:
            return Response({'rows':[{'metricValues':[{'value':'120'},{'value':'45'},
                                                       {'value':'180'},{'value':'900'}]}]})
        return Response({'rows':[{'dimensionValues':[{'value':'/book'}],
                                  'metricValues':[{'value':'80'},{'value':'60'}]}]})

    monkeypatch.setattr(main.httpx,'get',fake_get)
    monkeypatch.setattr(main.httpx,'post',fake_post)
    snapshot=main.google_growth_data('token',analytics_property='properties/123')
    assert snapshot['google_analytics']['property']=='properties/123'
    assert snapshot['google_analytics']['totals']['sessions']==180
    assert snapshot['google_analytics']['top_pages'][0]['page']=='/book'
    assert len(reports)==2


def test_google_growth_keeps_selected_search_console_property(monkeypatch):
    class Response:
        def __init__(self,payload): self.payload=payload
        def raise_for_status(self): return None
        def json(self): return self.payload

    def fake_get(url,**kwargs):
        if 'mybusinessaccountmanagement' in url: return Response({'accounts':[]})
        if 'searchconsole' in url:
            return Response({'siteEntry':[{'siteUrl':'https://first.example/'},
                                          {'siteUrl':'https://tenant.example/'}]})
        return Response({'accountSummaries':[]})

    requests=[]
    def fake_post(url,**kwargs):
        assert 'https%3A%2F%2Ftenant.example%2F' in url
        requests.append(kwargs['json'])
        dimensions=kwargs['json'].get('dimensions')
        if not dimensions:
            return Response({'rows':[{'clicks':12,'impressions':240,'ctr':.05,'position':7.25}]})
        name='tenant search' if dimensions==['query'] else 'https://tenant.example/page'
        return Response({'rows':[{'keys':[name],'clicks':7,'impressions':90}]})

    monkeypatch.setattr(main.httpx,'get',fake_get)
    monkeypatch.setattr(main.httpx,'post',fake_post)
    snapshot=main.google_growth_data('token',search_console_site='https://tenant.example/')
    assert snapshot['search_console']['site_url']=='https://tenant.example/'
    assert snapshot['search_console']['totals']=={
        'clicks':12.0,'impressions':240.0,'ctr_percent':5.0,'position':7.25}
    assert snapshot['search_console']['top_queries'][0]['name']=='tenant search'
    assert snapshot['search_console']['top_pages'][0]['name']=='https://tenant.example/page'
    assert [request.get('dimensions') for request in requests]==[None,['query'],['page']]


def test_google_growth_does_not_default_to_another_profile(monkeypatch):
    class Response:
        def __init__(self, payload): self.payload = payload
        def raise_for_status(self): return None
        def json(self): return self.payload

    def fake_get(url, **kwargs):
        if 'mybusinessaccountmanagement' in url:
            return Response({'accounts': [{'name': 'accounts/1', 'accountName': 'Another business'}]})
        if 'searchconsole' in url:
            return Response({'siteEntry': [{'siteUrl': 'https://another.example/'}]})
        return Response({'accountSummaries': [{'propertySummaries': [
            {'property': 'properties/999', 'displayName': 'Another website'}]}]})

    monkeypatch.setattr(main.httpx, 'get', fake_get)
    monkeypatch.setattr(main.httpx, 'post', lambda *args, **kwargs: pytest.fail('No profile report should run'))
    snapshot = main.google_growth_data('token')
    assert snapshot['locations'] == []
    assert snapshot['search_console'] is None
    assert snapshot['google_analytics'] is None


def test_workspace_growth_snapshot_exposes_only_assigned_profiles():
    snapshot = {
        'business_accounts': [{'name': 'accounts/1'}, {'name': 'accounts/2'}],
        'locations': [{'name': 'locations/1'}],
        'search_console_sites': [{'siteUrl': 'https://one.example/'},
                                 {'siteUrl': 'https://two.example/'}],
        'search_console': {'site_url': 'https://two.example/'},
        'analytics_properties': [{'property': 'properties/1'}, {'property': 'properties/2'}],
        'google_analytics': {'property': 'properties/2'}
    }
    public = main.workspace_growth_snapshot(snapshot, {'customer_id': 'accounts/2'})
    assert public['business_accounts'] == [{'name': 'accounts/2'}]
    assert public['search_console_sites'] == [{'siteUrl': 'https://two.example/'}]
    assert public['analytics_properties'] == [{'property': 'properties/2'}]
    assert len(snapshot['business_accounts']) == 2
