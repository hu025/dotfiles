# Reading structured data from anti-bot platforms

Some platforms do not serve content to plain HTTP clients or to headless
browsers. This is the working recipe for extracting **structured data**
(titles, authors, engagement counts, media URLs) from such a site.

Worked example: Douyin (verified end-to-end on a headless Linux box).

## The three-stage pipeline

```
1. STEALTH BROWSER  ->  load the page, survive the captcha interstitial
2. INTERCEPT XHR    ->  capture the page's own signed API responses
3. PLAIN HTTP       ->  fetch media URLs with Referer + UA
```

Each stage exists because the previous one's output is required by the next.

### Stage 1 — stealth browser

Headless Chromium is detected and served a **captcha interstitial** instead of
content. The tell is the page title and a security-SDK script in the body
(Douyin: 「验证码中间页」 + `argus-csp-token`).

A stealth-patched Chromium passes. `CloakBrowser` (PyPI, MIT) patches the
automation fingerprint — `navigator.webdriver` reports `False`, plugin lists
and UA look like a real desktop browser:

```python
import cloakbrowser
ctx = cloakbrowser.launch_persistent_context(
    user_data_dir='/path/to/profile',   # persistent: keeps risk-control cookies
    headless=True,
    stealth_args=True,
    locale='zh-CN',
    timezone='Asia/Shanghai',
)
```

**A headed browser is not required.** Headless is fine once the fingerprint is
patched — the earlier "no `$DISPLAY` means no browser" conclusion was wrong.
CloakBrowser ships its own patched Chromium (146.x); install the Python package
and the binary separately (see below).

### Stage 2 — intercept the page's own XHR

**Do not construct the platform's API request yourself.** A hand-built fetch to
the detail endpoint returns:

```
403 Blocked by ArgusSecurityPlugin Sign Invalid
```

The `__ac_signature` cookie is bound to the request context, so a request you
forge has no valid signature. The page's *own* requests are already signed.
Register a response handler and read the payload it received.

**For a one-shot endpoint, use `expect_response`, not a `response` handler.**
Reading the body inside `page.on('response', ...)` is a race: the handler is
async, `resp.text()` suspends waiting for the payload, and the `context.close()`
in your `finally` can win the race →
`TargetClosedError: Response.text: Target page, context or browser has been
closed`. The result is **silently empty** — no exception reaches you, the
handler just returns. Use the context manager so the body is read while the
page is still alive:

```python
page.goto(f'https://www.site.com/video/{aid}', wait_until='domcontentloaded')
with page.expect_response(lambda r: 'aweme/detail' in r.url, timeout=45000) as info:
    page.reload(wait_until='domcontentloaded')   # the detail XHR fires LATE
det = json.loads(info.value.text())['aweme_detail']
```

Two details that make this work:
- **Match on the path, not the host.** The detail endpoint lives on a
  *different* subdomain (`www-hj.douyin.com`, not `www.douyin.com`).
- **The detail XHR fires late** — after the monitor/abtest bootstrap requests
  settle. Navigate once, then `reload()` inside the `expect_response` block so
  the wait starts *before* the request that matters.

**For a paginated feed, a `response` handler is still right** — you want every
response as it lands:

```python
def on_response(resp):
    if 'aweme' not in resp.url and 'feed' not in resp.url:
        return
    if 'json' not in resp.headers.get('content-type', ''):
        return
    body = resp.text()
    if '"aweme_list"' not in body and '"aweme_detail"' not in body:
        return
    d = json.loads(body)
    for item in (d.get('aweme_list') or []):
        det = item.get('aweme_detail') or item
        ...

page.on('response', on_response)
page.goto('https://www.site.com/', wait_until='domcontentloaded', timeout=60000)
time.sleep(10)                      # let the challenge finish
page.evaluate('() => window.scrollBy(0, 2000)')   # trigger more feed loads
```

Scroll to pull more items; the feed endpoint paginates on scroll.

**List responses withhold the media URL.** The list endpoint returns entries
whose `video.play_addr` key exists but is **null** — the platform only puts
usable playback addresses in the *detail* payload. So the flow is
list → ids → detail → media URL. Two null-shape traps in the same place:
some list entries are image/text posts where `video` is null entirely, so
`d.get('video').get('play_addr')` raises
`AttributeError: 'NoneType' object has no attribute 'get'`. Always use
`(d.get('video') or {}).get(...)`.

### Stage 3 — fetch media with plain HTTP

The captured `play_addr` / image URLs are **signed CDN URLs**. A plain HTTP
GET with the right `Referer` + `User-Agent` downloads them. **No cookies are
required** — the signature is in the URL:

```python
req = urllib.request.Request(url, headers={
    'Referer': 'https://www.site.com/',
    'User-Agent': UA,          # a real desktop UA, not a bot UA
    'Accept': '*/*',
})
data = urllib.request.urlopen(req, timeout=120).read()
```

**Do not route the bytes through the browser.** The platform's own security SDK
patches `window.fetch`, so a cross-origin CDN fetch from inside the page dies
with `TypeError: Failed to fetch` (a CORS failure caused by their hook, not by
the network). A `<video>` element is not hooked, but `<a download>` does not
fire a Playwright download event for a cross-origin link — plain HTTP is
simpler and faster than either.

Verify the result is a real media file, not an error page:
```bash
file out.mp4        # expect: ISO Media, MP4 Base Media v1
ffprobe -v error -show_entries format=duration -of default=nw=1 out.mp4
```

## Exporting cookies to a Netscape jar (if a tool needs them)

`yt-dlp --cookies` and other tools want a Netscape cookie file. The format has
a trap: **Python's `http.cookiejar` asserts `domain_specified == initial_dot`**,
so the domain column and the includeSubdomains column must agree:

| domain column | includeSubdomains |
|---|---|
| `.douyin.com` | `TRUE` |
| `douyin.com` | `FALSE` |

Writing `.domain` in the domain column with `FALSE` (or `domain` with `TRUE`)
makes cookiejar raise `AssertionError` and the tool rejects the **whole file**.

Two more rules:
- `expires` must be a future epoch. Session cookies carry `-1`; rewrite them to
  `now + 30d` or the tool skips the entry with `invalid expires at -1`.
- Skip cookies with an empty name (some platforms emit a nameless entry).

```python
include_sub = 'TRUE' if domain.startswith('.') else 'FALSE'
exp = int(c.get('expires') or 0)
if exp <= 0:
    exp = int(time.time() + 86400 * 30)
line = '\t'.join([domain, include_sub, '/',
                  'TRUE' if c.get('secure') else 'FALSE',
                  str(exp), name, value])
```

## Installing CloakBrowser's binary when the download times out

The stealth Chromium binary comes from `cloakbrowser.dev` (or the GitHub
release `CloakHQ/cloakbrowser`). Both can be unreachable. The GitHub **API
asset endpoint** works when the release download URL does not:

```bash
# 1. asset id + official sha256
curl -sS https://api.github.com/repos/CloakHQ/cloakbrowser/releases/tags/<tag> \
  | python3 -c "import sys,json;d=json.load(sys.stdin);[print(a['id'],a['name'],a['size'],a.get('digest')) for a in d['assets']]"

# 2. download through the API
curl -sSL -H 'Accept: application/octet-stream' -o cloak.tar.gz \
  https://api.github.com/repos/CloakHQ/cloakbrowser/releases/assets/<id>

# 3. verify, then unpack to the path the package expects
sha256sum cloak.tar.gz
mkdir -p ~/.cloakbrowser/chromium-<version>
tar xzf cloak.tar.gz -C ~/.cloakbrowser/chromium-<version>
chmod +x ~/.cloakbrowser/chromium-<version>/chrome
```

The expected path comes from the package itself:
```python
from cloakbrowser.config import PLATFORM_CHROMIUM_VERSIONS, get_binary_path, get_platform_tag
get_binary_path(PLATFORM_CHROMIUM_VERSIONS[get_platform_tag()])
```

**Parallel range download** when a single connection is throttled (see the
parallel-download section in the parent SKILL.md).

## Logging in with a QR code when the login popup will not cooperate

Sites that log in by QR render the code in a modal popup. **The popup is the
unreliable part** — it may not open at all on a fresh profile, and on a
profile that already holds a `passport_csrf_token` it may not re-request a
code. The **API that produces the code is the reliable part**.

Call the QR endpoint from inside the page's own JS context, so it inherits the
`sec_ts` / `msToken` / `a_bogus` parameters the page's signer computes. Hand-
rolled `curl` calls fail with 「缺少参数」 or 「该应用无权限」 because those
signed parameters are missing.

```python
res = page.evaluate("""async () => {
    const u = 'https://www.site.com/passport/web/get_qrcode/'
        + '?aid=6383&account_app_language=zh&language=zh'
        + '&is_from_ttaccountsdk=1&need_short_url=true&need_logo=false'
        + '&is_new_login=1&p_ui=2.4.14-beta.4&account_sdk_source=web'
        + '&next=' + encodeURIComponent(location.href);
    const r = await fetch(u, {credentials: 'include'});
    return {status: r.status, body: await r.text()};
}""")
data = json.loads(res['body'])['data']
qr_b64 = data['qrcode']          # base64 PNG, no data: prefix
token  = data['token']
expires = data['expire_time']    # ~60 seconds
```

Notes:
- **Use an absolute URL.** A relative one fails with
  `TypeError: Failed to parse URL from /passport/...` when the page is
  `about:blank`.
- **Do not truncate the response body** before parsing — the `copywriting`
  field contains escaped JSON and a cut string fails to parse.
- **The QR is valid for about a minute.** A long-lived watcher must refresh it:
  watch the poll endpoint's `status` for `expired`, then re-request.
- Send the image to the user and let them scan it with the phone app. Poll the
  companion endpoint (`check_qrconnect` / `check_qrconnect`-style) for the
  transition `new` → `scanned` → `confirmed`, then persist the session cookies.

### Prefer an on-demand generator over a background refresher

A QR with a ~60 s TTL is a bad fit for a background refresher, for two
reasons, both observed:

- **The page does not re-request a code on its own.** After the first code
  expires, the poll endpoint reports `expired` and the page sits idle — no new
  `get_qrcode` call fires. A watcher that only listens for responses will
  never capture a second code; it has to actively reload the page (and the
  reload can miss the popup entirely, leaving it with nothing to write).
- **Every refresh is a race with the user's attention.** Sending a code that
  was minted 50 seconds ago wastes their attempt.

The reliable shape is: a small script that mints a code and prints its path
(≈20 s end-to-end), invoked *when the user says they are ready to scan*, plus
a separate long-lived watcher that only polls for the scan result.

```bash
# on demand: writes login_qr.png + login_qr.png.meta.json (token, expiry)
python3 scripts/fetch_login_qr.py --out ~/.hermes/cache/login_qr.png
```

Because the TTL is one minute, tell the user the deadline explicitly
("valid until HH:MM:SS") rather than sending the image and going quiet.

### The generator and the watcher must use different browser profiles

Two chromium instances on the same profile directory cannot coexist: the
second launch dies with

```
Failed to create a ProcessSingleton for your profile directory.
This usually means that the profile is already in use by another instance of Chromium.
```

There may be no other instance — the previous holder was killed and left the
lock behind — so check the pid inside `SingletonLock` before assuming a live
peer. But when the generator and the watcher genuinely need to run at the
same time, give them **separate profile directories** instead of fighting
over the lock. This is safe because the QR token is issued by the server and
is not bound to a browser profile: the generator's token is valid for the
watcher's poll request.

| Role | Profile | Writes |
|---|---|---|
| generator | `…/site-qr-profile` | the PNG + a `*.meta.json` holding the token and expiry |
| watcher | `…/site-login-profile` | the session cookies once the scan is confirmed |

Have the generator persist the token to a sidecar file; the watcher reads it
from there rather than trying to share a profile.

## Keeping a stealth browser alive across a long wait

Two failure modes bite when a browser has to sit and wait for a human:

- **A killed run leaves `SingletonLock` behind**, and the next launch fails
  with `Failed to create a ProcessSingleton for your profile directory`. The
  message blames another instance, but there may be none. Check whether the
  pid inside the lock file is still alive; if it is not, delete
  `SingletonLock`, `SingletonCookie` and `SingletonSocket` and relaunch.
- **The node helper behind Playwright dies with `EPIPE`** when your own stdout
  pipe closes (a `timeout` wrapper expiring, or a terminal session being torn
  down): `Error: write EPIPE ... Emitted 'error' event on Socket instance`.
  Ignore `SIGPIPE` in the parent and set `NODE_OPTIONS=--no-warnings` so the
  browser keeps running instead of taking the whole script down.

For a wait that must outlive the shell that started it, run it under a
`systemd --user` unit with `Restart=always` and `StandardOutput=append:<file>`
rather than a bare background job.

## Checklist before declaring it impossible

- [ ] Does plain headless Chromium get a captcha interstitial? (→ needs stealth)
- [ ] Does a hand-built API request get a signature error? (→ intercept XHR)
- [ ] Is a headed browser actually available? (headless + patched fingerprint is enough)
- [ ] Is the media fetch failing in-page but working outside it? (→ plain HTTP)
- [ ] Did the payload come back empty with no error? (→ `expect_response`, not a `response` handler)
- [ ] Does a second browser on the same profile die with `ProcessSingleton`? (→ separate profiles)
- [ ] Is a short-TTL artifact (QR code) being refreshed by a background loop? (→ mint on demand)
