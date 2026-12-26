#!/usr/bin/env bash
# Usage: sync.sh SOURCE_CHECKOUT TARGET_CHECKOUT REPOSITORY
# Copies the product registry into one consumer and opens or updates its pull request.
set -euo pipefail

source_dir=$(realpath "$1")
target_dir=$(realpath "$2")
repo=$3
branch=portfolio/web-registry-sync

read -r stamp sha < <(git -C "$source_dir" log -1 --date=format:%Y%m%d --format='%cd %h' --abbrev=7 -- portfolio/web.json)
cd "$target_dir"

case "$repo" in
  biziops/brand-assets)
    cp "$source_dir/portfolio/web.json" dist/portfolio/v1/web.json
    node scripts/sync-portfolio.mjs
    if ! git diff --quiet -- src; then
      release="$stamp-$sha"
      for component in navigator footer; do
        mkdir -p "dist/$component/$release"
        cp "src/re8ch-$component.css" "src/re8ch-$component.js" "dist/$component/$release/"
      done
      RELEASE=$release perl -0pi -e \
        's/(latest immutable release exactly matches[^\n]*\n\s*const version = \x27)[^\x27]+/$1$ENV{RELEASE}/ or die "release marker missing\n"' \
        tests/shared-components.test.mjs
    fi
    node --test tests/portfolio.test.mjs tests/contact-locales.test.mjs tests/shared-components.test.mjs
    ;;
  biziops/re8ch-corporate-site)
    cp "$source_dir/portfolio/web.json" worker/portfolio.json
    node --test worker/*.test.js
    ;;
  *)
    echo "Unknown consumer: $repo" >&2
    exit 1
    ;;
esac

git add -A
if git diff --cached --quiet; then
  echo "$repo already matches the registry"
  exit 0
fi
git diff --cached --stat
[[ "${DRY_RUN:-false}" == true ]] && exit 0

if git fetch --quiet --depth 1 origin "$branch" 2>/dev/null \
  && [[ "$(git rev-parse 'FETCH_HEAD^{tree}')" == "$(git write-tree)" ]]; then
  echo "$branch already holds this change"
else
  git -c user.name='re8ch-enterprise-delivery[bot]' \
    -c user.email='re8ch-enterprise-delivery[bot]@users.noreply.github.com' \
    commit --quiet -m "Sync product registry (re8ch/product-portfolio@$sha)"
  git push --force origin "HEAD:refs/heads/$branch"
fi

body="Generated from \`portfolio/web.json\` at re8ch/product-portfolio@$sha. Change \`portfolio/products.yaml\` there, not these files."
number=$(gh api "repos/$repo/pulls?head=${repo%%/*}:$branch&state=open" --jq '.[0].number // empty')
if [[ -n "$number" ]]; then
  gh api --method PATCH "repos/$repo/pulls/$number" -f body="$body" --jq .html_url
else
  gh api "repos/$repo/pulls" -f title='Sync product registry' -f head="$branch" -f base=main -f body="$body" --jq .html_url
fi
