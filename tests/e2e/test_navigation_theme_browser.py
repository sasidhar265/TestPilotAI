import mimetypes
import os
from pathlib import Path

import pytest

from app.services.appearance import Appearance


@pytest.mark.skipif(os.environ.get("RUN_BROWSER_TESTS") != "1", reason="Opt-in browser check")
@pytest.mark.parametrize(
    "name", ["index", "documentation", "user-guide", "knowledge", "logs", "users", "api-docs"]
)
def test_collapsed_sidebar_theme_toggle_stays_visible_and_persists(name):
    root = Path(__file__).parents[2] / "app/static"
    sync_playwright = pytest.importorskip("playwright.sync_api").sync_playwright
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 900})

        def route(r):
            path = r.request.url.split("localhost")[-1].split("?")[0]
            if path == "/" or path.startswith("/static/"):
                f = root / (name + ".html" if path == "/" else path.removeprefix("/static/"))
                r.fulfill(body=f.read_bytes(), content_type=mimetypes.guess_type(f)[0])
                return
            data = {}
            if path == "/api/auth/profile":
                data = {
                    "display_name": "Admin",
                    "initials": "AD",
                    "username": "admin",
                    "is_admin": True,
                }
            elif path == "/api/appearance":
                data = Appearance().model_dump(mode="json")
            elif path in ["/api/agents", "/api/admin/users"]:
                data = []
            elif path == "/api/logs":
                data = {"count": 0, "entries": []}
            elif path == "/api/workspace/knowledge":
                data = {
                    "suite_count": 0,
                    "approved_output_count": 0,
                    "scenario_count": 0,
                    "enabled": True,
                    "suites": [],
                    "approved_outputs": [],
                }
            elif path.startswith("/api/documentation/company"):
                data = {"content": "# Guide"}
            elif path == "/api/llm/models":
                data = {"models": []}
            elif path == "/openapi.json":
                data = {
                    "openapi": "3.1.0",
                    "info": {"title": "API", "version": "1"},
                    "paths": {},
                    "components": {
                        "schemas": {
                            "Body_import_business_rule_document_api_business_rules_document_post": {
                                "type": "object",
                                "properties": {"file": {"type": "string"}},
                            }
                        }
                    },
                }
            r.fulfill(json=data)

        page.route("**/*", route)
        page.goto("http://localhost/")
        for destination in (
            "/agent-information",
            "/",
            "/progress",
            "/quality-lifecycle",
            "/static/user-guide.html",
            "/documentation",
            "/knowledge",
            "/logs",
            "/docs",
        ):
            assert page.locator(f'.primary-nav a[href="{destination}"]').count() == 1
        assert page.locator("main").evaluate("e => getComputedStyle(e).paddingLeft") == "40px"
        page.locator("#sidebar-toggle").click()
        for theme in ["dark", "light"]:
            button = page.locator("#floating-theme-toggle")
            box = button.bounding_box()
            hit = button.evaluate(
                "(e)=>{const r=e.getBoundingClientRect();"
                "return e.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))}"
            )
            assert button.evaluate("(e)=>e.parentElement===document.body")
            assert box["width"] >= 44 and box["height"] >= 44
            assert box["x"] >= page.locator(".sidebar").bounding_box()["width"]
            assert page.locator(".sidebar").evaluate("(e)=>e.scrollLeft") == 0
            assert hit, f"{name}: theme toggle clipped or covered"
            button.click(timeout=3000)
            assert page.evaluate("localStorage.getItem('quality-lifecycle-studio-theme')") == theme
            assert page.locator("html").get_attribute("data-theme") == theme
        page.reload()
        assert page.locator("#sidebar-toggle").get_attribute("aria-expanded") == "false"
        if name in {"documentation", "user-guide", "knowledge", "logs", "api-docs"}:
            page.screenshot(path=f"/tmp/explore-{name}-desktop.png", full_page=True)
            page.set_viewport_size({"width": 390, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert page.locator("main").evaluate("e => getComputedStyle(e).paddingLeft") == "18px"
            page.screenshot(path=f"/tmp/explore-{name}-mobile.png", full_page=True)
        page.close()
        browser.close()
