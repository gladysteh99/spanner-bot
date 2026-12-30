#!/usr/bin/env bash
# Runs on Render before the website is published (see render.yaml). It edits site/ in place, so
# don't run it on your own copy: tests/test_site.py runs it on a temporary one.
set -euo pipefail
cd "${1:-site}"

if grep -rnE '\[(COMPANY NO\.|YEAR)\]' .; then
  echo "Not publishing: fill in the placeholders above first." >&2
  exit 1
fi

# English only for now (Gladys, 29 Dec): the Malay and Chinese pages stay in the repo but aren't
# published, and neither are the links to them. Delete this block to publish all three languages.
rm -rf ms zh
perl -0pi -e 's/\s*<nav class="langs".*?<\/nav>//s; s/<link rel="alternate" hreflang=[^>]*>\n//g' \
  index.html privacy/index.html
perl -ni -e 'print unless m{/(ms|zh)/}' sitemap.xml

# SITE_URL is the custom domain, once there is one. Until then, Render's own address.
url="${SITE_URL:-${RENDER_EXTERNAL_URL:?set SITE_URL}}"
export url="${url%/}"
find . -type f \( -name '*.html' -o -name '*.xml' -o -name '*.txt' \) ! -path './fonts/*' \
  -exec perl -pi -e 's/\[SITE_URL\]/$ENV{url}/g' {} +
