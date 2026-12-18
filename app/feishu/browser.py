"""Synthetic local UI only. No Feishu URL, persistent session or message composer."""
from playwright.sync_api import sync_playwright, Error
from app.config import ROOT


def demo():
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel="msedge", headless=True)
            try:
                page = browser.new_page(offline=True, service_workers="block")
                page.route("**/*", lambda route: route.abort())
                page.set_content((ROOT / "samples/dispatch.html").read_text("utf8"))
                cards = page.locator("article[data-chat]")
                if not cards.count():
                    raise RuntimeError("未找到合成派单卡片")
                for card in cards.all():
                    yield card.evaluate("""card => JSON.stringify({
                        group_id: card.dataset.chat,
                        group_name: card.querySelector('h2').textContent,
                        first_sender_id: card.querySelector('b').dataset.sender,
                        first_sender: card.querySelector('b').textContent,
                        first_message: card.querySelector('p').textContent,
                        product: card.dataset.product,
                        assigned_at: card.dataset.start,
                        observed_at: card.dataset.now,
                        human_replied: card.querySelector('[data-self]') ? true :
                                       card.dataset.complete==='true' ? false : null
                    })""")
            finally:
                browser.close()
    except Error:
        raise RuntimeError("本机 Edge 或演示页面不可用") from None
