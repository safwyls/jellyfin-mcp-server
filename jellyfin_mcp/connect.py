"""The /connect page: people sign in with Jellyfin Quick Connect and get a personal MCP link.

Flow:
1. POST /connect/start asks Jellyfin for a Quick Connect code (each link is its own device).
2. The person enters the code in a Jellyfin app they're signed into.
3. The page polls GET /connect/status. Once Jellyfin reports the code approved, the server
   exchanges it for that user's access token, stores a link and returns its URL once.

POST /connect/revoke deletes a link and signs its device out of Jellyfin.
The Quick Connect secret never leaves the server; the page only holds a random ID for it.
"""

from __future__ import annotations

import logging
import secrets
import time
import uuid
from dataclasses import dataclass

import httpx
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response

from .client import LINK_DEVICE, auth_header
from .config import Settings
from .links import LINK_PATH_PREFIX, LinkStore, secret_from

log = logging.getLogger("jellyfin_mcp")

# Jellyfin's Quick Connect codes expire after about 10 minutes.
PENDING_TTL_SECONDS = 600
MAX_PENDING = 100
# Per client address, so one address can't use up every sign-in slot. A new code from an address
# that already has PENDING_PER_CLIENT waiting replaces its oldest; STARTS_PER_CLIENT caps how many
# it can ask Jellyfin for within START_WINDOW_SECONDS.
PENDING_PER_CLIENT = 3
STARTS_PER_CLIENT = 10
START_WINDOW_SECONDS = 600
_NO_STORE = {"Cache-Control": "no-store"}


@dataclass
class Pending:
    qc_secret: str
    device_id: str
    expires_at: float
    client: str = ""


class QuickConnectFlow:
    def __init__(
        self,
        settings: Settings,
        links: LinkStore,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self.settings = settings
        self.links = links
        self._transport = transport
        self._pending: dict[str, Pending] = {}
        self._starts: dict[str, list[float]] = {}  # client address -> recent start times

    def link_url(self, secret: str) -> str:
        return f"{self.settings.public_url}{LINK_PATH_PREFIX}{secret}/{self.settings.path.strip('/')}"

    def _jellyfin(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=self.settings.jellyfin_url,
            timeout=15.0,
            verify=self.settings.jellyfin_verify_ssl,
            transport=self._transport,
        )

    @staticmethod
    def _headers(device_id: str, token: str | None = None) -> dict[str, str]:
        return {"Authorization": auth_header(token, device_id=device_id, device=LINK_DEVICE)}

    def _purge(self) -> None:
        now = time.monotonic()
        for key in [k for k, p in self._pending.items() if p.expires_at < now]:
            del self._pending[key]
        cutoff = now - START_WINDOW_SECONDS
        for client in list(self._starts):
            recent = [t for t in self._starts[client] if t > cutoff]
            if recent:
                self._starts[client] = recent
            else:
                del self._starts[client]

    async def start(self, client: str = "") -> tuple[int, dict]:
        self._purge()
        starts = self._starts.setdefault(client, [])
        if len(starts) >= STARTS_PER_CLIENT:
            return 429, {"error": "Too many codes requested from this address. Try again in a few minutes."}
        # Drop this address's oldest waiting codes, so it never holds more than PENDING_PER_CLIENT.
        own = [k for k, p in self._pending.items() if p.client == client]
        for key in own[: max(0, len(own) - PENDING_PER_CLIENT + 1)]:
            del self._pending[key]
        if len(self._pending) >= MAX_PENDING:
            return 429, {"error": "Too many sign-ins in progress. Try again in a few minutes."}
        starts.append(time.monotonic())
        device_id = f"jellyfin-mcp-link-{uuid.uuid4().hex}"
        try:
            async with self._jellyfin() as jf:
                r = await jf.post("/QuickConnect/Initiate", headers=self._headers(device_id))
        except httpx.HTTPError as e:
            log.warning("Quick Connect start failed: %s", e)
            return 502, {"error": "Can't reach Jellyfin right now. Try again later."}
        if r.status_code in (401, 403):
            return 503, {"error": "Quick Connect is turned off on this Jellyfin server. Ask the admin "
                                  "to enable it (Dashboard > General > Quick Connect)."}
        if r.is_error:
            log.warning("Quick Connect start: Jellyfin returned %s", r.status_code)
            return 502, {"error": f"Jellyfin refused to start Quick Connect ({r.status_code})."}
        data = r.json()
        pending_id = secrets.token_urlsafe(24)
        self._pending[pending_id] = Pending(
            qc_secret=data["Secret"], device_id=device_id,
            expires_at=time.monotonic() + PENDING_TTL_SECONDS, client=client,
        )
        return 200, {"id": pending_id, "code": data["Code"], "expires_in": PENDING_TTL_SECONDS}

    async def status(self, pending_id: str) -> tuple[int, dict]:
        self._purge()
        pending = self._pending.get(pending_id)
        if pending is None:
            return 404, {"state": "expired", "error": "This code expired. Start again."}
        try:
            async with self._jellyfin() as jf:
                r = await jf.get("/QuickConnect/Connect", params={"secret": pending.qc_secret},
                                 headers=self._headers(pending.device_id))
                if r.status_code in (400, 404):
                    self._pending.pop(pending_id, None)
                    return 404, {"state": "expired", "error": "This code expired. Start again."}
                if r.is_error:
                    return 502, {"state": "error", "error": f"Jellyfin returned {r.status_code}."}
                if not r.json().get("Authenticated"):
                    return 200, {"state": "waiting"}

                # Approved: trade the secret for this user's own access token.
                auth = await jf.post("/Users/AuthenticateWithQuickConnect",
                                     json={"Secret": pending.qc_secret},
                                     headers=self._headers(pending.device_id))
        except httpx.HTTPError as e:
            log.warning("Quick Connect status check failed: %s", e)
            return 502, {"state": "error", "error": "Can't reach Jellyfin right now."}

        self._pending.pop(pending_id, None)
        if auth.is_error:
            log.warning("Quick Connect sign-in: Jellyfin returned %s", auth.status_code)
            return 502, {"state": "error", "error": f"Jellyfin refused the sign-in ({auth.status_code})."}
        result = auth.json()
        user = result.get("User") or {}
        secret, link = self.links.create(
            user_id=user["Id"], user_name=user.get("Name", ""),
            token=result["AccessToken"], device_id=pending.device_id,
        )
        return 200, {"state": "done", "user": link.user_name, "link": self.link_url(secret), "token": secret}

    async def revoke(self, value: str) -> tuple[int, dict]:
        link = self.links.revoke(secret_from(value))
        if link is None:
            return 404, {"revoked": False, "error": "That isn't a current link."}
        # Best effort: end the Jellyfin sign-in too, so the device disappears.
        try:
            async with self._jellyfin() as jf:
                await jf.post("/Sessions/Logout", headers=self._headers(link.device_id, link.token))
        except httpx.HTTPError as e:
            log.warning("Couldn't sign link %s out of Jellyfin: %s", link.id, e)
        return 200, {"revoked": True, "user": link.user_name}


def client_address(request: Request, header: str = "") -> str:
    """The visitor's address, for the per-address sign-in limits.

    With MCP_CLIENT_IP_HEADER set (Cloudflare: CF-Connecting-IP), it's read from that header,
    which the proxy overwrites, so visitors can't fake it. Otherwise it's the connection's
    address, which uvicorn takes from X-Forwarded-For only for proxies in FORWARDED_ALLOW_IPS.
    """
    if header and (value := request.headers.get(header, "").strip()):
        return value.split(",")[0].strip()
    return request.client.host if request.client else ""


def register_routes(mcp, flow: QuickConnectFlow) -> None:
    """Add the unauthenticated /connect routes to the FastMCP app."""

    @mcp.custom_route("/connect", methods=["GET"])
    async def connect_page(_request: Request) -> Response:
        return HTMLResponse(CONNECT_PAGE, headers={**_NO_STORE, **_PAGE_SECURITY})

    @mcp.custom_route("/connect/start", methods=["POST"])
    async def connect_start(request: Request) -> Response:
        code, body = await flow.start(client_address(request, flow.settings.client_ip_header))
        return JSONResponse(body, status_code=code, headers=_NO_STORE)

    @mcp.custom_route("/connect/status", methods=["GET"])
    async def connect_status(request: Request) -> Response:
        code, body = await flow.status(request.query_params.get("id", ""))
        return JSONResponse(body, status_code=code, headers=_NO_STORE)

    @mcp.custom_route("/connect/revoke", methods=["POST"])
    async def connect_revoke(request: Request) -> Response:
        try:
            value = str((await request.json()).get("link", ""))
        except ValueError:
            value = ""
        if not value.strip():
            return JSONResponse({"revoked": False, "error": "Paste your link."}, status_code=400,
                                headers=_NO_STORE)
        code, body = await flow.revoke(value)
        return JSONResponse(body, status_code=code, headers=_NO_STORE)


_PAGE_SECURITY = {
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
        "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}

CONNECT_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Connect Jellyfin to your AI assistant</title>
<style>
  :root { --bg: #f6f7f9; --card: #fff; --text: #1b1d21; --muted: #5c6370; --accent: #6a3de8;
          --border: #dde1e7; --warn-bg: #fff6e0; --warn: #7a5300; --ok: #1d7a46; --err: #b3261e; }
  @media (prefers-color-scheme: dark) {
    :root { --bg: #111317; --card: #1b1e24; --text: #e8eaed; --muted: #a0a6b0; --accent: #a58bff;
            --border: #30343c; --warn-bg: #3a2f12; --warn: #f2cf7a; --ok: #6fd39b; --err: #ff8a80; }
  }
  * { box-sizing: border-box; }
  body { margin: 0; background: var(--bg); color: var(--text);
         font: 16px/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
  main { max-width: 640px; margin: 0 auto; padding: 32px 16px 64px; }
  h1 { font-size: 1.5rem; margin: 0 0 8px; }
  h2 { font-size: 1.1rem; margin: 0 0 8px; }
  p { margin: 0 0 12px; }
  .muted { color: var(--muted); }
  .card { background: var(--card); border: 1px solid var(--border); border-radius: 12px;
          padding: 20px; margin: 20px 0; }
  button { font: inherit; font-weight: 600; background: var(--accent); color: #fff; border: 0;
           border-radius: 8px; padding: 10px 18px; cursor: pointer; }
  button.secondary { background: transparent; color: var(--accent); border: 1px solid var(--border); }
  button:disabled { opacity: .6; cursor: default; }
  .code { font: 700 2.4rem/1.2 ui-monospace, SFMono-Regular, Consolas, monospace; letter-spacing: .2em;
          margin: 8px 0 12px; }
  .link { display: flex; gap: 8px; margin: 8px 0 12px; }
  .link input, textarea { flex: 1; min-width: 0; font: 14px ui-monospace, SFMono-Regular, Consolas, monospace;
          padding: 8px; border: 1px solid var(--border); border-radius: 8px; background: var(--bg);
          color: var(--text); }
  textarea { width: 100%; resize: vertical; }
  .warn { background: var(--warn-bg); color: var(--warn); border-radius: 8px; padding: 10px 12px; }
  .error { color: var(--err); }
  .ok { color: var(--ok); }
  ol { padding-left: 20px; margin: 0 0 12px; }
  li { margin-bottom: 6px; }
  code { font: 14px ui-monospace, SFMono-Regular, Consolas, monospace; word-break: break-all; }
  [hidden] { display: none !important; }
</style>
</head>
<body>
<main>
  <h1>Connect Jellyfin to your AI assistant</h1>
  <p class="muted">Sign in with Quick Connect to get a personal link. Your assistant can then search
  the library, see what you're watching, manage your playlists and watch history, and request titles,
  all as you, with your account's usual access.</p>

  <section class="card" id="step-start">
    <h2>1. Get a code</h2>
    <p>You'll enter it in a Jellyfin app where you're already signed in.</p>
    <button id="start">Get a Quick Connect code</button>
    <p class="error" id="start-error" hidden></p>
  </section>

  <section class="card" id="step-code" hidden>
    <h2>2. Approve it in Jellyfin</h2>
    <div class="code" id="code"></div>
    <ol>
      <li>Open Jellyfin on your phone, TV or in a browser, signed in as yourself.</li>
      <li>Go to your profile (or Settings) and choose <b>Quick Connect</b>.</li>
      <li>Enter the code above and press <b>Authorize</b>.</li>
    </ol>
    <p class="muted" id="waiting">Waiting for approval&hellip;</p>
    <p class="error" id="code-error" hidden></p>
  </section>

  <section class="card" id="step-done" hidden>
    <h2 class="ok">Connected as <span id="user"></span></h2>
    <p>Your personal MCP link:</p>
    <div class="link"><input id="link" readonly><button id="copy">Copy</button></div>
    <p class="warn">Treat this link like a password. Anyone who has it can act as you in Jellyfin.
    It's shown only once, so save it in your assistant now.</p>
    <h2>Add it to your assistant</h2>
    <ol>
      <li><b>Claude (web, desktop and mobile):</b> Settings &rarr; Connectors &rarr; Add custom connector.
      Paste the link as the URL and leave the OAuth fields empty.</li>
      <li><b>ChatGPT and other apps with custom connectors:</b> add a connector with the link as its URL
      and no authentication.</li>
      <li><b>Claude Code:</b> <code id="cli"></code></li>
    </ol>
  </section>

  <section class="card">
    <h2>Turn off a link</h2>
    <p class="muted">Paste a link you no longer want to work. Removing the "Jellyfin MCP link" device from
    your Jellyfin account turns it off too.</p>
    <textarea id="revoke-link" rows="2" placeholder="https://.../u/.../mcp"></textarea>
    <p><button class="secondary" id="revoke">Turn off this link</button></p>
    <p id="revoke-result" hidden></p>
  </section>
</main>
<script>
(() => {
  const $ = (id) => document.getElementById(id);
  const show = (el, text, cls) => { el.textContent = text; if (cls) el.className = cls; el.hidden = false; };
  let pollTimer = null;

  async function api(path, options) {
    const r = await fetch(path, Object.assign({ cache: "no-store" }, options));
    let body = {};
    try { body = await r.json(); } catch (e) {}
    return { ok: r.ok, body };
  }

  $("start").addEventListener("click", async () => {
    $("start").disabled = true;
    $("start-error").hidden = true;
    const { ok, body } = await api("connect/start", { method: "POST" });
    if (!ok) {
      show($("start-error"), body.error || "Something went wrong. Try again.");
      $("start").disabled = false;
      return;
    }
    $("code").textContent = body.code;
    $("step-code").hidden = false;
    $("code-error").hidden = true;
    $("waiting").hidden = false;
    poll(body.id);
  });

  function poll(id) {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(async () => {
      const { body } = await api("connect/status?id=" + encodeURIComponent(id));
      if (body.state === "waiting") return poll(id);
      $("waiting").hidden = true;
      if (body.state === "done") {
        $("step-start").hidden = true;
        $("step-code").hidden = true;
        $("user").textContent = body.user;
        $("link").value = body.link;
        $("cli").textContent = 'claude mcp add --transport http jellyfin "' + body.link + '"';
        $("step-done").hidden = false;
        return;
      }
      show($("code-error"), body.error || "Something went wrong. Start again.");
      $("start").disabled = false;
    }, 3000);
  }

  $("copy").addEventListener("click", async () => {
    try { await navigator.clipboard.writeText($("link").value); $("copy").textContent = "Copied"; }
    catch (e) { $("link").select(); }
  });

  $("revoke").addEventListener("click", async () => {
    const link = $("revoke-link").value.trim();
    if (!link) return;
    $("revoke").disabled = true;
    const { ok, body } = await api("connect/revoke", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ link }),
    });
    show($("revoke-result"), ok ? "Link turned off." : (body.error || "Couldn't turn it off."),
         ok ? "ok" : "error");
    $("revoke").disabled = false;
    if (ok) $("revoke-link").value = "";
  });
})();
</script>
</body>
</html>
"""
