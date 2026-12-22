"""Offline approval checks. Run with Python, Playwright and Edge after building the web app."""

from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

dist = Path(__file__).resolve().parents[1] / "frontend" / "dist"
base = "http://review.invalid"


def job(i, warning=False):
    return {
        "id": i,
        "media_id": i,
        "status": "review_required",
        "title": f"Test movie {i}",
        "path": f"test-{i}.mkv",
        "source_size": 1000,
        "output_size": 1200 if warning else 800,
        "content_verified": True,
        "steps": [],
        "message": "verified" + ("\nWarnings: No space saved." if warning else ""),
    }


items = [job(1), job(2), job(3, True)]
calls = []
held = []
queue_wait = []
errors = []


def respond(route):
    request = route.request
    if not request.url.startswith(base + "/"):
        return route.abort()
    url = urlsplit(request.url)
    path = url.path
    if path.startswith("/assets/"):
        asset = dist / path.lstrip("/")
        assert asset.resolve().parent == dist / "assets"
        return route.fulfill(path=asset)
    if path in ("/review", "/queue"):
        return route.fulfill(path=dist / "index.html")
    if path == "/api/settings":
        return route.fulfill(json={"welcome_done": True, "keep_originals": False})
    if path == "/api/system/status":
        return route.fulfill(
            json={
                "counts": {"queue": 10, "review": len(items)},
                "version": "0.1.7.9",
                "in_schedule": True,
                "can_open_files": True,
            }
        )
    if path == "/api/system/load":
        return route.fulfill(json=[])
    if path == "/api/queue":
        if "review_required" in url.query:
            return route.fulfill(json=items)
        queue_wait.append(route)
        return
    if path.startswith("/api/jobs/") and request.method == "POST":
        calls.append((path, url.query))
        held.append(route)
        return
    return route.fulfill(json=[])


with sync_playwright() as pw:
    browser = pw.chromium.launch(channel="msedge", headless=True, chromium_sandbox=True)
    page = browser.new_page()
    page.route("**/*", respond)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.set_default_timeout(6000)

    def row(i):
        return page.get_by_text(f"#{i}", exact=True).locator("../..")

    def btn(i, label):
        return row(i).get_by_role("button", name=label)

    def release(success=True):
        for _ in range(40):
            if held:
                break
            page.wait_for_timeout(50)
        request = held.pop(0)
        if success:
            i = int(request.request.url.split("/jobs/")[1].split("/")[0])
            items[:] = [j for j in items if j["id"] != i]
            request.fulfill(json={"ok": True})
        else:
            request.fulfill(status=409, json={"detail": "Simulated conflict"})

    try:
        page.goto(base + "/review")
        approve = "Approve, delete original"
        bulk = page.get_by_role("button", name="Approve all 2")
        expect(bulk).to_be_enabled()
        btn(1, approve).click()
        expect(row(1)).to_contain_text("Checking and saving")
        expect(btn(3, "Reject")).to_be_enabled()
        expect(btn(2, approve)).to_be_enabled()
        expect(bulk).to_be_disabled()
        release(False)
        expect(btn(1, approve)).to_be_enabled()
        expect(page.get_by_text("Simulated conflict", exact=False)).to_be_visible()
        bulk.click()
        page.get_by_role("button", name="Approve and delete 2").click()
        expect(row(2)).to_contain_text("Waiting for approval batch")
        expect(btn(3, "Reject")).to_be_enabled()
        release()
        expect(row(1)).to_have_count(0)
        expect(row(2)).to_contain_text("Checking and saving")
        release()
        expect(row(2)).to_have_count(0)
        expect(btn(3, "Reject")).to_be_enabled()
        assert calls == [("/api/jobs/1/approve", "keep_original=false")] * 2 + [
            ("/api/jobs/2/approve", "keep_original=false")
        ], calls
        btn(3, "Reject").click()
        expect(row(3)).to_contain_text("Checking before rejection")
        release()
        expect(page.get_by_text("Nothing waiting for approval.")).to_be_visible()
        print("Individual and bulk review checks passed.")
        page.goto(base + "/queue")
        expect(
            page.get_by_text("Loading conversion queue", exact=False)
        ).to_be_visible()
        expect(page.get_by_text("The queue is empty.")).to_have_count(0)
        queue_wait.pop(0).fulfill(status=503, json={"detail": "Test outage"})
        expect(page.get_by_role("button", name="Retry loading")).to_be_visible()
        expect(page.get_by_text("The queue is empty.")).to_have_count(0)
        page.get_by_role("button", name="Retry loading").click()
        for _ in range(40):
            if queue_wait:
                break
            page.wait_for_timeout(50)
        queue_wait.pop().fulfill(
            json=[dict(job(i), status="queued") for i in range(1, 11)]
        )
        expect(page.get_by_text("Test movie", exact=False)).to_have_count(10)
        assert not errors, errors
        print("Loading, error, retry and queue count checks passed.")
    finally:
        if errors:
            print("Browser errors", errors[:2])
        browser.close()
