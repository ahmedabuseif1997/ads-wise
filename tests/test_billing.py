"""Stripe billing: plans, checkout, portal, verified webhooks, idempotency, tenant isolation, enforcement.

Every Stripe API call is served by FakeStripe; webhook signatures use the real SDK verification.
"""
import hashlib
import hmac
import json
import os
import secrets
import time

os.environ.setdefault('ADMIN_EMAIL', 'owner@example.com')
os.environ.setdefault('ADMIN_PASSWORD', 'really-long-integration-password-123')
os.environ.setdefault('COOKIE_SECURE', 'false')

import pytest
from fastapi.testclient import TestClient
from app import main, billing

WHSEC = 'whsec_test_' + 'a' * 32
PASSWORD = 'member-password-long-123'


def price(pid, lookup_key, *, active=True, recurring=True, amount=9900, tax_behavior='exclusive',
          product_active=True, name='Growth'):
    return {'id': pid, 'object': 'price', 'active': active, 'lookup_key': lookup_key, 'currency': 'aed',
            'unit_amount': amount, 'tax_behavior': tax_behavior,
            'recurring': {'interval': 'month', 'interval_count': 1} if recurring else None,
            'product': {'id': 'prod_' + pid, 'name': name, 'active': product_active, 'description': ''}}


class Namespace:
    def __init__(self, **methods):
        self.__dict__.update(methods)


class FakeStripe:
    def __init__(self):
        self.calls = []
        self.prices = [price('price_growth_m', 'adwise_growth_monthly'),
                       price('price_other', 'otherapp_plan'),
                       price('price_off', 'adwise_old', active=False),
                       price('price_once', 'adwise_setup_fee', recurring=False)]
        self.subscriptions = {}
        self.invoice_payments = {}
        self.fail_retrieve = False
        self.customers = 0
        self.v1 = Namespace(
            prices=Namespace(list=self._prices_list),
            customers=Namespace(create=self._customer_create),
            checkout=Namespace(sessions=Namespace(create=self._session_create)),
            billing_portal=Namespace(sessions=Namespace(create=self._portal_create)),
            subscriptions=Namespace(retrieve=self._sub_retrieve),
            invoice_payments=Namespace(list=self._invoice_payments_list),
            invoices=Namespace(retrieve=lambda iid: {'id': iid}),
        )

    def construct_event(self, payload, sig_header, secret):
        import stripe
        return stripe.StripeClient('rk_test_fake').construct_event(payload, sig_header, secret)

    def _prices_list(self, params=None):
        self.calls.append(('prices.list', params))
        return {'object': 'list', 'data': [p for p in self.prices if p['active'] or not params.get('active')],
                'has_more': False}

    def _customer_create(self, params=None, options=None):
        self.calls.append(('customers.create', params, options))
        self.customers += 1
        return {'id': f'cus_{self.customers}', 'livemode': False}

    def _session_create(self, params=None):
        self.calls.append(('checkout.sessions.create', params))
        return {'id': 'cs_test_1', 'url': 'https://checkout.stripe.com/c/pay/cs_test_1'}

    def _portal_create(self, params=None):
        self.calls.append(('billing_portal.sessions.create', params))
        return {'id': 'bps_1', 'url': 'https://billing.stripe.com/p/session/bps_1'}

    def _sub_retrieve(self, sub_id, params=None):
        self.calls.append(('subscriptions.retrieve', sub_id))
        if self.fail_retrieve:
            raise RuntimeError('temporary outage')
        return self.subscriptions[sub_id]

    def _invoice_payments_list(self, params=None):
        self.calls.append(('invoice_payments.list', params))
        pi = params['payment']['payment_intent']
        return {'object': 'list', 'data': self.invoice_payments.get(pi, [])}


def subscription(sub_id, customer, status='active', lookup_key='adwise_growth_monthly', metadata=None):
    return {'id': sub_id, 'object': 'subscription', 'customer': customer, 'status': status, 'livemode': False,
            'cancel_at_period_end': False, 'metadata': metadata or {},
            'items': {'data': [{'current_period_end': 1893456000,
                                'price': {'id': 'price_growth_m', 'lookup_key': lookup_key,
                                          'product': {'id': 'prod_growth', 'name': 'Growth'}}}]}}


def signed(payload: dict, secret=WHSEC):
    body = json.dumps(payload)
    ts = int(time.time())
    sig = hmac.new(secret.encode(), f'{ts}.{body}'.encode(), hashlib.sha256).hexdigest()
    return body, {'Stripe-Signature': f't={ts},v1={sig}', 'Content-Type': 'application/json'}


def event(kind, obj, eid=None):
    return {'id': eid or 'evt_' + secrets.token_hex(6), 'object': 'event', 'type': kind, 'livemode': False,
            'data': {'object': obj}}


@pytest.fixture
def fake(monkeypatch):
    f = FakeStripe()
    monkeypatch.setattr(billing, '_client', lambda: f)
    monkeypatch.setattr(billing, 'STRIPE_SECRET_KEY', 'rk_test_fake')
    monkeypatch.setattr(billing, 'STRIPE_WEBHOOK_SECRET', WHSEC)
    monkeypatch.setattr(billing, 'BILLING_ENFORCEMENT', False)
    billing._plans_cache.update(at=0.0, plans=[])
    return f


@pytest.fixture
def client(tmp_path, monkeypatch, fake):
    monkeypatch.setattr(main, 'DB_PATH', tmp_path / 'adsagent.db')
    monkeypatch.setattr(main, 'PUBLIC_ORIGIN', 'https://ads-wise.example')
    main._LOGIN_ATTEMPTS.clear()
    main.init_db()
    with TestClient(main.app) as c:
        yield c


def workspace(members, name='Calm Spa'):
    tid = secrets.token_hex(12)
    with main.connect() as db:
        db.execute('INSERT INTO tenants VALUES(?,?,?)', (tid, name, main.utcnow()))
        db.execute('INSERT INTO tenant_settings(tenant_id) VALUES(?)', (tid,))
        for email, role in members:
            user = main.qrow(db, 'SELECT id FROM users WHERE email=?', (email,))
            uid = user['id'] if user else secrets.token_hex(12)
            if not user:
                db.execute('INSERT INTO users VALUES(?,?,?,?)', (uid, email, main.hash_password(PASSWORD), main.utcnow()))
            db.execute('INSERT INTO memberships VALUES(?,?,?)', (uid, tid, role))
    return tid


def sign_in(client, email):
    client.post('/api/logout', json={})
    assert client.post('/api/login', json={'email': email, 'password': PASSWORD}).status_code == 200
    return {'X-CSRF-Token': client.get('/api/bootstrap').json()['csrf']}


def test_plans_only_lists_active_recurring_prefixed_prices(client, fake):
    tid = workspace([('spa@example.com', 'owner')])
    sign_in(client, 'spa@example.com')
    plans = client.get('/api/billing/plans').json()
    assert plans['configured'] is True
    assert [p['lookup_key'] for p in plans['plans']] == ['adwise_growth_monthly']
    assert plans['plans'][0]['tax_behavior'] == 'exclusive'
    assert client.get(f'/api/workspaces/{tid}/billing').json()['status'] == 'none'


def test_unconfigured_billing_reports_disabled(client, monkeypatch):
    monkeypatch.setattr(billing, 'STRIPE_SECRET_KEY', '')
    tid = workspace([('spa@example.com', 'owner')])
    h = sign_in(client, 'spa@example.com')
    assert client.get('/api/billing/plans').json() == {'configured': False, 'plans': []}
    assert client.get(f'/api/workspaces/{tid}/billing').json()['configured'] is False
    assert client.post(f'/api/workspaces/{tid}/billing/checkout', json={'lookup_key': 'x'}, headers=h).status_code == 503


def test_checkout_is_owner_only_csrf_protected_and_uses_dynamic_methods_and_tax(client, fake):
    tid = workspace([('spa@example.com', 'owner'), ('mgr@example.com', 'manager')])
    h = sign_in(client, 'mgr@example.com')
    assert client.post(f'/api/workspaces/{tid}/billing/checkout', json={'lookup_key': 'adwise_growth_monthly'},
                       headers=h).status_code == 403
    h = sign_in(client, 'spa@example.com')
    assert client.post(f'/api/workspaces/{tid}/billing/checkout',
                       json={'lookup_key': 'adwise_growth_monthly'}).status_code == 403  # no CSRF
    assert client.post(f'/api/workspaces/{tid}/billing/checkout', json={'lookup_key': 'otherapp_plan'},
                       headers=h).status_code == 404
    r = client.post(f'/api/workspaces/{tid}/billing/checkout', json={'lookup_key': 'adwise_growth_monthly'}, headers=h)
    assert r.status_code == 200 and r.json()['url'].startswith('https://checkout.stripe.com/')
    params = next(c[1] for c in fake.calls if c[0] == 'checkout.sessions.create')
    assert 'payment_method_types' not in params
    assert params['mode'] == 'subscription' and params['customer'] == 'cus_1'
    assert params['automatic_tax'] == {'enabled': True}
    assert params['tax_id_collection'] == {'enabled': True}
    assert params['line_items'] == [{'price': 'price_growth_m', 'quantity': 1}]
    assert params['integration_identifier'].startswith('adwise-')
    assert params['success_url'].startswith('https://ads-wise.example/app?tenant=')
    customer_call = next(c for c in fake.calls if c[0] == 'customers.create')
    assert customer_call[1]['metadata'] == {'tenant_id': tid}
    assert customer_call[2] == {'idempotency_key': f'adwise-customer-{tid}'}
    # Second checkout reuses the customer.
    client.post(f'/api/workspaces/{tid}/billing/checkout', json={'lookup_key': 'adwise_growth_monthly'}, headers=h)
    assert fake.customers == 1


def test_other_tenants_cannot_start_checkout_or_portal(client, fake):
    tid = workspace([('spa@example.com', 'owner')])
    workspace([('rival@example.com', 'owner')], name='Rival Spa')
    h = sign_in(client, 'rival@example.com')
    assert client.post(f'/api/workspaces/{tid}/billing/checkout', json={'lookup_key': 'adwise_growth_monthly'},
                       headers=h).status_code == 404
    assert client.post(f'/api/workspaces/{tid}/billing/portal', json={}, headers=h).status_code == 404
    assert client.get(f'/api/workspaces/{tid}/billing').status_code == 404


def test_webhook_rejects_bad_signature(client, fake):
    body, headers = signed(event('customer.subscription.updated', subscription('sub_1', 'cus_1')), secret='whsec_wrong')
    assert client.post('/api/stripe/webhook', content=body, headers=headers).status_code == 400
    assert client.post('/api/stripe/webhook', content=body,
                       headers={'Content-Type': 'application/json'}).status_code == 400


def test_webhook_syncs_subscription_from_api_and_is_idempotent(client, fake):
    tid = workspace([('spa@example.com', 'owner')])
    h = sign_in(client, 'spa@example.com')
    client.post(f'/api/workspaces/{tid}/billing/checkout', json={'lookup_key': 'adwise_growth_monthly'}, headers=h)
    fake.subscriptions['sub_1'] = subscription('sub_1', 'cus_1', status='active')
    # Event payload is stale ('incomplete'); handler must trust the re-fetched object.
    evt = event('customer.subscription.updated', subscription('sub_1', 'cus_1', status='incomplete'), eid='evt_1')
    body, headers = signed(evt)
    assert client.post('/api/stripe/webhook', content=body, headers=headers).json() == {'received': True}
    state = client.get(f'/api/workspaces/{tid}/billing').json()
    assert state['status'] == 'active' and state['entitled'] is True and state['can_manage'] is True
    assert state['plan']['lookup_key'] == 'adwise_growth_monthly'
    assert state['current_period_end'].startswith('2030-01-01')
    body, headers = signed(evt)
    assert client.post('/api/stripe/webhook', content=body, headers=headers).json()['duplicate'] is True
    # Open subscription blocks a second checkout.
    assert client.post(f'/api/workspaces/{tid}/billing/checkout', json={'lookup_key': 'adwise_growth_monthly'},
                       headers=h).status_code == 409
    portal = client.post(f'/api/workspaces/{tid}/billing/portal', json={}, headers=h)
    assert portal.status_code == 200
    assert next(c[1] for c in fake.calls if c[0] == 'billing_portal.sessions.create')['customer'] == 'cus_1'


def test_checkout_completed_and_invoice_events_resolve_through_subscription(client, fake):
    tid = workspace([('spa@example.com', 'owner')])
    h = sign_in(client, 'spa@example.com')
    client.post(f'/api/workspaces/{tid}/billing/checkout', json={'lookup_key': 'adwise_growth_monthly'}, headers=h)
    fake.subscriptions['sub_9'] = subscription('sub_9', 'cus_1', status='incomplete')
    body, headers = signed(event('checkout.session.completed', {'id': 'cs_1', 'mode': 'subscription',
                                                                'payment_status': 'unpaid', 'subscription': 'sub_9'}))
    client.post('/api/stripe/webhook', content=body, headers=headers)
    assert client.get(f'/api/workspaces/{tid}/billing').json()['entitled'] is False
    fake.subscriptions['sub_9'] = subscription('sub_9', 'cus_1', status='past_due')
    body, headers = signed(event('invoice.payment_failed', {
        'id': 'in_1', 'amount_due': 9900, 'currency': 'aed',
        'parent': {'type': 'subscription_details', 'subscription_details': {'subscription': 'sub_9'}}}))
    client.post('/api/stripe/webhook', content=body, headers=headers)
    assert client.get(f'/api/workspaces/{tid}/billing').json()['status'] == 'past_due'
    with main.connect() as db:
        assert main.qrow(db, "SELECT action FROM audit_log WHERE tenant_id=? AND action='billing.payment_failed'",
                         (tid,))


def test_risk_events_resolve_subscription_via_invoice_payments_and_audit(client, fake):
    tid = workspace([('spa@example.com', 'owner')])
    h = sign_in(client, 'spa@example.com')
    client.post(f'/api/workspaces/{tid}/billing/checkout', json={'lookup_key': 'adwise_growth_monthly'}, headers=h)
    fake.subscriptions['sub_1'] = subscription('sub_1', 'cus_1')
    fake.invoice_payments['pi_1'] = [{'invoice': {'id': 'in_1', 'parent': {
        'subscription_details': {'subscription': 'sub_1'}}}}]
    body, headers = signed(event('charge.dispute.created', {'id': 'dp_1', 'payment_intent': 'pi_1', 'amount': 9900,
                                                            'currency': 'aed', 'reason': 'fraudulent'}))
    assert client.post('/api/stripe/webhook', content=body, headers=headers).status_code == 200
    with main.connect() as db:
        row = main.qrow(db, "SELECT detail FROM audit_log WHERE tenant_id=? AND action='billing.charge.dispute.created'",
                        (tid,))
    assert json.loads(row['detail'])['subscription'] == 'sub_1'


def test_unknown_events_are_ignored_and_failures_are_retried(client, fake):
    body, headers = signed(event('product.created', {'id': 'prod_1'}))
    assert client.post('/api/stripe/webhook', content=body, headers=headers).json()['ignored'] is True
    tid = workspace([('spa@example.com', 'owner')])
    h = sign_in(client, 'spa@example.com')
    client.post(f'/api/workspaces/{tid}/billing/checkout', json={'lookup_key': 'adwise_growth_monthly'}, headers=h)
    fake.subscriptions['sub_1'] = subscription('sub_1', 'cus_1')
    fake.fail_retrieve = True
    evt = event('customer.subscription.created', {'id': 'sub_1'}, eid='evt_retry')
    body, headers = signed(evt)
    assert client.post('/api/stripe/webhook', content=body, headers=headers).status_code == 500
    fake.fail_retrieve = False
    body, headers = signed(evt)
    assert client.post('/api/stripe/webhook', content=body, headers=headers).json() == {'received': True}
    assert client.get(f'/api/workspaces/{tid}/billing').json()['status'] == 'active'


def test_metadata_fallback_requires_existing_unmapped_tenant(client, fake):
    tid = workspace([('spa@example.com', 'owner')])
    fake.subscriptions['sub_x'] = subscription('sub_x', 'cus_ext', metadata={'tenant_id': tid})
    fake.subscriptions['sub_y'] = subscription('sub_y', 'cus_bad', metadata={'tenant_id': 'missing'})
    for sid in ('sub_x', 'sub_y'):
        body, headers = signed(event('customer.subscription.created', {'id': sid}))
        assert client.post('/api/stripe/webhook', content=body, headers=headers).status_code == 200
    with main.connect() as db:
        assert main.qrow(db, 'SELECT tenant_id FROM billing_customers WHERE stripe_customer_id=?', ('cus_ext',))['tenant_id'] == tid
        assert not main.qrow(db, 'SELECT 1 AS x FROM billing_subscriptions WHERE stripe_subscription_id=?', ('sub_y',))


def test_enforcement_blocks_writes_until_subscribed_but_allows_billing(client, fake, monkeypatch):
    monkeypatch.setattr(billing, 'BILLING_ENFORCEMENT', True)
    tid = workspace([('spa@example.com', 'owner')])
    h = sign_in(client, 'spa@example.com')
    invite = {'email': 'new@example.com', 'role': 'viewer'}
    assert client.post(f'/api/workspaces/{tid}/invitations', json=invite, headers=h).status_code == 402
    assert client.post(f'/api/workspaces/{tid}/billing/checkout', json={'lookup_key': 'adwise_growth_monthly'},
                       headers=h).status_code == 200
    fake.subscriptions['sub_1'] = subscription('sub_1', 'cus_1', status='trialing')
    body, headers = signed(event('customer.subscription.created', {'id': 'sub_1'}))
    client.post('/api/stripe/webhook', content=body, headers=headers)
    assert client.post(f'/api/workspaces/{tid}/invitations', json=invite, headers=h).status_code == 200
