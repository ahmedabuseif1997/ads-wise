# Meta social review preparation

The social panel is opt-in via META_SOCIAL_TEST_WORKSPACES (comma-separated workspace IDs).
The guarded analytics workspace, identified by META_REFRESH_SCHEDULE_TENANT, cannot use the panel.
Use a separate authorized test workspace and test assets. No production activation is included.

## Integration and review checklist

| Feature | Implementation | Review demonstration |
| --- | --- | --- |
| Unified messages | Signed Facebook, Instagram and WhatsApp text webhook events, owner replies within 24 hours. | Send from a tester, open the inbox, reply manually, show receipt. |
| Comments | Existing signed comment events, owner reply or owner-configured exact routine match and reply for new events. | Create a test comment, inspect it, reply, show the result. |
| Content scheduling | Approved Facebook text/photo and Instagram image posts, due-time queue and cancellation. | Schedule a test post, wait until due, show the published post. |
| Lead Ads | Signed leadgen event, encrypted lead retrieval into the internal lead inbox; owner can enable auto-import. | Submit a test lead, import into the workspace, show the result. |

This implementation uses Facebook Login for Business and its Page-linked Instagram account token. The instagram_business_* permissions belong to Instagram Login. Do not submit evidence for those scopes until an Instagram Login integration is implemented, or request the appropriate Facebook Login permissions after verifying the use case. Review the required scopes for each of the four features, including leads_retrieval and WhatsApp permissions, against the actual app configuration.

Before real tests, configure the approved permission scopes and relevant webhook subscriptions in Meta; connect the authorized test Page and Instagram account; connect the authorized WhatsApp phone and make sure its WABA is subscribed to the app. Required scopes depend on the login configuration and active use cases. Set META_SOCIAL_SCHEDULE_SECRET consistently in GitHub Actions and Vercel to enable scheduled publishing, exact-match replies and lead imports. The worker processes at most one approved operation per invocation. The feature is inactive by default.

Run offline checks using python -m unittest discover -s tests -p test_meta_social.py. No live API results or completed Meta review are represented by these tests.
