// Check eligibility. Adswise owns the account scope, cooldown, lock, and request budget.
export default {
  async scheduled(_controller, env) {
    if (!env.META_REFRESH_SCHEDULE_SECRET) {
      throw new Error("Adswise scheduler secret is missing");
    }

    let response;
    try {
      response = await fetch("https://ads-wise.com/api/internal/meta/scheduled-refresh", {
        method: "POST",
        headers: { Authorization: `Bearer ${env.META_REFRESH_SCHEDULE_SECRET}` },
        redirect: "error",
        signal: AbortSignal.timeout(110_000),
      });
    } catch {
      throw new Error("Adswise scheduler request did not complete");
    }

    if (response.status === 200 || response.status === 204) {
      console.info(`Adswise scheduler: HTTP ${response.status}`);
      return;
    }

    throw new Error(`Adswise scheduler paused or failed (HTTP ${response.status})`);
  },
};
