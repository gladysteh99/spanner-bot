"""The website must say the same as the bot's FAQ, in every language."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SITE = ROOT / "site"
FAQ = (ROOT / "prompts/faq.md").read_text()
HOMES = ["index.html", "ms/index.html", "zh/index.html"]
PAGES = sorted(str(p.relative_to(SITE)) for p in SITE.rglob("*.html"))


def test_every_language_has_a_home_and_privacy_page():
    assert sorted(HOMES + [h.replace("index", "privacy/index") for h in HOMES]) == PAGES


@pytest.mark.parametrize("page", HOMES)
def test_shop_facts_match_the_faq(page):
    html = (SITE / page).read_text()
    booking = re.search(r"https://calendar\.app\.google/\w+", FAQ)[0]
    waze = re.search(r"https://waze\.com/ul/\w+", FAQ)[0]
    for fact in (booking, waze, "unitedteh@gmail.com", "3 Jalan Sungai Rasau 39, Klang, Selangor"):
        assert fact in FAQ and fact in html
    assert set(re.findall(r"https://calendar\.app\.google/\w+", html)) == {booking}


@pytest.mark.parametrize("page", PAGES)
def test_landline_can_be_tapped_to_call(page):
    assert '<a href="tel:+60333418309">+603-33418309' in (SITE / page).read_text()


@pytest.mark.parametrize("page", HOMES)
def test_claim_lists_have_every_item(page):
    html = (SITE / page).read_text()
    lists = re.findall(r"<ol>(.*?)</ol>", html, re.S)
    private = [len(re.findall(r"<li(?! class=\"company\")", block)) for block in lists]
    assert private == [5, 9, 6]  # OD, OD-KFK, windscreen, as in the FAQ


@pytest.mark.parametrize("page", PAGES)
def test_links_work_and_nothing_private_shows(page):
    html = (SITE / page).read_text()
    for path in re.findall(r'(?:href|src)="(/[^"]*)"', html):
        target = SITE / path.lstrip("/")
        assert (target / "index.html" if path.endswith("/") else target).is_file(), path
    # These two insurers are for staff to confirm, and we never explain why (see faq.md).
    assert not re.search(r"takaful|ikhlas", html, re.I)


@pytest.mark.parametrize("page", HOMES)
def test_search_data_matches_the_page(page):
    html = (SITE / page).read_text()
    shop = json.loads(re.search(r'ld\+json">(.*?)</script>', html, re.S)[1])
    assert shop["address"]["streetAddress"] in html
    assert f"wa.me/{shop['telephone'].lstrip('+')}" in html
    assert len(shop["openingHoursSpecification"]["dayOfWeek"]) == html.count("*</td>")


def _build(folder, **env):
    script = ROOT / "scripts/build_site.sh"
    env = {"PATH": "/usr/bin:/bin", **env}
    return subprocess.run(["/bin/bash", script, folder], env=env, capture_output=True)  # noqa: S603


def test_build_stops_on_placeholders_and_fills_in_the_address(tmp_path):
    site = tmp_path / "site"
    shutil.copytree(SITE, site)
    (site / "extra.html").write_text("[YEAR]")
    assert _build(site, SITE_URL="https://example.com").returncode == 1
    for page in site.rglob("*.html"):
        page.write_text(page.read_text().replace("[YEAR]", "1999"))
    assert _build(site).returncode != 0  # no address to use
    assert _build(site, RENDER_EXTERNAL_URL="https://example.com/").returncode == 0
    english = ["index.html", "privacy/index.html"]
    published = sorted(str(p.relative_to(site)) for p in site.rglob("*.html"))
    assert published == ["extra.html", *english]
    for name in [*english, "robots.txt", "sitemap.xml"]:
        text = (site / name).read_text()
        assert "https://example.com/" in text and "[SITE_URL]" not in text
        # Malay and Chinese aren't published yet, so nothing may point to them.
        assert not re.search(r"/(ms|zh)/|hreflang|class=\"langs\"", text)
