"""The workflow exposes failed BRD findings as an editable download."""

import mimetypes
import os
import re
from pathlib import Path
from urllib.parse import urlparse

import pytest
from pypdf import PdfReader

from app.services.document_ingestion import DocumentIngestionService


@pytest.mark.skipif(os.environ.get("RUN_BROWSER_TESTS") != "1", reason="Opt-in browser check")
def test_failed_uploaded_brd_shows_suggestions_preview_and_download():
    playwright = pytest.importorskip("playwright.sync_api")
    static = Path(__file__).parents[2] / "app/static"
    source = "The quotation permits a negative deposit."
    report = {
        "status": "blocked",
        "message": (
            "Requirements blocked: resolve the business-alignment findings before continuing."
        ),
        "findings": [
            {
                "requirement_id": "REQ-001",
                "status": "conflict",
                "reason": "Negative deposits conflict with the approved rule.",
                "suggested_change": "Reject a negative deposit.",
                "evidence": [],
            }
        ],
        "requirements": {"REQ-001": source},
    }
    endpoint_calls = []
    saved_rules = []

    def route(request):
        path = urlparse(request.request.url).path
        if path == "/" or path.startswith("/static/"):
            file = static / ("index.html" if path == "/" else path.removeprefix("/static/"))
            request.fulfill(body=file.read_bytes(), content_type=mimetypes.guess_type(file)[0])
        elif path == "/api/workflow/requirements/document":
            request.fulfill(
                json={
                    "description": source,
                    "filename": "Requirements.pdf",
                    "uploaded_brd_receipt": "receipt",
                }
            )
        elif path == "/api/workflow/ba-review":
            request.fulfill(status=503, json={"detail": "BA provider unavailable."})
        elif path == "/api/workflow/validate-requirements":
            request.fulfill(
                status=422,
                json={"detail": {"message": report["message"], "requirements_validation": report}},
            )
        elif path == "/api/workflow/brd/pdf":
            endpoint_calls.append(path)
            request.fulfill(status=404, json={"detail": "Not Found"})
        elif path == "/api/workspace/rules":
            if request.request.method == "PUT":
                saved_rules.append(request.request.post_data_json["business_rules"])
            request.fulfill(json={"business_rules": []})
        elif path == "/api/auth/profile":
            request.fulfill(json={"display_name": "Reviewer", "is_admin": False})
        else:
            request.fulfill(
                json={"models": [], "events": [], "history": [], "active": [], "business_rules": []}
            )

    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch()
        page = browser.new_page(accept_downloads=True)
        page.route("**/*", route)
        page.goto("http://localhost/")
        playwright.expect(page.locator("#validate-requirements")).to_be_hidden()
        playwright.expect(page.locator("#rule-control")).to_be_hidden()
        page.locator("#requirement-file").set_input_files(
            {"name": "Requirements.pdf", "mimeType": "application/pdf", "buffer": b"fixture"}
        )
        playwright.expect(page.locator("h1")).to_have_text("Requirements")
        page.get_by_role("tab", name="BRD validation").click()
        assert saved_rules == []
        page.locator("#ba-review").click()
        playwright.expect(page.locator("h1")).to_have_text("BRD validation")
        playwright.expect(page.locator("#ba-status")).to_have_text("BA provider unavailable.")
        playwright.expect(page.locator("#ba-review")).to_be_enabled()
        assert saved_rules == [[]]
        playwright.expect(page.locator("#description")).to_be_hidden()
        page.locator("#rule-control > summary").click()
        page.locator("#business-rules").fill("Invalid rule")
        page.get_by_role("button", name="Edit requirements").click()
        page.locator("#generate").click()
        playwright.expect(page.locator("#rule-save-state")).to_have_text(
            "Rule line 1 must use BR-ID: description."
        )
        playwright.expect(page.locator("#business-rules")).to_be_visible()
        page.locator("#business-rules").fill("BR-001: Reject a negative deposit.")
        playwright.expect(page.locator("#rule-count")).to_have_text("1 rule")
        page.locator(".ba-approved-check > summary").click()
        page.locator("#validate-requirements").click()
        panel = page.locator("#requirements-validation-report")
        playwright.expect(panel).to_contain_text("Reject a negative deposit.")
        assert saved_rules == [[], [{"id": "BR-001", "description": "Reject a negative deposit."}]]
        page.locator("#preview-brd-draft").click()
        playwright.expect(page.locator("#brd-draft-text")).to_be_visible()
        playwright.expect(page.locator("#brd-draft-text")).to_have_value(
            re.compile("The quotation permits a negative deposit")
        )
        page.locator("#brd-draft-text").fill("Reviewed BRD correction")
        with page.expect_download() as download_info:
            page.locator("#download-brd-draft").click()
        download = download_info.value
        assert download.suggested_filename == "Requirements-proposed-brd.pdf"
        payload = Path(download.path()).read_bytes()
        assert payload.startswith(b"%PDF-")
        first_pdf = PdfReader(download.path())
        assert len(first_pdf.pages) == 1
        assert "Reviewed BRD correction" in first_pdf.pages[0].extract_text()
        extracted = DocumentIngestionService().extract("proposed-brd.pdf", payload)
        assert "Reviewed BRD correction" in extracted.text
        assert not endpoint_calls
        page.locator("#brd-draft-text").fill(
            "Reviewed requirement with café terms • approved.\n" * 100
        )
        with page.expect_download() as longer_download:
            page.locator("#download-brd-draft").click()
        longer_pdf = PdfReader(longer_download.value.path())
        assert len(longer_pdf.pages) > 1
        assert "café" in longer_pdf.pages[0].extract_text()
        assert "•" in longer_pdf.pages[0].extract_text()
        assert (
            "café"
            in DocumentIngestionService()
            .extract("proposed-brd.pdf", Path(longer_download.value.path()).read_bytes())
            .text
        )
        assert urlparse(page.url).query == "view=brd-validation"
        page.locator("#brd-draft-text").fill(" ")
        page.locator("#download-brd-draft").click()
        playwright.expect(page.locator("#stage-status")).to_contain_text(
            "must contain 1 to 50,000 characters"
        )
        page.get_by_role("button", name="Continue to Stories").click()
        playwright.expect(page.locator("#stage-stories")).to_be_enabled()
        playwright.expect(page.locator("#rule-control")).to_be_hidden()
        playwright.expect(panel).to_be_hidden()
        page.get_by_role("tab", name="BRD validation").click()
        playwright.expect(panel).to_be_visible()
        page.get_by_role("button", name="Edit requirements").click()
        page.locator("#file-remove").click()
        playwright.expect(panel).to_be_hidden()
        browser.close()
