#!/usr/bin/env bash
# MUMAKKIN settings for the meetings server (analysis one-client-journey v49, decisions 917 Arabic and 918 identity).
# Safe to run again: it only writes MUMAKKIN's own override files and prints every value it sets.
#   sudo bash configure.sh <checkout-of-MUMAKKIN/bbb-install>     (what autodeploy.sh runs: the files of that checkout)
#   sudo bash configure.sh <commit-of-MUMAKKIN/bbb-install>       (by hand: the files of that commit on GitHub)
# Either way the files come from this repository only (our GitHub is the only source).
set -euo pipefail
FROM="${1:?a checkout directory or a commit of MUMAKKIN/bbb-install}"
if [ -d "$FROM" ]; then SRC="$FROM/mumakkin/branding"; COMMIT="$(git -C "$FROM" rev-parse HEAD 2>/dev/null || echo local)"
else COMMIT="$FROM"; SRC="https://raw.githubusercontent.com/MUMAKKIN/bbb-install/${COMMIT}/mumakkin/branding"; fi
HOST="$(bbb-conf --secret | awk '/URL:/ {print $2}' | sed -E 's#^https?://##; s#/.*##')"
ASSETS=/var/www/bigbluebutton-default/assets/mumakkin
HTML5=/etc/bigbluebutton/bbb-html5.yml
WEB=/etc/bigbluebutton/bbb-web.properties
say() { printf '  %s\n' "$*"; }

echo "== 1. Branding files from MUMAKKIN/bbb-install@${COMMIT:0:7}"
mkdir -p "$ASSETS"
for f in default.pdf logo.png; do
  if [ -d "$SRC" ]; then cp "$SRC/$f" "$ASSETS/$f"; else curl -fsSL "$SRC/$f" -o "$ASSETS/$f"; fi
  say "$f $(stat -c %s "$ASSETS/$f") bytes"
done
cat > /usr/share/bigbluebutton/nginx/mumakkin-assets.nginx <<'NGINX'
# MUMAKKIN branding files (configure.sh)
location /mumakkin/ {
  alias /var/www/bigbluebutton-default/assets/mumakkin/;
}
NGINX
nginx -t >/dev/null 2>&1 && systemctl reload nginx
say "served at https://${HOST}/mumakkin/"

echo "== 2. Meeting interface (HTML5 client): Arabic by default, MUMAKKIN name and logo area"
touch "$HTML5"
# the YAML override file is edited with python3 (always present on Ubuntu, with PyYAML for cloud-init); no yq needed
python3 - "$HTML5" <<'PY'
import sys, json, yaml
path = sys.argv[1]
doc = yaml.safe_load(open(path, encoding="utf-8")) or {}
def put(keys, value):
    d = doc
    for k in keys[:-1]:
        if not isinstance(d.get(k), dict):
            d[k] = {}
        d = d[k]
    d[keys[-1]] = value
put(["public", "app", "defaultSettings", "application", "overrideLocale"], "ar")
put(["public", "app", "clientTitle"], "مُمكِّن الاجتماعات واللقاءات")
put(["public", "app", "appName"], "مُمكِّن الاجتماعات واللقاءات")
put(["public", "app", "branding", "displayBrandingArea"], True)
yaml.safe_dump(doc, open(path, "w", encoding="utf-8"), allow_unicode=True, sort_keys=False)
app = doc["public"]["app"]
print("  " + json.dumps({"locale": app["defaultSettings"]["application"]["overrideLocale"], "title": app["clientTitle"],
                         "branding": app["branding"]["displayBrandingArea"]}, ensure_ascii=False))
PY

echo "== 3. bbb-web: logo, first slide and Arabic welcome"
touch "$WEB"
setp() { # key value: replace the key's line in MUMAKKIN's override file, or add it
  grep -v "^$1=" "$WEB" > "$WEB.tmp" || true; printf '%s=%s\n' "$1" "$2" >> "$WEB.tmp"; mv "$WEB.tmp" "$WEB"; say "$1"; }
setp useDefaultLogo true
setp defaultLogoURL "https://${HOST}/mumakkin/logo.png"
setp beans.presentationService.defaultUploadedPresentation "https://${HOST}/mumakkin/default.pdf"
# Java properties are Latin-1: the Arabic welcome is written as \u escapes
setp defaultWelcomeMessage 'مرحبًا بكم في <b>%%CONFNAME%%</b>. للانضمام بالصوت اختر «الميكروفون»، ولا يُسجَّل الاجتماع إلا بإعلان ظاهر.'
setp defaultWelcomeMessageFooter ''

echo "== 4. Greenlight: MUMAKKIN colours (the logo is uploaded from Admin Panel > Site Settings)"
if docker ps --format '{{.Names}}' | grep -qx greenlight-v3; then
  docker exec greenlight-v3 bundle exec rails runner '
    { "PrimaryColor" => "#0e5440", "PrimaryColorLight" => "#e3f1ec", "PrimaryColorDark" => "#0a3d2f" }.each do |n, v|
      SiteSetting.joins(:setting).find_by(settings: { name: n }).update!(value: v)
      puts "  #{n}=#{v}"
    end' 2>&1 | grep -E "^  " || say "Greenlight colours not changed (see the message above)"
fi

echo "== 5. Restart and check"
bbb-conf --restart >/dev/null 2>&1 || true
sleep 20
for p in mumakkin/logo.png mumakkin/default.pdf; do say "$p -> $(curl -s -o /dev/null -w '%{http_code}' "https://${HOST}/$p")"; done
bbb-conf --check | sed -n '/Potential problems/,$p'
