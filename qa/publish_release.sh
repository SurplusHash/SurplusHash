#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail

archive="surplushash-$VERSION-bundle-v2.tar.gz"
signature="$archive.asc"
endpoint="repos/$GH_REPO/releases"

# Never retry a write: a failed response may still have created the object.
payload=$(jq -n --arg tag "$TAG" --arg commit "$GITHUB_SHA" \
  --arg title "SurplusHash $TAG" --rawfile notes "$OUTPUT/release-notes.md" \
  '{tag_name: $tag, target_commitish: $commit, name: $title, body: $notes, draft: true, prerelease: true}')
created=$(gh api --method POST "$endpoint" --input - <<< "$payload")
id=$(jq -er 'select(.draft == true) | .id | select(type == "number" and . > 0 and floor == .)' <<< "$created")
echo "Created draft release ID $id for $TAG"
upload_template=$(jq -er '.upload_url | select(type == "string")' <<< "$created")
expected_upload="https://uploads.github.com/repos/$GH_REPO/releases/$id/assets"
if [[ "$upload_template" != "$expected_upload{?name,label}" ]]; then
  echo "Unexpected upload URL for release $id; refusing to send credentials." >&2
  exit 1
fi
upload_url=${upload_template%\{\?name,label\}}
: "${GH_TOKEN:?GH_TOKEN is required to upload release assets}"
for asset in "$archive" "$signature"; do
  http_code=$(curl --disable --fail-with-body --silent --show-error --proto '=https' \
    --connect-timeout 10 --max-time 120 --request POST \
    --header "Authorization: Bearer $GH_TOKEN" \
    --header 'Content-Type: application/octet-stream' \
    --data-binary "@$OUTPUT/$asset" --output /dev/null --write-out '%{http_code}' \
    "$upload_url?name=$asset")
  if [[ "$http_code" != 201 ]]; then
    echo "Asset upload for $asset returned HTTP $http_code; expected 201." >&2
    exit 1
  fi
done

validate_release() {
  jq -e --arg tag "$TAG" --arg archive "$archive" --arg signature "$signature" \
    --arg archive_hash "sha256:$(sha256sum "$OUTPUT/$archive" | cut -d ' ' -f1)" \
    --arg signature_hash "sha256:$(sha256sum "$OUTPUT/$signature" | cut -d ' ' -f1)" \
    --argjson id "$id" --argjson draft "$1" '
      .id == $id and .tag_name == $tag and .draft == $draft and .prerelease == true
      and ([.assets[] | [.name, .state, .digest]] | sort) ==
        ([[$archive, "uploaded", $archive_hash], [$signature, "uploaded", $signature_hash]] | sort)
    ' > /dev/null
}

# GitHub may briefly return a missing release or incomplete asset metadata.
wait_for_release() {
  local expected=$1 attempt response
  for attempt in 1 2 3 4 5; do
    if response=$(gh api "$endpoint/$id") && validate_release "$expected" <<< "$response"; then
      printf '%s\n' "$response"
      return 0
    fi
    echo "Release $id is not yet visible with the expected assets (attempt $attempt/5)." >&2
    if (( attempt < 5 )); then sleep 3; fi
  done
  echo "Release $id did not reach the expected state; inspect it manually." >&2
  return 1
}

wait_for_release true > /dev/null
# Recheck the exact signed tag immediately before publication.
ref="refs/tags/$TAG"
upstream="https://github.com/$GH_REPO.git"
printf -v expected '%s\t%s\n%s\t%s' "$(git rev-parse "$ref")" "$ref" "$GITHUB_SHA" "$ref^{}"
test "$(git ls-remote "$upstream" "$ref" "$ref^{}")" = "$expected"
gh api --method PATCH "$endpoint/$id" -F draft=false > /dev/null
published=$(wait_for_release false)
jq -er '.html_url, (.assets[].name)' <<< "$published"
