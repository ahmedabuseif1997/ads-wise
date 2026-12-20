"""Stripe billing for Adwise workspaces (one Stripe Customer per tenant).

Design record: docs/stripe-integration-plan.md.
- Catalog is read from Stripe: active recurring Prices whose lookup_key starts with STRIPE_PLAN_PREFIX.
- Checkout Sessions (mode=subscription) + Customer Portal; no payment_method_types (dynamic methods).
- Subscription state is written only from verified webhooks, always re-fetched from the API.
"""
import json
import os
import threading
import time
from datetime import datetime, timezone

import stripe
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app import main as core

STRIPE_SECRET_KEY = os.getenv('STRIPE_SECRET_KEY', '').strip()
STRIPE_WEBHOOK_SECRET = os.getenv('STRIPE_WEBHOOK_SECRET', '').strip()
STRIPE_PLAN_PREFIX = os.getenv('STRIPE_PLAN_PREFIX', 'adwise_').strip()
STRIPE_AUTOMATIC_TAX = os.getenv('STRIPE_AUTOMATIC_TAX', 'true').strip().lower() == 'true'
STRIPE_TRIAL_DAYS = int(os.getenv('STRIPE_TRIAL_DAYS', '0') or 0)
STRIPE_PORTAL_CONFIGURATION_ID = os.getenv('STRIPE_PORTAL_CONFIGURATION_ID', '').strip()
BILLING_ENFORCEMENT = os.getenv('BILLING_ENFORCEMENT', 'false').strip().lower() == 'true'

# Fixed label (8-letter random suffix) so Dashboard analytics group this flow across deploys.
INTEGRATION_IDENTIFIER = 'adwise-workspace-subscription-qmvtrkze'
ENTITLED_STATUSES = {'active', 'trialing'}
OPEN_STATUSES = {'active', 'trialing', 'past_due', 'unpaid', 'incomplete', 'paused'}
HANDLED_EVENTS = {
    'checkout.session.completed', 'checkout.session.async_payment_succeeded',
    'checkout.session.async_payment_failed', 'customer.subscription.created',
    'customer.subscription.updated', 'customer.subscription.deleted', 'customer.subscription.paused',
    'customer.subscription.resumed', 'invoice.paid', 'invoice.payment_failed',
    'charge.dispute.created', 'charge.refunded', 'radar.early_fraud_warning.created',
}
RISK_EVENTS = {'charge.dispute.created', 'charge.refunded', 'radar.early_fraud_warning.created'}
PLANS_TTL_SECONDS = 300

_plans_cache: dict = {'at': 0.0, 'plans': []}
_plans_lock = threading.Lock()

router = APIRouter()


class CheckoutBody(BaseModel):
    lookup_key: str = Field(min_length=1, max_length=200)


def configured() -> bool:
    return bool(STRIPE_SECRET_KEY)


def _require_configured():
    if not configured():
        raise HTTPException(503, 'Billing is not configured')


def _client() -> stripe.StripeClient:
    _require_configured()
    return stripe.StripeClient(STRIPE_SECRET_KEY)


def _d(obj) -> dict:
    """StripeObject -> plain dict (recursive). Plain dicts pass through."""
    if obj is None:
        return {}
    return obj.to_dict() if hasattr(obj, 'to_dict') else dict(obj)


def _id(value) -> str:
    if isinstance(value, dict):
        return value.get('id') or ''
    return value or ''


def _iso(ts) -> str | None:
    return datetime.fromtimestamp(int(ts), timezone.utc).isoformat(timespec='seconds') if ts else None


def init_tables(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS billing_customers(
      tenant_id TEXT PRIMARY KEY, stripe_customer_id TEXT NOT NULL UNIQUE, livemode INTEGER NOT NULL DEFAULT 0,
      created_at TEXT NOT NULL,
      FOREIGN KEY(tenant_id) REFERENCES tenants(id));
    CREATE TABLE IF NOT EXISTS billing_subscriptions(
      stripe_subscription_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, stripe_customer_id TEXT NOT NULL,
      status TEXT NOT NULL, price_id TEXT NOT NULL DEFAULT '', lookup_key TEXT NOT NULL DEFAULT '',
      product_id TEXT NOT NULL DEFAULT '', product_name TEXT NOT NULL DEFAULT '',
      current_period_end TEXT, cancel_at_period_end INTEGER NOT NULL DEFAULT 0,
      livemode INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL,
      FOREIGN KEY(tenant_id) REFERENCES tenants(id));
    CREATE INDEX IF NOT EXISTS billing_subscriptions_tenant ON billing_subscriptions(tenant_id,updated_at DESC);
    CREATE TABLE IF NOT EXISTS stripe_webhook_events(
      event_id TEXT PRIMARY KEY, type TEXT NOT NULL, livemode INTEGER NOT NULL DEFAULT 0,
      status TEXT NOT NULL DEFAULT 'received', attempts INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '',
      received_at TEXT NOT NULL, processed_at TEXT)
    ''')


# ---------- catalog ----------

def _price_to_plan(price: dict) -> dict | None:
    product = price.get('product') if isinstance(price.get('product'), dict) else {}
    recurring = price.get('recurring') or {}
    lookup_key = price.get('lookup_key') or ''
    if not (price.get('active') and recurring and lookup_key.startswith(STRIPE_PLAN_PREFIX)):
        return None
    if product and not product.get('active', True):
        return None
    return {'lookup_key': lookup_key, 'price_id': price['id'], 'product_id': _id(price.get('product')),
            'name': product.get('name') or lookup_key, 'description': product.get('description') or '',
            'currency': price.get('currency', ''), 'unit_amount': price.get('unit_amount'),
            'interval': recurring.get('interval', ''), 'interval_count': recurring.get('interval_count', 1),
            'tax_behavior': price.get('tax_behavior') or 'unspecified'}


def list_plans(force: bool = False) -> list[dict]:
    with _plans_lock:
        if not force and time.monotonic() - _plans_cache['at'] < PLANS_TTL_SECONDS:
            return _plans_cache['plans']
    plans = []
    starting_after = None
    client = _client()
    for _ in range(10):  # at most 1,000 prices
        params = {'active': True, 'type': 'recurring', 'limit': 100, 'expand': ['data.product']}
        if starting_after:
            params['starting_after'] = starting_after
        page = _d(client.v1.prices.list(params=params))
        for price in page.get('data', []):
            plan = _price_to_plan(price)
            if plan:
                plans.append(plan)
        if not page.get('has_more') or not page.get('data'):
            break
        starting_after = page['data'][-1]['id']
    plans.sort(key=lambda p: (p['name'], p['interval'], p['unit_amount'] or 0))
    with _plans_lock:
        _plans_cache.update(at=time.monotonic(), plans=plans)
    return plans


# ---------- local state ----------

def tenant_subscription(db, tenant_id: str) -> dict | None:
    rows = core.qrows(db, 'SELECT * FROM billing_subscriptions WHERE tenant_id=? ORDER BY updated_at DESC',
                      (tenant_id,))
    for status_set in (ENTITLED_STATUSES, OPEN_STATUSES):
        for row in rows:
            if row['status'] in status_set:
                return row
    return rows[0] if rows else None


def billing_state(db, tenant_id: str) -> dict:
    sub = tenant_subscription(db, tenant_id)
    customer = core.qrow(db, 'SELECT stripe_customer_id FROM billing_customers WHERE tenant_id=?', (tenant_id,))
    status = sub['status'] if sub else 'none'
    return {'configured': configured(), 'enforced': BILLING_ENFORCEMENT, 'status': status,
            'entitled': status in ENTITLED_STATUSES, 'has_customer': bool(customer),
            'plan': ({'lookup_key': sub['lookup_key'], 'name': sub['product_name'], 'price_id': sub['price_id']}
                     if sub else None),
            'current_period_end': sub['current_period_end'] if sub else None,
            'cancel_at_period_end': bool(sub['cancel_at_period_end']) if sub else False}


def require_entitlement(db, tenant_id: str):
    """Called by main's tenant_writer/tenant_editor when BILLING_ENFORCEMENT is on."""
    if not (BILLING_ENFORCEMENT and configured()):
        return
    sub = tenant_subscription(db, tenant_id)
    if not sub or sub['status'] not in ENTITLED_STATUSES:
        raise HTTPException(402, 'An active subscription is required. The workspace owner can subscribe in '
                                 'Controls & Team → Billing.')


def _tenant_for_customer(db, customer_id: str) -> str:
    row = core.qrow(db, 'SELECT tenant_id FROM billing_customers WHERE stripe_customer_id=?', (customer_id,))
    return row['tenant_id'] if row else ''


def sync_subscription(client, subscription_id: str) -> str:
    """Fetch the Subscription from Stripe and upsert it. Returns tenant_id ('' if unknown)."""
    sub = _d(client.v1.subscriptions.retrieve(subscription_id, params={'expand': ['items.data.price.product']}))
    customer_id = _id(sub.get('customer'))
    items = (sub.get('items') or {}).get('data') or []
    item = items[0] if items else {}
    price = item.get('price') or {}
    product = price.get('product') if isinstance(price.get('product'), dict) else {}
    period_end = item.get('current_period_end') or sub.get('current_period_end')
    with core.connect() as db:
        tenant_id = _tenant_for_customer(db, customer_id)
        if not tenant_id:
            # Metadata fallback only when the customer mapping is missing; tenant must exist.
            candidate = (sub.get('metadata') or {}).get('tenant_id', '')
            if candidate and core.qrow(db, 'SELECT id FROM tenants WHERE id=?', (candidate,)) and \
                    not core.qrow(db, 'SELECT tenant_id FROM billing_customers WHERE tenant_id=?', (candidate,)):
                db.execute('INSERT INTO billing_customers(tenant_id,stripe_customer_id,livemode,created_at) '
                           'VALUES(?,?,?,?)', (candidate, customer_id, int(bool(sub.get('livemode'))), core.utcnow()))
                tenant_id = candidate
        if not tenant_id:
            return ''
        values = (tenant_id, customer_id, sub.get('status', ''), price.get('id', ''), price.get('lookup_key') or '',
                  _id(price.get('product')), product.get('name', ''), _iso(period_end),
                  int(bool(sub.get('cancel_at_period_end'))), int(bool(sub.get('livemode'))), core.utcnow())
        if core.qrow(db, 'SELECT stripe_subscription_id FROM billing_subscriptions WHERE stripe_subscription_id=?',
                     (subscription_id,)):
            db.execute('''UPDATE billing_subscriptions SET tenant_id=?,stripe_customer_id=?,status=?,price_id=?,
                          lookup_key=?,product_id=?,product_name=?,current_period_end=?,cancel_at_period_end=?,
                          livemode=?,updated_at=? WHERE stripe_subscription_id=?''', (*values, subscription_id))
        else:
            db.execute('''INSERT INTO billing_subscriptions(tenant_id,stripe_customer_id,status,price_id,lookup_key,
                          product_id,product_name,current_period_end,cancel_at_period_end,livemode,updated_at,
                          stripe_subscription_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''', (*values, subscription_id))
    return tenant_id


def _invoice_subscription(invoice: dict) -> str:
    parent = invoice.get('parent') or {}
    details = parent.get('subscription_details') or {}
    return _id(details.get('subscription')) or _id(invoice.get('subscription'))


def _subscriptions_for_payment_intent(client, payment_intent_id: str) -> list[str]:
    if not payment_intent_id:
        return []
    page = _d(client.v1.invoice_payments.list(params={
        'payment': {'type': 'payment_intent', 'payment_intent': payment_intent_id}, 'expand': ['data.invoice']}))
    subs = []
    for payment in page.get('data', []):
        invoice = payment.get('invoice')
        if isinstance(invoice, str):
            invoice = _d(client.v1.invoices.retrieve(invoice))
        sub_id = _invoice_subscription(invoice or {})
        if sub_id and sub_id not in subs:
            subs.append(sub_id)
    return subs


def handle_event(client, event: dict):
    kind = event['type']
    obj = (event.get('data') or {}).get('object') or {}
    if kind.startswith('checkout.session.'):
        if obj.get('mode') == 'subscription' and obj.get('subscription'):
            # Access is derived from the Subscription status, which stays 'incomplete' while unpaid.
            sync_subscription(client, _id(obj['subscription']))
    elif kind.startswith('customer.subscription.'):
        sync_subscription(client, obj['id'])
    elif kind in ('invoice.paid', 'invoice.payment_failed'):
        sub_id = _invoice_subscription(obj)
        if sub_id:
            tenant_id = sync_subscription(client, sub_id)
            if tenant_id and kind == 'invoice.payment_failed':
                with core.connect() as db:
                    core.audit(db, 'stripe', tenant_id, 'billing.payment_failed',
                               {'invoice': obj.get('id'), 'subscription': sub_id,
                                'amount_due': obj.get('amount_due'), 'currency': obj.get('currency')})
    elif kind in RISK_EVENTS:
        payment_intent = _id(obj.get('payment_intent'))
        for sub_id in _subscriptions_for_payment_intent(client, payment_intent):
            tenant_id = sync_subscription(client, sub_id)
            if tenant_id:
                with core.connect() as db:
                    core.audit(db, 'stripe', tenant_id, f'billing.{kind}',
                               {'object': obj.get('id'), 'payment_intent': payment_intent, 'subscription': sub_id,
                                'amount': obj.get('amount') or obj.get('amount_refunded'),
                                'currency': obj.get('currency'), 'reason': obj.get('reason') or obj.get('fraud_type')})


# ---------- routes ----------

def _origin(request: Request) -> str:
    return core.PUBLIC_ORIGIN or str(request.base_url).rstrip('/')


@router.get('/api/billing/plans')
def billing_plans(user=Depends(core.current_user)):
    if not configured():
        return {'configured': False, 'plans': []}
    try:
        return {'configured': True, 'plans': list_plans()}
    except stripe.StripeError as exc:
        raise HTTPException(502, f'Stripe error: {exc.user_message or "plans unavailable"}')


@router.get('/api/workspaces/{tenant_id}/billing')
def workspace_billing(tenant_id: str, user=Depends(core.tenant_member)):
    with core.connect() as db:
        state = billing_state(db, tenant_id)
    return {**state, 'can_manage': user['role'] == 'owner'}


def _ensure_customer(client, tenant_id: str, email: str) -> str:
    with core.connect() as db:
        row = core.qrow(db, 'SELECT stripe_customer_id FROM billing_customers WHERE tenant_id=?', (tenant_id,))
        tenant = core.qrow(db, 'SELECT name FROM tenants WHERE id=?', (tenant_id,))
    if row:
        return row['stripe_customer_id']
    customer = _d(client.v1.customers.create(
        params={'name': (tenant or {}).get('name') or 'Adwise workspace', 'email': email,
                'metadata': {'tenant_id': tenant_id}},
        options={'idempotency_key': f'adwise-customer-{tenant_id}'}))
    with core.connect() as db:
        existing = core.qrow(db, 'SELECT stripe_customer_id FROM billing_customers WHERE tenant_id=?', (tenant_id,))
        if existing:
            return existing['stripe_customer_id']
        db.execute('INSERT INTO billing_customers(tenant_id,stripe_customer_id,livemode,created_at) VALUES(?,?,?,?)',
                   (tenant_id, customer['id'], int(bool(customer.get('livemode'))), core.utcnow()))
    return customer['id']


@router.post('/api/workspaces/{tenant_id}/billing/checkout')
def billing_checkout(tenant_id: str, body: CheckoutBody, request: Request, user=Depends(core.tenant_writer)):
    _require_configured()
    client = _client()
    with core.connect() as db:
        current = tenant_subscription(db, tenant_id)
    if current and current['status'] in OPEN_STATUSES:
        raise HTTPException(409, 'This workspace already has a subscription. Use “Manage billing” to change it.')
    try:
        plan = next((p for p in list_plans() if p['lookup_key'] == body.lookup_key), None)
        if not plan:
            plan = next((p for p in list_plans(force=True) if p['lookup_key'] == body.lookup_key), None)
        if not plan:
            raise HTTPException(404, 'Plan not found')
        customer_id = _ensure_customer(client, tenant_id, user['email'])
        origin = _origin(request)
        params = {
            'mode': 'subscription',
            'customer': customer_id,
            'client_reference_id': tenant_id,
            'line_items': [{'price': plan['price_id'], 'quantity': 1}],
            'billing_address_collection': 'required',
            'customer_update': {'address': 'auto', 'name': 'auto'},
            'tax_id_collection': {'enabled': True},
            'automatic_tax': {'enabled': STRIPE_AUTOMATIC_TAX},
            'subscription_data': {'metadata': {'tenant_id': tenant_id}},
            'integration_identifier': INTEGRATION_IDENTIFIER,
            'success_url': f'{origin}/app?tenant={tenant_id}&view=settings&billing=success',
            'cancel_url': f'{origin}/app?tenant={tenant_id}&view=settings&billing=cancel',
        }
        if STRIPE_TRIAL_DAYS > 0:
            params['subscription_data']['trial_period_days'] = STRIPE_TRIAL_DAYS
        session = _d(client.v1.checkout.sessions.create(params=params))
    except stripe.StripeError as exc:
        raise HTTPException(502, f'Stripe error: {exc.user_message or "checkout unavailable"}')
    with core.connect() as db:
        core.audit(db, user['user_id'], tenant_id, 'billing.checkout_started',
                   {'lookup_key': plan['lookup_key'], 'session': session.get('id')})
    return {'url': session['url']}


@router.post('/api/workspaces/{tenant_id}/billing/portal')
def billing_portal(tenant_id: str, request: Request, user=Depends(core.tenant_writer)):
    _require_configured()
    client = _client()
    with core.connect() as db:
        row = core.qrow(db, 'SELECT stripe_customer_id FROM billing_customers WHERE tenant_id=?', (tenant_id,))
    if not row:
        raise HTTPException(404, 'No billing account yet. Choose a plan first.')
    params = {'customer': row['stripe_customer_id'],
              'return_url': f'{_origin(request)}/app?tenant={tenant_id}&view=settings'}
    if STRIPE_PORTAL_CONFIGURATION_ID:
        params['configuration'] = STRIPE_PORTAL_CONFIGURATION_ID
    try:
        session = _d(client.v1.billing_portal.sessions.create(params=params))
    except stripe.StripeError as exc:
        raise HTTPException(502, f'Stripe error: {exc.user_message or "billing portal unavailable"}')
    return {'url': session['url']}


@router.post('/api/stripe/webhook')
async def stripe_webhook(request: Request):
    if not (STRIPE_SECRET_KEY and STRIPE_WEBHOOK_SECRET):
        raise HTTPException(503, 'Billing is not configured')
    payload = await request.body()
    client = _client()
    try:
        event = client.construct_event(payload, request.headers.get('stripe-signature', ''), STRIPE_WEBHOOK_SECRET)
    except (ValueError, stripe.SignatureVerificationError):
        raise HTTPException(400, 'Invalid signature')
    event = json.loads(payload)  # verified above; plain dict for processing
    event_id, kind = event['id'], event['type']
    with core.connect() as db:
        row = core.qrow(db, 'SELECT status FROM stripe_webhook_events WHERE event_id=?', (event_id,))
        if row and row['status'] in ('processed', 'ignored'):
            return {'received': True, 'duplicate': True}
        if not row:
            db.execute('INSERT INTO stripe_webhook_events(event_id,type,livemode,received_at) VALUES(?,?,?,?)',
                       (event_id, kind, int(bool(event.get('livemode'))), core.utcnow()))
    if kind not in HANDLED_EVENTS:
        with core.connect() as db:
            db.execute("UPDATE stripe_webhook_events SET status='ignored',processed_at=? WHERE event_id=?",
                       (core.utcnow(), event_id))
        return {'received': True, 'ignored': True}
    try:
        handle_event(client, event)
    except Exception as exc:  # Stripe retries non-2xx responses
        with core.connect() as db:
            db.execute("UPDATE stripe_webhook_events SET status='failed',attempts=attempts+1,error=? WHERE event_id=?",
                       (type(exc).__name__ + ': ' + str(exc)[:300], event_id))
        raise HTTPException(500, 'Webhook processing failed')
    with core.connect() as db:
        db.execute("UPDATE stripe_webhook_events SET status='processed',attempts=attempts+1,error='',processed_at=? "
                   "WHERE event_id=?", (core.utcnow(), event_id))
    return {'received': True}

