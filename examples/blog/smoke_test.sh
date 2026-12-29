#!/usr/bin/env bash
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"
TOKEN="${BLOG_API_TOKEN:-}"

if [[ -z "$TOKEN" ]]; then
  echo "ERROR: BLOG_API_TOKEN must be set" >&2
  exit 1
fi

TMP_BODY="$(mktemp)"
TMP_HEADERS="$(mktemp)"
trap 'rm -f "$TMP_BODY" "$TMP_HEADERS"' EXIT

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

assert_json() {
  local expr="$1"
  local label="$2"
  if ! python3 -c "import json, sys; data = json.load(open(sys.argv[1])); assert ($expr), f'Assertion failed: {data}'" "$TMP_BODY"; then
    echo "FAIL [$label]" >&2
    exit 1
  fi
  echo "PASS [$label]"
}

json_field() {
  python3 -c "import json, sys; data = json.load(open(sys.argv[1])); print(data[sys.argv[2]])" "$TMP_BODY" "$1"
}

echo "Running smoke tests against ${BASE_URL}"

request POST /posts -H "Content-Type: application/json" -d '{"title":"No auth","body":"Body","author":"Alice"}'
assert_status 401 "POST /posts without token"

request POST /posts -H "Authorization: Bearer wrong-token" -H "Content-Type: application/json" -d '{"title":"Bad auth","body":"Body","author":"Alice"}'
assert_status 401 "POST /posts with invalid token"

request POST /posts -H "Authorization: Bearer ${TOKEN}" -H "Content-Type: application/json" -d '{invalid json'
assert_status 422 "POST /posts with invalid JSON"

request POST /posts -H "Authorization: Bearer ${TOKEN}" -H "Content-Type: application/json" -d '{"title":"Missing fields"}'
assert_status 422 "POST /posts with missing required fields"

request POST /posts -H "Authorization: Bearer ${TOKEN}" -H "Content-Type: application/json" -d '{"title":"   ","body":"Body","author":"Alice"}'
assert_status 422 "POST /posts with blank title"

request POST /posts -H "Authorization: Bearer ${TOKEN}" -H "Content-Type: application/json" \
  -d '{"title":"First Post","body":"Hello world","author":"Alice"}'
assert_status 201 "POST /posts create #1"
assert_json "data['title'] == 'First Post' and data['author'] == 'Alice' and data['id'] > 0" "create #1 payload"
ID1="$(json_field id)"

request POST /posts -H "Authorization: Bearer ${TOKEN}" -H "Content-Type: application/json" \
  -d '{"title":"Second '\'' OR 1=1; DROP TABLE posts; --","body":"Escaped \\\\ text","author":"Bob"}'
assert_status 201 "POST /posts create #2 (special chars)"
ID2="$(json_field id)"

request POST /posts -H "Authorization: Bearer ${TOKEN}" -H "Content-Type: application/json" \
  -d '{"title":"Third Post","body":"Pagination check","author":"Carol"}'
assert_status 201 "POST /posts create #3"
ID3="$(json_field id)"

request GET "/posts/${ID1}"
assert_status 200 "GET /posts/{id} existing"
assert_json "data['id'] == ${ID1} and data['title'] == 'First Post'" "GET /posts/{id} payload"

request GET "/posts/${ID2}"
assert_status 200 "GET /posts/{id} special chars intact"
assert_json "\"DROP TABLE posts\" in data['title']" "special chars preserved"

request GET /posts/999999999
assert_status 404 "GET /posts/{id} not found"

request GET /posts/not-a-number
assert_status 422 "GET /posts/{id} non-integer id"

request GET "/posts?page=0"
assert_status 422 "GET /posts invalid page=0"

request GET "/posts?page_size=101"
assert_status 422 "GET /posts invalid page_size=101"

request GET "/posts?page=1&page_size=2"
assert_status 200 "GET /posts page 1"
assert_json "len(data['items']) == 2 and data['total'] >= 3 and data['page'] == 1 and data['page_size'] == 2 and data['has_next'] is True" "page 1 metadata"

request GET "/posts?page=2&page_size=2"
assert_status 200 "GET /posts page 2"
assert_json "len(data['items']) >= 1 and data['page'] == 2" "page 2 metadata"

request PATCH "/posts/${ID1}" -H "Content-Type: application/json" -d '{"title":"Unauthorized"}'
assert_status 401 "PATCH /posts/{id} without token"

request PATCH "/posts/${ID1}" -H "Authorization: Bearer ${TOKEN}" -H "Content-Type: application/json" -d '{}'
assert_status 422 "PATCH /posts/{id} empty body"

request PATCH "/posts/${ID1}" -H "Authorization: Bearer ${TOKEN}" -H "Content-Type: application/json" -d '{"title":"First Post (Edited)"}'
assert_status 200 "PATCH /posts/{id} partial update"
assert_json "data['title'] == 'First Post (Edited)' and data['body'] == 'Hello world' and data['author'] == 'Alice'" "PATCH preserved untouched fields"

request PATCH /posts/999999999 -H "Authorization: Bearer ${TOKEN}" -H "Content-Type: application/json" -d '{"title":"Ghost"}'
assert_status 404 "PATCH /posts/{id} not found"

request PUT "/posts/${ID1}" -H "Content-Type: application/json" -d '{"title":"Unauthorized","body":"B","author":"A"}'
assert_status 401 "PUT /posts/{id} without token"

request PUT "/posts/${ID1}" -H "Authorization: Bearer ${TOKEN}" -H "Content-Type: application/json" \
  -d '{"title":"First Post (Replaced)","body":"New body","author":"Alice Updated"}'
assert_status 200 "PUT /posts/{id} full replace"
assert_json "data['title'] == 'First Post (Replaced)' and data['body'] == 'New body' and data['author'] == 'Alice Updated'" "PUT updated all fields"

request PUT /posts/999999999 -H "Authorization: Bearer ${TOKEN}" -H "Content-Type: application/json" \
  -d '{"title":"Ghost","body":"B","author":"A"}'
assert_status 404 "PUT /posts/{id} not found"

request DELETE "/posts/${ID1}"
assert_status 401 "DELETE /posts/{id} without token"

request DELETE "/posts/${ID1}" -H "Authorization: Bearer ${TOKEN}"
assert_status 204 "DELETE /posts/{id} #1"

request GET "/posts/${ID1}"
assert_status 404 "GET deleted post returns 404"

request DELETE "/posts/${ID1}" -H "Authorization: Bearer ${TOKEN}"
assert_status 404 "DELETE already-deleted post returns 404"

request DELETE "/posts/${ID2}" -H "Authorization: Bearer ${TOKEN}"
assert_status 204 "DELETE /posts/{id} #2 cleanup"

request DELETE "/posts/${ID3}" -H "Authorization: Bearer ${TOKEN}"
assert_status 204 "DELETE /posts/{id} #3 cleanup"

echo "All smoke tests passed!"
