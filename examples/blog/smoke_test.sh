#!/usr/bin/env bash
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"
RUN_ID="$(date +%s)-$$"

TMP_BODY="$(mktemp)"
TMP_HEADERS="$(mktemp)"
TMP_PARALLEL="$(mktemp)"
trap 'rm -f "$TMP_BODY" "$TMP_HEADERS" "$TMP_PARALLEL"' EXIT

STATUS=""
request() {
  local method="$1"
  local path="$2"
  shift 2
  STATUS=$(curl -sS -D "$TMP_HEADERS" -o "$TMP_BODY" -w "%{http_code}" -X "$method" "${BASE_URL}${path}" "$@")
}

assert_status() {
  local expected="$1"
  local label="$2"
  if [[ "$STATUS" != "$expected" ]]; then
    echo "FAIL [$label]: expected HTTP $expected, got $STATUS" >&2
    cat "$TMP_BODY" >&2
    echo >&2
    exit 1
  fi
  echo "PASS [$label]: HTTP $STATUS"
}

assert_header() {
  local header_regex="$1"
  local label="$2"
  if ! grep -iqE "$header_regex" "$TMP_HEADERS"; then
    echo "FAIL [$label]: header matching '$header_regex' not found" >&2
    cat "$TMP_HEADERS" >&2
    exit 1
  fi
  echo "PASS [$label]"
}

assert_json() {
  local expr="$1"
  local label="$2"
  if ! python3 -c "import json, sys; data = json.load(open(sys.argv[1])); assert ($expr), f'Assertion failed: {data}'" "$TMP_BODY"; then
    echo "FAIL [$label]" >&2
    exit 1
  fi
  echo "PASS [$label]"
}

# Sends 40 requests at once. "{}" in the path and body is a number from 1 to 40.
parallel() {
  local expected="$1" label="$2" method="$3" path="$4" body="$5"
  seq 40 | xargs -P 40 -I '{}' curl -sS -o /dev/null -w '%{http_code}\n' -X "$method" "${BASE_URL}${path}" \
    -H "Authorization: Bearer ${ALICE_TOKEN}" -H "Content-Type: application/json" -d "$body" >"$TMP_PARALLEL"
  if [[ "$(grep -c "^${expected}$" "$TMP_PARALLEL")" != 40 ]]; then
    echo "FAIL [$label]: expected HTTP $expected 40 times, got:" >&2
    sort "$TMP_PARALLEL" | uniq -c >&2
    exit 1
  fi
  echo "PASS [$label]: 40 x HTTP $expected"
}

json_field() {
  python3 -c "import json, sys; data = json.load(open(sys.argv[1])); print(data[sys.argv[2]])" "$TMP_BODY" "$1"
}

echo "Running smoke tests against ${BASE_URL} (run ${RUN_ID})"

request GET /health
assert_status 200 "GET /health"
assert_json "data['status'] == 'ok' and data['database'] == 'connected'" "health payload"

ALICE_USER="alice-${RUN_ID}"
BOB_USER="bob-${RUN_ID}"

request POST /authors -H "Content-Type: application/json" \
  -d "{\"username\":\"${ALICE_USER}\",\"display_name\":\"Alice Doe\",\"bio\":\"Compiler notes\"}"
assert_status 201 "POST /authors create Alice"
assert_json "data['username'] == '${ALICE_USER}' and data['bio'] == 'Compiler notes' and len(data['api_token']) > 10" "Alice payload"
ALICE_ID="$(json_field id)"
ALICE_TOKEN="$(json_field api_token)"

request POST /authors -H "Content-Type: application/json" \
  -d "{\"username\":\"${BOB_USER}\",\"display_name\":\"Bob Smith\"}"
assert_status 201 "POST /authors create Bob"
assert_json "data['username'] == '${BOB_USER}' and data['bio'] is None" "Bob payload"
BOB_ID="$(json_field id)"
BOB_TOKEN="$(json_field api_token)"

request POST /authors -H "Content-Type: application/json" \
  -d "{\"username\":\"${ALICE_USER}\",\"display_name\":\"Duplicate Alice\"}"
assert_status 409 "POST /authors duplicate username"

request POST /authors -H "Content-Type: application/json" \
  -d '{"username":"   ","display_name":"Blank"}'
assert_status 422 "POST /authors blank username"

LONG="$(printf 'x%.0s' {1..161})"
request POST /authors -H "Content-Type: application/json" \
  -d "{\"username\":\"${LONG:0:65}\",\"display_name\":\"Long\"}"
assert_status 422 "POST /authors username over 64 characters"

request GET "/authors/${ALICE_ID}"
assert_status 200 "GET /authors/{id} existing"
assert_json "data['id'] == ${ALICE_ID} and 'api_token' not in data and data['post_count'] == 0" "GET /authors/{id} payload"

request GET /authors/999999999
assert_status 404 "GET /authors/{id} not found"

request POST /posts -H "Content-Type: application/json" \
  -d "{\"slug\":\"no-auth-${RUN_ID}\",\"title\":\"No auth\",\"body\":\"Body\"}"
assert_status 401 "POST /posts without token"
assert_header "^www-authenticate:[[:space:]]*Bearer" "401 WWW-Authenticate header"

request POST /posts -H "Authorization: Bearer wrong-token" -H "Content-Type: application/json" \
  -d "{\"slug\":\"bad-auth-${RUN_ID}\",\"title\":\"Bad auth\",\"body\":\"Body\"}"
assert_status 401 "POST /posts with invalid token"

request POST /posts -H "Authorization: Bearer ${ALICE_TOKEN}" -H "Content-Type: application/json" \
  -d '{invalid json'
assert_status 422 "POST /posts with invalid JSON"

request POST /posts -H "Authorization: Bearer ${ALICE_TOKEN}" -H "Content-Type: application/json" \
  -d '{"title":"Missing slug and body"}'
assert_status 422 "POST /posts with missing required fields"

request POST /posts -H "Authorization: Bearer ${ALICE_TOKEN}" -H "Content-Type: application/json" \
  -d "{\"slug\":\"blank-${RUN_ID}\",\"title\":\"   \",\"body\":\"Body\"}"
assert_status 422 "POST /posts with blank title"

request POST /posts -H "Authorization: Bearer ${ALICE_TOKEN}" -H "Content-Type: application/json" \
  -d "{\"slug\":\"${LONG}\",\"title\":\"Long\",\"body\":\"Body\"}"
assert_status 422 "POST /posts slug over 160 characters"

SLUG1="first-post-${RUN_ID}"
SLUG2="second-post-${RUN_ID}"
SLUG3="third-post-${RUN_ID}"
TAG_RUN="run-${RUN_ID}"

request POST /posts -H "Authorization: Bearer ${ALICE_TOKEN}" -H "Content-Type: application/json" \
  -d "{\"slug\":\"${SLUG1}\",\"title\":\"First Post\",\"body\":\"Hello compiled world\",\"published\":true,\"tags\":[\"Python\",\"MySQL\",\"mysql\",\"${TAG_RUN}\"]}"
assert_status 201 "POST /posts create #1"
assert_json "data['slug'] == '${SLUG1}' and data['author']['username'] == '${ALICE_USER}' and data['published'] is True and data['published_at'] is not None and data['tags'] == sorted(['mysql', 'python', '${TAG_RUN}'])" "create #1 payload"
ID1="$(json_field id)"

request POST /posts -H "Authorization: Bearer ${ALICE_TOKEN}" -H "Content-Type: application/json" \
  -d "{\"slug\":\"${SLUG2}\",\"title\":\"Second ' OR 1=1; DROP TABLE posts; --\",\"body\":\"Literal 100%_match_${RUN_ID} and \\\\ slash\",\"published\":false,\"tags\":[\"${TAG_RUN}\"]}"
assert_status 201 "POST /posts create #2 (special chars + draft)"
assert_json "data['published'] is False and data['published_at'] is None" "create #2 draft"
ID2="$(json_field id)"

request POST /posts -H "Authorization: Bearer ${BOB_TOKEN}" -H "Content-Type: application/json" \
  -d "{\"slug\":\"${SLUG3}\",\"title\":\"Third Post\",\"body\":\"Pagination and SQL check\",\"published\":true,\"tags\":[\"sql\",\"${TAG_RUN}\"]}"
assert_status 201 "POST /posts create #3 (Bob)"
ID3="$(json_field id)"

request POST /posts -H "Authorization: Bearer ${BOB_TOKEN}" -H "Content-Type: application/json" \
  -d "{\"slug\":\"${SLUG1}\",\"title\":\"Dup\",\"body\":\"Dup\"}"
assert_status 409 "POST /posts duplicate slug"

request GET /authors
assert_status 200 "GET /authors list"
assert_json "any(a['id'] == ${ALICE_ID} and a['post_count'] == 2 for a in data) and any(a['id'] == ${BOB_ID} and a['post_count'] == 1 for a in data)" "authors post_count via LEFT JOIN"

request GET "/posts/${ID1}"
assert_status 200 "GET /posts/{id} existing"
assert_json "data['id'] == ${ID1} and data['author']['id'] == ${ALICE_ID}" "GET /posts/{id} payload"

request GET "/posts/${ID2}"
assert_status 200 "GET /posts/{id} special chars intact"
assert_json "\"DROP TABLE posts\" in data['title'] and '100%_match_${RUN_ID}' in data['body']" "special chars preserved"

request GET /posts/999999999
assert_status 404 "GET /posts/{id} not found"

request GET /posts/not-a-number
assert_status 422 "GET /posts/{id} non-integer id"

request GET "/posts?page=0"
assert_status 422 "GET /posts invalid page=0"

request GET "/posts?per_page=101"
assert_status 422 "GET /posts invalid per_page=101"

request GET "/posts?tag=${TAG_RUN}&page=1&per_page=2"
assert_status 200 "GET /posts page 1"
assert_json "len(data['items']) == 2 and data['total'] == 3 and data['page'] == 1 and data['per_page'] == 2 and data['pages'] == 2" "page 1 metadata"

request GET "/posts?tag=${TAG_RUN}&page=2&per_page=2"
assert_status 200 "GET /posts page 2"
assert_json "len(data['items']) == 1 and data['page'] == 2" "page 2 metadata"

request GET "/posts?tag=${TAG_RUN}&published=true"
assert_status 200 "GET /posts filter published=true"
assert_json "data['total'] == 2" "published filter count"

request GET "/posts?author_id=${ALICE_ID}&published=false"
assert_status 200 "GET /posts filter author_id + published=false"
assert_json "data['total'] == 1 and data['items'][0]['id'] == ${ID2}" "author+draft filter"

request GET "/posts?q=100%25_match_${RUN_ID}"
assert_status 200 "GET /posts literal LIKE wildcard escaping"
assert_json "data['total'] == 1 and data['items'][0]['id'] == ${ID2}" "LIKE wildcard escaped match"

request GET "/posts?q=100X_match_${RUN_ID}"
assert_status 200 "GET /posts LIKE wildcard does not over-match"
assert_json "data['total'] == 0" "LIKE wildcard non-match"

request PATCH "/posts/${ID1}" -H "Content-Type: application/json" -d '{"title":"Unauthorized"}'
assert_status 401 "PATCH /posts/{id} without token"

request PATCH "/posts/${ID1}" -H "Authorization: Bearer ${BOB_TOKEN}" -H "Content-Type: application/json" -d '{"title":"Hijack"}'
assert_status 403 "PATCH /posts/{id} wrong owner"

request PATCH "/posts/${ID2}" -H "Authorization: Bearer ${ALICE_TOKEN}" -H "Content-Type: application/json" \
  -d "{\"title\":\"Second Post (Published)\",\"published\":true,\"tags\":[\"released\",\"${TAG_RUN}\"]}"
assert_status 200 "PATCH /posts/{id} partial update + tags + publish"
assert_json "data['title'] == 'Second Post (Published)' and data['published'] is True and data['published_at'] is not None and data['tags'] == sorted(['released', '${TAG_RUN}'])" "PATCH updated fields"

request PATCH /posts/999999999 -H "Authorization: Bearer ${ALICE_TOKEN}" -H "Content-Type: application/json" -d '{"title":"Ghost"}'
assert_status 404 "PATCH /posts/{id} not found"

request POST "/posts/${ID1}/comments" -H "Content-Type: application/json" -d '{"body":"No auth"}'
assert_status 401 "POST /posts/{id}/comments without token"

request POST "/posts/${ID1}/comments" -H "Authorization: Bearer ${BOB_TOKEN}" -H "Content-Type: application/json" -d '{"body":"Great post!"}'
assert_status 201 "POST /posts/{id}/comments create #1 (Bob)"
assert_json "data['author']['username'] == '${BOB_USER}' and data['body'] == 'Great post!'" "comment #1 payload"
CID1="$(json_field id)"

request POST "/posts/${ID1}/comments" -H "Authorization: Bearer ${ALICE_TOKEN}" -H "Content-Type: application/json" -d '{"body":"Thanks!"}'
assert_status 201 "POST /posts/{id}/comments create #2 (Alice)"
CID2="$(json_field id)"

request POST "/posts/999999999/comments" -H "Authorization: Bearer ${ALICE_TOKEN}" -H "Content-Type: application/json" -d '{"body":"Ghost"}'
assert_status 404 "POST /posts/{id}/comments missing post (FK 1452)"

request GET "/posts/${ID1}/comments?page=1&per_page=1"
assert_status 200 "GET /posts/{id}/comments paginated"
assert_json "data['total'] == 2 and len(data['items']) == 1 and data['pages'] == 2" "comments pagination"

request DELETE "/posts/${ID1}/comments/${CID1}"
assert_status 401 "DELETE comment without token"

request DELETE "/posts/${ID1}/comments/${CID1}" -H "Authorization: Bearer ${ALICE_TOKEN}"
assert_status 204 "DELETE comment by post owner"

request DELETE "/posts/${ID1}/comments/${CID1}" -H "Authorization: Bearer ${ALICE_TOKEN}"
assert_status 404 "DELETE already-deleted comment"

request DELETE "/posts/${ID1}"
assert_status 401 "DELETE /posts/{id} without token"

request DELETE "/posts/${ID1}" -H "Authorization: Bearer ${BOB_TOKEN}"
assert_status 403 "DELETE /posts/{id} wrong owner"

request DELETE "/posts/${ID1}" -H "Authorization: Bearer ${ALICE_TOKEN}"
assert_status 204 "DELETE /posts/{id} #1"

request GET "/posts/${ID1}"
assert_status 404 "GET deleted post returns 404"

request DELETE "/posts/${ID1}" -H "Authorization: Bearer ${ALICE_TOKEN}"
assert_status 404 "DELETE already-deleted post returns 404"

request DELETE "/posts/${ID2}" -H "Authorization: Bearer ${ALICE_TOKEN}"
assert_status 204 "DELETE /posts/{id} #2 cleanup"

request DELETE "/posts/${ID3}" -H "Authorization: Bearer ${BOB_TOKEN}"
assert_status 204 "DELETE /posts/{id} #3 cleanup"

parallel 201 "POST /posts with a new tag each" POST /posts \
  "{\"slug\":\"new-{}-${RUN_ID}\",\"title\":\"T\",\"body\":\"B\",\"tags\":[\"new-{}-${RUN_ID}\"]}"
parallel 201 "POST /posts with shared tags" POST /posts \
  "{\"slug\":\"shared-{}-${RUN_ID}\",\"title\":\"T\",\"body\":\"B\",\"tags\":[\"a-${RUN_ID}\",\"b-${RUN_ID}\"]}"
parallel 201 "POST /posts without tags" POST /posts \
  "{\"slug\":\"none-{}-${RUN_ID}\",\"title\":\"T\",\"body\":\"B\"}"

request GET "/posts?author_id=${ALICE_ID}&q=T&per_page=1"
assert_json "data['total'] == 120" "all parallel posts saved"
request GET "/posts?tag=b-${RUN_ID}&per_page=1"
assert_json "data['total'] == 40" "all shared tags saved"

echo "All smoke tests passed!"
