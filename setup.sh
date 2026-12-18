#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
repo=alx/samui-punch-board
remote=https://github.com/$repo.git
for tool in python3 git gh ffmpeg systemctl; do command -v "$tool" >/dev/null || { echo "Missing $tool"; exit 1; }; done
[[ $(gh api user --jq .login) == alx ]] || { echo 'Run gh auth login as alx'; exit 1; }
python3 -m venv .venv
.venv/bin/python -m pip install -U -r requirements.txt
mkdir -p .state
if [[ ! -e .git ]]; then git init -b main; fi
configure(){
 git config user.name "Punch Board"
 git config user.email "373+alx@users.noreply.github.com"
 git config credential.https://github.com.helper '!gh auth git-credential'
}
configure
if ! git remote get-url origin >/dev/null 2>&1; then
 if [[ ! -f .state/created ]]; then
   gh repo create "$repo" --public --description "Koh Samui punch machine leaderboard"
   touch .state/created
 fi
 git remote add origin "$remote"
fi
[[ $(git remote get-url origin) == "$remote" && $(git branch --show-current) == main ]] || exit 1
git add .gitignore README.md collector.py requirements.txt setup.sh test_board.py web
if ! git diff --cached --quiet; then git commit -m 'Install stream collector and static leaderboard'; fi
git push -u origin main
if [[ ! -d site/.git ]]; then
 if git ls-remote --exit-code origin refs/heads/gh-pages >/dev/null; then
   echo 'Existing remote gh-pages branch. Restore the original checkout before continuing.'; exit 1
 fi
 mkdir -p site
 git init -b gh-pages site
fi
(
 cd site
 configure
 git remote get-url origin >/dev/null 2>&1 || git remote add origin "$remote"
 [[ $(git remote get-url origin) == "$remote" && $(git branch --show-current) == gh-pages ]] || exit 1
 cp ../web/{.nojekyll,*.js,*.css,*.html,*.svg,*.ttf,OFL.txt,cam.webp} .
 if [[ ! -f scores.json ]]; then cp ../web/scores.json .; fi
 git add .nojekyll *.js *.css *.html *.svg *.ttf OFL.txt cam.webp scores.json
 if ! git diff --cached --quiet; then git commit -m 'Publish Punch Board'; fi
 git push -u origin gh-pages
)
if ! gh api "repos/$repo/pages" >/dev/null 2>&1; then
 gh api -X POST "repos/$repo/pages" -f 'source[branch]=gh-pages' -f 'source[path]=/' >/dev/null
fi
mkdir -p "$HOME/.config/systemd/user"
touch .state/options
cat > "$HOME/.config/systemd/user/punch-board.service" <<UNIT
[Unit]
Description=Koh Samui punch score collector
After=network-online.target

[Service]
WorkingDirectory=$PWD
Environment="PATH=$PATH"
EnvironmentFile=-$PWD/.state/options
ExecStart="$PWD/.venv/bin/python" "$PWD/collector.py" --push \$OPTIONS
Restart=always
RestartSec=20
TimeoutStopSec=15
UMask=0077

[Install]
WantedBy=default.target
UNIT
systemctl --user daemon-reload
systemctl --user enable punch-board.service
systemctl --user restart punch-board.service
gh api "repos/$repo/pages" --jq .html_url
journalctl --user -u punch-board -n 8 --no-pager
