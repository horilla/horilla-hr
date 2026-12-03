"""Capture the README screenshots from the Horilla docs sample instance.

    python capture_screenshots.py <password-file> <out-dir> <light|dark> <base-url>

Needs Playwright (pip install playwright; playwright install chromium) and a Horilla
docs sample instance (python manage.py seed_docs_sample) reachable at <base-url>.
Convert the PNGs to WebP (quality 82, 1440 px wide) before committing.

Signs in as the sample administrator (Maya Chen), tidies each page (no "Get started"
card, no toast, no tour) and saves a 1440 x 900 PNG per page. The sample company is
Lakeside Works Inc. and every person in it is fictional. Dashboards read the real
clock while the data is anchored on 18 November 2026, so the dashboard shots pick
"Last Month" when the instance is in December.
"""

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

pw_file, out_dir = Path(sys.argv[1]), Path(sys.argv[2])
mode, APP = sys.argv[3], sys.argv[4].rstrip("/")
ADMIN = "maya.chen@lakesideworks.example"
out_dir.mkdir(parents=True, exist_ok=True)

# name, path, optional click text (after load)
SHOTS = [
    ("dashboard", "/dashboard/", "Last Month"),
    ("employees", "/employee/employee-view/", None),
    ("attendance", "/attendance/attendance-view/?attendance_date=2026-11-17", None),
    ("leave", "/leave/request-view/", None),
    ("payroll", "/payroll/view-payslip/", "Payslips"),
    ("recruitment", "/recruitment/cbv-pipeline/?closed=false", None),
    ("performance", "/pms/dashboard/", None),
    ("reports", "/report/standard/", None),
    ("projects", "/project/project-view/", None),
    ("assets", "/asset/asset-category-view/", None),
]

TIDY = """() => {
  const hide = el => { if (el) el.style.display = 'none'; };
  document.querySelectorAll('.oh-alert-container, .tl-notice, #tl-question').forEach(hide);
  // the "Get started" setup card
  [...document.querySelectorAll('div,section')].filter(e => (e.innerText||'').startsWith('Get started with Horilla HR') && e.innerText.length < 400)
    .forEach(e => hide(e.closest('div[class*=card], section') || e));
  document.activeElement && document.activeElement.blur();
}"""

with sync_playwright() as p:
    browser = p.chromium.launch(timeout=300000)
    page = browser.new_context(viewport={"width": 1440, "height": 900}).new_page()
    page.set_default_timeout(90000)
    page.goto(APP + "/login/")
    page.fill("input[name=username]", ADMIN)
    page.fill("input[name=password]", pw_file.read_text().strip())
    page.click("button[type=submit]")
    page.wait_for_load_state("networkidle")

    for name, path, click in SHOTS:
        page.goto(APP + path)
        page.wait_for_load_state("networkidle")
        if click:
            # click is passed as a default argument so each lambda keeps this page's value
            # (ruff B023); they run immediately, so the behaviour is the same.
            for finder in (
                lambda click=click: page.get_by_role("button", name=click),
                lambda click=click: page.get_by_text(click, exact=False),
            ):
                try:
                    finder().first.click(timeout=4000)
                    page.wait_for_load_state("networkidle")
                    break
                except Exception:
                    continue
            else:
                print("  (nothing to click for", click, "on", name, ")")
        if mode == "dark":
            page.evaluate("document.body.classList.add('dark')")
        page.wait_for_timeout(1200)
        page.evaluate(TIDY)
        page.wait_for_timeout(300)
        path_out = out_dir / f"{name}.png"
        page.screenshot(path=str(path_out))
        print("saved", path_out.name)
    browser.close()
