"""Offline regression checks for opt-in social operations."""
from datetime import datetime, timedelta, timezone
import asyncio
import hashlib
import hmac
import json
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse
import httpx
from fastapi import HTTPException, Request

from app import main as core, meta_social as social


class SocialTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.stack = __import__('contextlib').ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(core, 'DB_PATH', Path(self.tmp.name) / 'test.db'))
        self.stack.enter_context(patch.object(core, 'DATABASE_URL', ''))
        self.stack.enter_context(patch.dict('os.environ', {'ADMIN_EMAIL': 'test@example.invalid', 'ADMIN_PASSWORD': 'test-password-123456'}))
        core.init_db()
        with core.connect() as db:
            member = core.qrow(db, 'SELECT tenant_id,user_id FROM memberships')
        self.tenant = member['tenant_id']
        self.user = {'user_id': member['user_id'], 'role': 'owner'}
        self.stack.enter_context(patch.dict('os.environ', {'META_SOCIAL_TEST_WORKSPACES': self.tenant, 'META_REFRESH_SCHEDULE_TENANT': 'other'}))
        self.stack.enter_context(patch.object(core, 'meta_state', return_value={'page_id': '123', 'instagram_id': '456'}))
        self.stack.enter_context(patch.object(core, 'meta_owned_binding', return_value=True))
        self.stack.enter_context(patch.object(core, 'meta_guard'))
        with core.connect() as db:
            core.bind_provider_resource_or_409(db, self.tenant, 'meta', 'page', '123')

    def test_guarded_refresh_workspace_excluded(self):
        with patch.dict('os.environ', {'META_REFRESH_SCHEDULE_TENANT': self.tenant}):
            self.assertFalse(social.enabled(self.tenant))
            with self.assertRaises(HTTPException):
                social.require_enabled(self.tenant)

    def test_instagram_test_connection_verifies_only_designated_workspace(self):
        config = {'tenant_id': self.tenant, 'account_id': '456', 'username': 'test_instagram', 'access_token': 'test-token'}
        with patch.dict('os.environ', {'META_INSTAGRAM_TEST_CONNECTION': json.dumps(config)}), \
             patch.object(core, 'meta_bound_elsewhere', return_value=set()), \
             patch.object(social, 'instagram_test_graph', return_value={'user_id': '456', 'username': 'test_instagram'}) as graph:
            self.assertIsNone(social.instagram_test_config('another-workspace'))
            self.assertEqual(social.verify_instagram_test(self.tenant, self.user)['status'], 'verified')
            graph.assert_called_once_with(self.tenant, 'GET', 'me', 'test-token', {'fields': 'user_id,username'})
            self.assertEqual(social.channel_token(self.tenant, 'instagram', '456'), 'test-token')
            graph.reset_mock()
            graph.return_value = {'data': []}
            self.assertEqual(social.check_instagram_test(self.tenant, 'messages', self.user)['status'], 'verified')
            graph.assert_called_once_with(self.tenant, 'GET', '456/conversations', 'test-token',
                                          {'fields': 'id', 'limit': 1, 'platform': 'instagram'})
            graph.reset_mock()
            with self.assertRaises(HTTPException):
                social.check_instagram_test(self.tenant, 'insights', self.user)
            graph.assert_not_called()
            post = social.Post(request_id='33333333-3333-4333-8333-333333333333', channel='instagram',
                               text='Test', image_url='https://example.org/test.jpg', due_at=datetime.now(timezone.utc))
            social.schedule_post(self.tenant, post, self.user)
            with core.connect() as db:
                db.execute("UPDATE meta_social_actions SET status='sent',remote_id='987' WHERE tenant_id=? AND id=?",
                           (self.tenant, post.request_id))
            graph.return_value = {'data': [{'name': 'reach', 'values': [{'value': 12}]}]}
            self.assertEqual(social.check_instagram_test(self.tenant, 'insights', self.user)['reach'], 12)
            graph.assert_called_once_with(self.tenant, 'GET', '987/insights', 'test-token', {'metric': 'reach'})
            graph.return_value = {'user_id': '999', 'username': 'other'}
            with self.assertRaises(HTTPException):
                social.verify_instagram_test(self.tenant, self.user)

    def test_instagram_webhook_checks_signature_and_ignores_unbound_entries(self):
        config = {'tenant_id': self.tenant, 'account_id': '456', 'username': 'test_instagram', 'access_token': 'token'}
        webhook = {'app_secret': 'secret', 'verify_token': 'verify'}
        timestamp = int(datetime.now(timezone.utc).timestamp() * 1000)
        raw = json.dumps({'object': 'instagram', 'entry': [
            {'id': '999', 'messaging': [{'sender': {'id': '888'}, 'recipient': {'id': '999'},
                'timestamp': timestamp, 'message': {'mid': 'wrong', 'text': 'wrong'}}]},
            {'id': '456', 'messaging': [{'sender': {'id': '789'}, 'recipient': {'id': '456'},
                'timestamp': timestamp, 'message': {'mid': 'right', 'text': 'hello'}}],
             'changes': [{'field': 'comments', 'value': {'id': '987', 'from': {'id': '789'}, 'text': 'test comment'}}]}]}).encode()
        signature = 'sha256=' + hmac.new(b'secret', raw, hashlib.sha256).hexdigest()
        def request(sig):
            async def receive():
                return {'type': 'http.request', 'body': raw, 'more_body': False}
            return Request({'type': 'http', 'headers': [(b'x-hub-signature-256', sig.encode())]}, receive)
        with patch.dict('os.environ', {'META_INSTAGRAM_TEST_CONNECTION': json.dumps(config),
                                      'META_INSTAGRAM_TEST_WEBHOOK': json.dumps(webhook)}):
            with core.connect() as db:
                core.bind_provider_resource_or_409(db, self.tenant, 'meta', 'instagram_account', '456')
            with self.assertRaises(HTTPException) as error:
                asyncio.run(social.receive_instagram_webhook(request('invalid')))
            self.assertEqual(error.exception.status_code, 401)
            self.assertEqual(asyncio.run(social.receive_instagram_webhook(request(signature)))['accepted'], 1)
            self.assertEqual(asyncio.run(social.receive_instagram_webhook(request(signature)))['accepted'], 0)
            with core.connect() as db:
                messages = core.qrows(db, 'SELECT remote_id FROM meta_social_messages')
                comments = core.qrows(db, 'SELECT comment_id FROM meta_comment_actions')
            self.assertEqual([row['remote_id'] for row in messages], ['right'])
            self.assertEqual([row['comment_id'] for row in comments], ['987'])

    def test_facebook_login_instagram_reads_use_only_designated_account(self):
        config = {'tenant_id': self.tenant, 'account_id': '456', 'username': 'test_instagram', 'access_token': 'ig-token'}
        scopes = ['instagram_basic', 'pages_read_engagement']
        with patch.dict('os.environ', {'META_INSTAGRAM_TEST_CONNECTION': json.dumps(config)}), \
             patch.object(core, 'meta_state', return_value={'granted_scopes': json.dumps(scopes)}), \
             patch.object(core, 'meta_ready_connection', return_value={}), \
             patch.object(core, 'meta_access_token', return_value='fb-token'), \
             patch.object(core, 'meta_graph', return_value={'id': '456', 'username': 'test_instagram'}) as graph:
            self.assertEqual(social.check_instagram_facebook_test(self.tenant, 'profile', self.user)['status'], 'verified')
            graph.assert_called_once_with('GET', '456', 'fb-token', {'fields': 'id,username'}, retry_reads=False)
            graph.reset_mock()
            with self.assertRaises(HTTPException):
                social.check_instagram_facebook_test(self.tenant, 'partnerships', self.user)
            graph.assert_not_called()
            scopes += ['instagram_branded_content_ads_brand', 'business_management']
            with patch.object(core, 'meta_state', return_value={'granted_scopes': json.dumps(scopes)}):
                graph.return_value = {'data': []}
                self.assertEqual(social.check_instagram_facebook_test(self.tenant, 'partnerships', self.user)['status'], 'verified')
                graph.assert_called_once_with('GET', '456/branded_content_ad_permissions', 'fb-token',
                                             {'fields': 'permission_status', 'limit': 1}, retry_reads=False)

    def test_social_login_config_is_workspace_scoped(self):
        with patch.dict('os.environ', {'META_SOCIAL_LOGIN_CONFIG_ID': 'social-test-config'}), \
             patch.object(core, 'META_LOGIN_CONFIG_ID', 'default-config'), \
             patch.object(core, 'meta_configured', return_value=True):
            url = core.meta_oauth_start(self.tenant, self.user)['authorization_url']
            self.assertEqual(parse_qs(urlparse(url).query)['config_id'], ['social-test-config'])
            with patch.dict('os.environ', {'META_REFRESH_SCHEDULE_TENANT': self.tenant}):
                url = core.meta_oauth_start(self.tenant, self.user)['authorization_url']
                self.assertEqual(parse_qs(urlparse(url).query)['config_id'], ['default-config'])

    def test_ads_mcp_requires_explicit_scope_and_only_discovers_tools(self):
        with patch.object(core, 'meta_ready_connection', return_value={'customer_id': 'act_123'}), \
             patch.object(social.httpx, 'post') as post:
            with self.assertRaises(HTTPException) as error:
                social.ads_mcp_test(self.tenant, self.user)
            self.assertEqual(error.exception.status_code, 409)
            post.assert_not_called()
            with patch.object(core, 'meta_state', return_value={'granted_scopes': '["ads_mcp_management", "ads_read"]'}), \
                 patch.object(core, 'meta_access_token', return_value='test-token'), \
                 patch.object(core, 'meta_rate_acquire', return_value=('test', 'connection')):
                post.return_value = httpx.Response(200, json={'jsonrpc': '2.0', 'id': 1,
                    'result': {'tools': [{'name': 'ads_get_ad_accounts'}]}})
                result = social.ads_mcp_test(self.tenant, self.user)
                self.assertEqual(result['status'], 'connected')
                self.assertEqual(result['tool_count'], 1)
                self.assertEqual(post.call_args.args, ('https://mcp.facebook.com/ads',))
                self.assertEqual(post.call_args.kwargs['json']['method'], 'tools/list')
                post.assert_called_once()
                post.reset_mock()
                post.return_value = httpx.Response(200, json={'jsonrpc': '2.0', 'id': 1,
                    'result': {'content': [{'type': 'text', 'text': '{"id":"123","name":"Test"}'}]}})
                result = social.ads_mcp_test(self.tenant, self.user, read_account=True)
                self.assertEqual(result['status'], 'account_verified')
                self.assertEqual(post.call_args.kwargs['json']['params'], {'name': 'ads_get_ad_entities',
                    'arguments': {'ad_account_id': '123', 'level': 'ad_account', 'fields': ['id', 'name']}})
                post.assert_called_once()

    def test_message_deduplication_and_expiration(self):
        timestamp = int(datetime.now(timezone.utc).timestamp() * 1000)
        body = {'object': 'page', 'entry': [{'id': '123', 'messaging': [
            {'sender': {'id': '789'}, 'recipient': {'id': '123'},
             'timestamp': timestamp, 'message': {'mid': 'message1', 'text': 'hello'}}]}]}
        social.ingest_webhook(body)
        social.ingest_webhook(body)
        with core.connect() as db:
            rows = core.qrows(db, 'SELECT * FROM meta_social_messages')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['tenant_id'], self.tenant)
        with patch.object(social, 'post_action', return_value='remote') as send:
            reply = social.Reply(request_id='11111111-1111-4111-8111-111111111111', text='hello')
            self.assertEqual(social.reply_message(self.tenant, 'facebook', '789', reply, self.user)['status'], 'sent')
            self.assertEqual(social.reply_message(self.tenant, 'facebook', '789', reply, self.user)['status'], 'sent')
            send.assert_called_once()

    def test_future_post_not_sent_and_cancelled(self):
        post = social.Post(request_id='22222222-2222-4222-8222-222222222222', channel='facebook',
                           text='Test', due_at=datetime.now(timezone.utc) + timedelta(hours=1))
        social.schedule_post(self.tenant, post, self.user)
        with patch.object(social, 'post_action') as send:
            with self.assertRaises(HTTPException):
                social.publish_post(self.tenant, post.request_id, self.user)
            social.cancel_post(self.tenant, post.request_id, self.user)
            self.assertEqual(social.publish_post(self.tenant, post.request_id, self.user)['status'], 'cancelled')
            send.assert_not_called()


if __name__ == '__main__':
    unittest.main()
