"""Budget-cap concurrency on PostgreSQL, the production database.

SQLite's BEGIN IMMEDIATE serializes writers, so these races can only be reproduced on PostgreSQL.
The tests use TEST_DATABASE_URL when set; otherwise they start a temporary local server. They are skipped
when neither is possible (PostgreSQL not installed, or running as root, which initdb refuses).
"""
import glob
import os
import secrets
import shutil
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor

os.environ.setdefault('ADMIN_EMAIL', 'owner@example.com')
os.environ.setdefault('ADMIN_PASSWORD', 'really-long-integration-password-123')
os.environ.setdefault('COOKIE_SECURE', 'false')

import psycopg
import pytest
from fastapi import HTTPException
from psycopg.conninfo import make_conninfo

from app import main


@pytest.fixture(scope='module')
def server():
    configured = os.getenv('TEST_DATABASE_URL', '')
    if configured:
        yield configured
        return
    binaries = sorted(glob.glob('/usr/lib/postgresql/*/bin'))
    initdb = shutil.which('initdb') or (binaries and shutil.which('initdb', path=binaries[-1]))
    if not initdb or not hasattr(os, 'geteuid') or os.geteuid() == 0:
        pytest.skip('Set TEST_DATABASE_URL, or run as a non-root user with PostgreSQL installed')
    # A short path keeps the Unix socket name within the operating system limit.
    folder = tempfile.mkdtemp(prefix='adwpg')
    pg_ctl = os.path.join(os.path.dirname(initdb), 'pg_ctl')
    data = os.path.join(folder, 'data')
    try:
        subprocess.run([initdb, '-D', data, '-U', 'postgres', '-A', 'trust', '--no-sync'],
                       check=True, stdout=subprocess.DEVNULL)
        subprocess.run([pg_ctl, '-D', data, '-w', '-l', os.path.join(folder, 'log'),
                        '-o', f"-k {folder} -c listen_addresses=''", 'start'],
                       check=True, stdout=subprocess.DEVNULL)
        yield make_conninfo(host=folder, user='postgres', dbname='postgres')
    finally:
        subprocess.run([pg_ctl, '-D', data, '-m', 'immediate', 'stop'], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
        shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture
def workspace(server, monkeypatch):
    """A fresh database with a AED 200 cap and two pending AED 150 campaigns: only one may be approved."""
    name = f'adwise_test_{secrets.token_hex(6)}'
    with psycopg.connect(server, autocommit=True) as admin:
        admin.execute(f"CREATE DATABASE {name} ENCODING 'UTF8' TEMPLATE template0")
    monkeypatch.setattr(main, 'DATABASE_URL', make_conninfo(server, dbname=name))
    try:
        main.init_db()
        with main.connect() as db:
            user = {'user_id': main.qrow(db, 'SELECT id FROM users')['id']}
            tenant_id = main.qrow(db, 'SELECT id FROM tenants')['id']
            db.execute('UPDATE tenant_settings SET budget_limit_fils=20000 WHERE tenant_id=?', (tenant_id,))
        campaigns = [main.new_campaign(tenant_id, main.CampaignBody(
            name=f'Race {number}', provider='meta', objective='bookings', service='Spa Massage',
            brief='Promote our sessions', copy='Take time to unwind.', landing_url='https://example.com/book',
            budget_aed='150.00', audience_location='Abu Dhabi, UAE',
            image_urls='https://cdn.example.com/massage.jpg'), user)['id'] for number in (1, 2)]
        for campaign_id in campaigns:
            main.submit_campaign(tenant_id, campaign_id, user)
        yield tenant_id, campaigns, user
    finally:
        with psycopg.connect(server, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE {name} WITH (FORCE)')


def approved_fils(tenant_id):
    with main.connect() as db:
        return main.qrow(db, "SELECT COALESCE(SUM(budget_fils),0) AS total FROM campaigns "
                             "WHERE tenant_id=? AND status='approved'", (tenant_id,))['total']


@pytest.mark.parametrize('path', ['internal', 'meta_launch'])
def test_simultaneous_approvals_cannot_exceed_the_cap(workspace, monkeypatch, path):
    tenant_id, campaigns, user = workspace
    check, both_checking = main.budget_cap_problem, threading.Barrier(2)

    def check_together(*args):
        # Without a lock both approvals meet here holding the same stale total; with it, only one can arrive.
        try:
            both_checking.wait(timeout=1)
        except threading.BrokenBarrierError:
            pass
        return check(*args)

    class ReachedMeta(Exception):
        pass

    def stop_before_meta(*args, **kwargs):
        raise ReachedMeta

    monkeypatch.setattr(main, 'budget_cap_problem', check_together)
    monkeypatch.setattr(main, 'meta_publish_request_data', stop_before_meta)

    publish = main.MetaPublishBody(daily_budget_aed='20.00', object_story_id='1_2')

    def approve(campaign_id):
        try:
            if path == 'internal':
                main.approve_campaign(tenant_id, campaign_id, user)
            else:
                main.meta_execute_publish(tenant_id, campaign_id, publish, user, 'token', {})
        except HTTPException as exc:
            return str(exc.detail)
        except ReachedMeta:
            pass
        return ''

    with ThreadPoolExecutor(2) as pool:
        details = list(pool.map(approve, campaigns))
    assert approved_fils(tenant_id) == 15000
    assert sum('would exceed the Maximum approved budget' in detail for detail in details) == 1


def test_cap_cannot_be_lowered_below_an_approval_in_progress(workspace, monkeypatch):
    tenant_id, campaigns, user = workspace
    check, checking, release = main.budget_cap_problem, threading.Event(), threading.Event()

    def paused_check(*args):
        checking.set()
        release.wait(timeout=10)
        return check(*args)

    monkeypatch.setattr(main, 'budget_cap_problem', paused_check)
    with ThreadPoolExecutor(2) as pool:
        approval = pool.submit(main.approve_campaign, tenant_id, campaigns[0], user)
        assert checking.wait(timeout=10)
        lowering = pool.submit(main.update_settings, tenant_id,
                               main.LimitsBody(mode='supervised', budget_limit_aed='100'), user)
        try:
            # The change must wait for the approval instead of finishing against a stale total.
            with pytest.raises(TimeoutError):
                lowering.result(timeout=1)
        finally:
            release.set()
        assert approval.result(timeout=10)['status'] == 'approved'
        with pytest.raises(HTTPException) as refused:
            lowering.result(timeout=10)
    assert refused.value.status_code == 409
