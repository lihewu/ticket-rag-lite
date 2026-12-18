"""No KB imports, no proxy, no redirects. Only local read APIs."""
import httpx

from app.ai.quality_gate import Decision, PRODUCTS, reply_context, ticket_filters
from app.config import BASE


class RagClient:
    def __init__(self, cfg, transport=None):
        self.cfg = cfg
        self.http = httpx.Client(base_url=BASE, timeout=cfg["search_timeout_sec"],
                                 trust_env=False, follow_redirects=False, transport=transport)

    def close(self):
        self.http.close()

    def status(self):
        health = self.http.get("/v1/health").raise_for_status().json()
        summary = self.http.get("/v1/ui/summary").raise_for_status().json()
        return {k: health[k] for k in ("status", "documents", "chunks")} | {
            k: summary[k] for k in ("pending_tickets", "pending_drafts", "pending_reviews", "calibration_ready")}

    def lookup(self, event, query):
        if event.product not in PRODUCTS:
            return Decision("confirm_product")
        if not query:
            return Decision("clarify")
        # On current KB, hybrid on a cache miss can contact the embedding provider.
        payload = dict(query=query, top_k=3, mode="bm25", filters=ticket_filters(event.product),
                       scenario=dict(product=event.product, version=event.version, component=event.component))
        try:
            response = self.http.post("/v1/search", json=payload).raise_for_status().json()
            if response.get("mode_used") != payload["mode"]:
                return Decision("unavailable")
            return reply_context(response, event.product, self.cfg["t_high"])
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
            return Decision("unavailable")
