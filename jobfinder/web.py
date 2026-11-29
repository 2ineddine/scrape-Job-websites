"""web.py - text helpers, URL import, SSRF protection and the polite HTTP fetcher."""
from __future__ import annotations

import importlib.util
import ipaddress
import re
import socket
import threading
import time
import unicodedata
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlparse, urlunparse

import warnings

import requests
from bs4 import BeautifulSoup, MarkupResemblesLocatorWarning, XMLParsedAsHTMLWarning

# lxml parses large career pages many times faster than Python's own parser
PARSER = "lxml" if importlib.util.find_spec("lxml") else "html.parser"

warnings.filterwarnings("ignore", category=MarkupResemblesLocatorWarning)
warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

# --------------------------------------------------------------------------- text helpers
def norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower().replace("\u2019", "'").strip()


def _wb(word: str, text: str) -> bool:
    return bool(word) and re.search(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])", text) is not None


def html_to_text(html: str) -> str:
    return re.sub(r"\s+", " ", BeautifulSoup(html or "", PARSER).get_text(" ")).strip()


# --------------------------------------------------------------------------- URL import / SSRF
def normalize_url(url: str) -> str:
    p = urlparse(url.strip())
    host = (p.hostname or "").lower()
    try:
        port = p.port
    except ValueError:
        port = None
    netloc = host if port in (None, 80, 443) else f"{host}:{port}"
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
         if not k.lower().startswith("utm_") and k.lower() not in ("gclid", "fbclid")]
    path = re.sub(r"/{2,}", "/", p.path or "/")
    if len(path) > 1:
        path = path.rstrip("/")
    return urlunparse((p.scheme.lower(), netloc, path, "", urlencode(q), ""))


def syntactic_ok(url: str) -> bool:
    """Offline URL screening (no DNS): http(s) only, no localhost / private IP literals."""
    try:
        p = urlparse(url)
        host = (p.hostname or "").lower()
        if p.scheme not in ("http", "https") or not host or p.username or p.password:
            return False
        if host == "localhost" or host.endswith((".localhost", ".internal", ".local")):
            return False
        try:
            return ipaddress.ip_address(host).is_global
        except ValueError:
            return "." in host
    except ValueError:
        return False


def check_url(url: str):
    """Full SSRF check including DNS resolution. Returns (ok, reason)."""
    if not syntactic_ok(url):
        return False, "blocked scheme/host"
    p = urlparse(url)
    try:
        infos = socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return False, "dns resolution failed"
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global or ip.is_multicast:
            return False, f"resolves to non-public address {ip}"
    return True, ""


def _unescape(s: str) -> str:
    s = s.replace("\\/", "/")
    s = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), s)
    s = s.replace("\\x26", "&").replace("&amp;", "&")
    return s.replace("\\", "").rstrip(".,;)")


def extract_urls(text: str) -> list[str]:
    """Extract http(s) URLs from JS arrays / quoted strings / hrefs. Never executes JavaScript."""
    found = []
    for m in re.finditer(r"""["'`](https?:\\?/\\?/[^"'`\s<>]+)["'`]""", text or "", re.I):
        found.append(_unescape(m.group(1)))
    try:
        for a in BeautifulSoup(text or "", PARSER).find_all("a", href=True):
            if a["href"].lower().startswith(("http://", "https://")):
                found.append(a["href"].strip())
    except Exception:  # malformed markup must never crash the import
        pass
    seen, out = set(), []
    for u in found:
        if not syntactic_ok(u):
            continue
        n = normalize_url(u)
        if n not in seen:
            seen.add(n)
            out.append(n)
    return out


def pasted_urls(text: str) -> list[str]:
    """The addresses a user pastes: one per line (or separated by spaces or commas), with or without quotes. Website files
    keep extract_urls' rule (an address without quotes, in a comment, is not read)."""
    bare = [t.strip("'\"`()<>[]{};,.") for t in re.split(r"[\s,]+", text or "")]
    found = extract_urls(text) + [u for u in bare if re.match(r"https?://", u, re.I)]
    seen, out = set(), []
    for u in found:
        n = normalize_url(u) if syntactic_ok(u) else None
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return out


# --------------------------------------------------------------------------- fetcher
class AccessError(Exception):
    pass


class RobotsRefused(AccessError):
    """robots.txt closes this address. For a website's own page it is a block; for one offer's page or PDF it only means
    that document is not opened (the offer is kept with what its list shows)."""


BOT = "JobSearchAssistant"  # the name robots.txt rules are checked against
# A browser-compatible User-Agent: many career sites serve an empty page to unknown clients. The bot name stays in it.
UA = f"Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36 {BOT}/2.0"
_ANTIBOT = re.compile(r"cf-challenge|are you a robot|verify you are human|checking your browser|perfdrive|captcha-delivery", re.I)


# seconds: the longest 'Crawl-delay' kept. Neurones asks 10 s: its unsorted list then took the 20 minutes a website is
# given and was cut short; at 5 s, with the website's time stretched to match (scan.scan_source), it is read whole
ROBOTS_MAX_DELAY = 5.0


class Robots:
    """robots.txt as RFC 9309 reads it: the group for our bot name (else '*'), the LONGEST matching rule wins, Allow wins
    a tie, '*' and '$' wildcards. (urllib.robotparser takes the first rule: 'Disallow: /' then 'Allow: /careers' would
    wrongly refuse /careers.)"""

    def __init__(self, text=""):
        groups, agents, in_rules = {}, [], False  # two groups for the same agent are merged
        self.sitemaps = re.findall(r"(?im)^\s*sitemap:\s*(\S+)", text)
        for line in text.splitlines():
            line = line.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            k, v = (x.strip() for x in line.split(":", 1))
            k = k.lower()
            if k == "user-agent":
                if in_rules:
                    agents, in_rules = [], False
                agents.append(v.lower())
                groups.setdefault(v.lower(), [])
            elif k in ("allow", "disallow") and agents:
                in_rules = True
                for a in agents:
                    if v:
                        groups[a].append((k == "allow", v))
        bot = BOT.lower()
        self.rules = next((r for a, r in groups.items() if a != "*" and a in bot), groups.get("*", []))
        # 'Crawl-delay: 10': the pause the website asks between two requests (its group, else '*'), capped at ROBOTS_MAX_DELAY
        delays, agents = {}, []
        for line in text.splitlines():
            k, _, v = line.split("#", 1)[0].partition(":")
            k, v = k.strip().lower(), v.strip()
            if k == "user-agent":
                agents = agents if delays.get("_open") else []
                agents.append(v.lower())
                delays["_open"] = True
            elif k == "crawl-delay" and agents:
                try:
                    for a in agents:
                        delays[a] = float(v)
                except ValueError:
                    pass
            elif k in ("allow", "disallow"):
                delays["_open"] = False
        mine = next((d for a, d in delays.items() if a not in ("*", "_open") and a in bot), delays.get("*"))
        self.delay = min(float(mine), ROBOTS_MAX_DELAY) if mine else 0.0

    @staticmethod
    def _match(pattern, path):
        rx = re.escape(pattern).replace(r"\*", ".*")
        rx = rx[:-2] + "$" if rx.endswith(r"\$") else rx
        return re.match(rx, path) is not None

    def allowed(self, url) -> bool:
        p = urlparse(url)
        path = (p.path or "/") + (f"?{p.query}" if p.query else "")
        best = (-1, True)
        for allow, pat in self.rules:
            if self._match(pat, path) and (len(pat), allow) > best:
                best = (len(pat), allow)
        return best[1]


# The pause between two requests is kept PER SERVER for the whole application, not per website: websites read in parallel
# often share one platform's servers (every Workday tenant of a cluster, SmartRecruiters' API for Alten, Devoteam, EPSA),
# which would otherwise receive several requests a second and start refusing them (Workday: HTTP 403 for hours).
# Workday limits a reader across ALL its clusters: on 17 Nov 2026 it answered HTTP 429 on wd3, wd5 and wd103 alike after 7
# minutes of one scan (9 websites lost), each cluster then having its own pause. Its clusters now share one.
_PACE, _PACE_LOCK = {}, threading.Lock()
_SHARED_SERVERS = re.compile(r"(?:^|\.)wd\d+\.(myworkdayjobs\.com|myworkdaysite\.com)$")
# 'HTTP 429 Too Many Requests': the whole server waits (every website on it), the time it asks for ('Retry-After') or
# _BUSY_WAIT seconds per try, at most _BUSY_MAX
_BUSY_WAIT, _BUSY_MAX = 30, 120
# Workday (24 Nov 2026: 9 of its websites failed with HTTP 429 in one scan): every request to it at least WORKDAY_DELAY s
# apart, all its clusters together; told to slow down, it is asked again up to WORKDAY_RETRIES times, its pause up to 5 min
WORKDAY_DELAY, WORKDAY_RETRIES, WORKDAY_BUSY_MAX = 2.5, 5, 300
# 26 Nov 2026: Workday's anti-bot protection (Cloudflare) answered the app's requests with a challenge sent as HTTP 429
# ('cf-mitigated: challenge') for over 10 minutes while a plain command-line client still got its pages. Waiting and asking
# again is polite, never a bypass (the challenge is never solved, the client never disguised); but once it has refused
# every request for WORKDAY_GIVE_UP s in a row, Workday is not asked again for that long: its remaining websites stop at
# once with the reason, instead of waiting their 20 minutes each, and their second try at the end of the scan asks again
WORKDAY_GIVE_UP = 600
_REFUSED, _REFUSED_LOCK = {}, threading.Lock()  # shared server -> [first refusal since its last answer, given up at]
_GAVE_UP = ("access_restricted: HTTP 429 - Workday's anti-bot protection refused every request for {m} minutes (a challenge, "
            "never bypassed): not asked again for {m} minutes")


def _refused(host, now=None) -> str:
    """A Workday request refused (HTTP 429): '' while the app keeps asking, the reason once it gives up for a while."""
    now = now or time.time()
    with _REFUSED_LOCK:
        rec = _REFUSED.setdefault(_server(host), [now, 0.0])
        if now - rec[0] >= WORKDAY_GIVE_UP:
            rec[1] = now
            return _GAVE_UP.format(m=WORKDAY_GIVE_UP // 60)
    return ""


def _given_up(host, now=None) -> str:
    """Workday is being left alone (see WORKDAY_GIVE_UP): the reason, without asking it."""
    now = now or time.time()
    with _REFUSED_LOCK:
        rec = _REFUSED.get(_server(host))
        return _GAVE_UP.format(m=WORKDAY_GIVE_UP // 60) if rec and rec[1] and now - rec[1] < WORKDAY_GIVE_UP else ""


def _answered(host):
    with _REFUSED_LOCK:
        _REFUSED.pop(_server(host), None)
        _CHALLENGED.pop(_server(host), None)


# a shared platform's anti-bot challenge (Cloudflare's 429 'cf-mitigated: challenge'): it lasts hours, not minutes (two
# Workday scans 25 min apart refused from the first request, 26 Nov 2026). A company page read through that platform has
# its own page to fall back on (Fetcher.fail_fast): it stops asking at once instead of waiting its turn - Novartis waited
# 16 min through Workday's challenge on 27 Nov 2026 before its own search page gave its offers in 1 min
_CHALLENGED, CHALLENGE_MEMORY = {}, 1800


def _challenged(host, now=None) -> bool:
    with _REFUSED_LOCK:
        t = _CHALLENGED.get(_server(host))
    return bool(t) and (now or time.time()) - t < CHALLENGE_MEMORY


_FALLBACK = ("access_restricted: HTTP 429 - the platform's anti-bot protection (a challenge, never bypassed): this "
             "company's own page is read instead")


def _server(host: str) -> str:
    m = _SHARED_SERVERS.search(host or "")
    return m[1] if m else (host or "")


def _busy(host, retry_after, attempt) -> float:
    """A server answered 'too many requests': the next request to it (from any website) waits. -> the pause (seconds)."""
    try:
        wait = float(retry_after)
    except (TypeError, ValueError):
        wait = _BUSY_WAIT * (attempt + 1)
    wait = min(max(wait, 1.0), WORKDAY_BUSY_MAX if _SHARED_SERVERS.search(host or "") else _BUSY_MAX)
    with _PACE_LOCK:
        key = _server(host)
        _PACE[key] = max(_PACE.get(key, 0.0), time.time() + wait)
    return wait


# A page that did not answer (every try timed out or the connection failed) is not asked again for a while, and a server
# whose pages did not answer several times in a row is left alone for a while: when Lever stopped answering (17 Nov 2026)
# BlaBlaCar's reading opened the same 4 offer pages twice, 80 s each, 11 of its 18 minutes. The offers stay, without
# their page; a website's second try at the end of the scan has its own fresh session.
_DEAD_FOR, _HOST_STRIKES = 600, 3

# the computer's own connection (27 Nov 2026: the user's mobile hotspot dropped for minutes during a test, and every page
# asked then failed): when it is down, nothing is a website's fault - the scan waits for it, then asks again
_ONLINE = {"t": 0.0, "ok": True}
_ONLINE_LOCK = threading.Lock()
_OFFLINE_POLL, _OFFLINE_LIMIT = 15, 900


def online(fresh: float = 30) -> bool:
    """A connection to a public DNS server opens (nothing is sent): the computer is on the internet. Kept `fresh` s."""
    with _ONLINE_LOCK:
        if time.time() - _ONLINE["t"] < fresh:
            return _ONLINE["ok"]
    ok = False
    for ip in ("1.1.1.1", "8.8.8.8", "9.9.9.9"):
        try:
            with socket.create_connection((ip, 53), timeout=3):
                ok = True
                break
        except OSError:
            continue
    with _ONLINE_LOCK:
        _ONLINE.update(t=time.time(), ok=ok)
    return ok


def wait_online(note=lambda m: None, limit: float = _OFFLINE_LIMIT) -> bool:
    """The connection down: waited for, `limit` s at most, said. -> True when it is back."""
    if online(fresh=0):
        return True
    note(f"the computer's internet connection is down: waiting for it (up to {limit / 60:.0f} minutes)")
    end = time.time() + limit
    while time.time() < end:
        time.sleep(_OFFLINE_POLL)
        if online(fresh=0):
            note("the internet connection is back: going on")
            return True
    return False


class Fetcher:
    def __init__(self, cfg, note=None):
        self.cfg, self.note = cfg, note or (lambda m: None)
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": UA, "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8"})
        self.robots = {}
        self.dead, self.down, self.strikes = {}, {}, {}  # page -> (when, why); server -> since when; server -> failures in a row
        self.fail_fast = False  # set by the crawler while a company page's platform is read: a challenge is not waited out

    def _gone(self, method, url):
        """The reason not to ask this page now ('' = ask it)."""
        now, host = time.time(), (urlparse(url).hostname or "").lower()
        since = self.down.get(host)
        if since and now - since < _DEAD_FOR:
            return (f"source_unreachable: {host} did not answer {_HOST_STRIKES} times in a row; its pages are not asked for "
                    f"{_DEAD_FOR // 60} minutes")
        when, why = self.dead.get((method, url), (0.0, ""))
        return f"{why} (not asked again: it did not answer a few minutes ago)" if now - when < _DEAD_FOR else ""

    def _unreachable(self, method, url, why):
        host = (urlparse(url).hostname or "").lower()
        self.dead[(method, url)] = (time.time(), why)
        self.strikes[host] = self.strikes.get(host, 0) + 1
        if self.strikes[host] >= _HOST_STRIKES and host not in self.down:
            self.down[host] = time.time()
            self.note(f"{host} did not answer {_HOST_STRIKES} times in a row: its other pages are not asked for "
                      f"{_DEAD_FOR // 60} minutes (the offers stay, without their page)")
        return ConnectionError(why)

    def _wait(self, host, asked=0.0):
        key, delay = _server(host), max(self.cfg["delay"], asked)
        if _SHARED_SERVERS.search(host or ""):
            delay = max(delay, WORKDAY_DELAY)
        with _PACE_LOCK:  # book the next free slot of this server, then wait for it outside the lock
            now = time.time()
            slot = max(now, _PACE.get(key, 0.0) + delay)  # a pause the server asked for (HTTP 429) is kept even without delay
            if delay > 0 or slot > now:
                _PACE[key] = slot
        if slot > now:
            time.sleep(slot - now)

    def _robots(self, url):
        p = urlparse(url)
        origin = f"{p.scheme}://{p.netloc}"
        if origin not in self.robots:
            try:
                r = self.request("GET", origin + "/robots.txt", _robots=True)
                self.robots[origin] = Robots(r.text if r.status_code == 200 else "")
            except Exception:
                self.robots[origin] = Robots()
        return self.robots[origin]

    def robots_ok(self, url) -> bool:
        """robots.txt allows this address. Always True when the user switched 'Respect robots.txt' off before the scan
        (websites the user is allowed to read, e.g. under a partner agreement); anti-bot pages are still never bypassed."""
        if not self.cfg.get("respect_robots", True):
            return True
        return self._robots(url).allowed(url)

    def sitemaps(self, url) -> list:
        """The sitemaps a website declares in its robots.txt (else /sitemap.xml)."""
        p = urlparse(url)
        rb = self._robots(url)
        return rb.sitemaps or [f"{p.scheme}://{p.netloc}/sitemap.xml"]

    def get(self, url, **kw) -> requests.Response:
        return self.request("GET", url, **kw)

    def post_json(self, url, payload) -> requests.Response:
        return self.request("POST", url, json=payload, headers={"Accept": "application/json"})

    def request(self, method, url, _robots=False, _offline=0, **kw) -> requests.Response:
        if not _robots and not self.robots_ok(url):
            raise RobotsRefused("access_restricted: disallowed by robots.txt")
        gone = self._gone(method, url)
        if gone:
            raise ConnectionError(gone)
        wd = bool(_SHARED_SERVERS.search(urlparse(url).hostname or ""))
        if wd and _given_up(urlparse(url).hostname):
            raise AccessError(_given_up(urlparse(url).hostname))
        if wd and self.fail_fast and _challenged(urlparse(url).hostname):
            raise AccessError(_FALLBACK)  # challenged a moment ago: not asked again, the company's page is read
        for attempt in range((max(self.cfg["retries"], WORKDAY_RETRIES) if wd else self.cfg["retries"]) + 1):
            cur = url
            try:
                for _ in range(6):  # manual redirects, each hop re-validated (SSRF)
                    ok, why = check_url(cur)
                    if not ok and why == "dns resolution failed":  # network / DNS trouble: retried, never 'blocked'
                        raise requests.ConnectionError("the website's name could not be resolved (network or DNS problem)")
                    if not ok:
                        raise AccessError(f"access_restricted: {why}")
                    # the pause the website's robots.txt asks for is kept even when its rules are not applied: it costs
                    # time, never an offer, and keeps the website open to the app
                    self._wait(urlparse(cur).hostname, 0.0 if _robots else self._robots(cur).delay)
                    r = self.s.request(method, cur, timeout=self.cfg["timeout"], allow_redirects=False, **kw)
                    if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("Location"):
                        cur, method = urljoin(cur, r.headers["Location"]), ("GET" if r.status_code == 303 else method)
                        continue
                    break
                else:
                    raise AccessError("too many redirects")
                # an anti-bot page is small; a normal page that merely loads a captcha script for its forms is not one
                challenge = r.status_code == 200 and len(r.text) < 30000 and _ANTIBOT.search(r.text[:30000])
                # a redirect to an error page ('/403.html', '/access-denied') is a refusal sent with status 200
                refused = cur != url and re.search(r"/(40[13]|forbidden|access[-_]?denied)(\.html?)?$", urlparse(cur).path, re.I)
                # 406 'Not Acceptable' on a plain page request is a firewall refusing automated visitors (inetum.com);
                # 999 is the non-standard 'request denied' of Workday and LinkedIn when they limit a reader
                if r.status_code in (401, 403, 406, 999) or challenge or refused:
                    raise AccessError(f"access_restricted: HTTP {r.status_code} / anti-bot page - inspect manually")
                tries = WORKDAY_RETRIES if _SHARED_SERVERS.search(urlparse(cur).hostname or "") else self.cfg["retries"]
                shared = bool(_SHARED_SERVERS.search(urlparse(cur).hostname or ""))
                if r.status_code == 429 and shared:
                    gave_up = _refused(urlparse(cur).hostname)
                    if gave_up:
                        self.note(gave_up.replace("access_restricted: HTTP 429 - ", ""))
                        raise AccessError(gave_up)
                    if (r.headers.get("cf-mitigated") or "").lower() == "challenge":
                        with _REFUSED_LOCK:
                            _CHALLENGED[_server(urlparse(cur).hostname)] = time.time()
                        if self.fail_fast:
                            self.note(f"{_server(urlparse(cur).hostname)}'s anti-bot protection challenges the app: this "
                                      "company's own page is read instead of waiting")
                            raise AccessError(_FALLBACK)
                if r.status_code == 429 and attempt < tries:
                    wait = _busy(urlparse(cur).hostname, r.headers.get("Retry-After"), attempt)
                    how = ("its anti-bot protection holds the app's requests (HTTP 429 challenge)"
                           if (r.headers.get("cf-mitigated") or "").lower() == "challenge" else "asks to slow down (HTTP 429)")
                    self.note(f"{_server(urlparse(cur).hostname)} {how}: its next requests wait {wait:.0f} s")
                    continue  # the wait itself is booked on the server: _wait() keeps it, for this website and the others
                if r.status_code in (500, 502, 503, 504) and attempt < self.cfg["retries"]:
                    time.sleep(min(2 ** attempt * 2, 20))
                    continue
                if r.status_code >= 400:
                    raise ConnectionError(f"HTTP {r.status_code}")
                if "charset" not in (r.headers.get("content-type") or "").lower() and r.encoding in (None, "ISO-8859-1"):
                    r.encoding = r.apparent_encoding or "utf-8"  # no charset sent: guess from the bytes, not latin-1
                self.strikes.pop((urlparse(url).hostname or "").lower(), None)  # the server answers: its count starts again
                if shared and r.status_code < 400:
                    _answered(urlparse(cur).hostname)
                return r
            except requests.exceptions.SSLError as e:
                # a certificate that does not verify is the website's own fault: final. Any other failure of the secure
                # connection is the network's (17 Nov 2026: Renault's Workday site and UPMC failed in the same 2 seconds,
                # both certificates valid): tried again like a timeout
                if "certificate verify failed" in str(e).lower():
                    raise ConnectionError("source_unreachable: invalid HTTPS certificate on the website") from e
                if attempt >= self.cfg["retries"]:
                    raise self._unreachable(method, url, "source_unreachable: the secure connection failed (network)") from e
                time.sleep(min(2 ** attempt * 2, 20))
            except (requests.Timeout, requests.ConnectionError) as e:
                if _offline < 3 and not online() and wait_online(self.note):  # the computer's connection, not the website
                    return self.request(method, url, _robots=_robots, _offline=_offline + 1, **kw)
                if attempt >= self.cfg["retries"]:
                    why = str(e) if "could not be resolved" in str(e) else type(e).__name__
                    raise self._unreachable(method, url, f"source_unreachable: {why}") from e
                time.sleep(min(2 ** attempt * 2, 20))
        raise self._unreachable(method, url, "source_unreachable")


_DATA_REQUESTS = ("document", "xhr", "fetch")

# the browsers a scan's website readers may hold at once (list rendering, the AI browser reader): each costs ~500 MB.
# Before 26 Nov 2026 the AI reader took none of these places: 4 websites in parallel could hold 4-6 browsers, and the
# isolated full scan went past 1.7 GB (the user's PC: 7.5 GB, about 2 GB free beside the browser and editor)
SCAN_BROWSERS = threading.Semaphore(2)


# advertising, analytics and tracking services a career page calls (the 40 that robots.txt kept out of the browser on
# 2026-11-12, by family): never a job offer, so never loaded, whatever the robots.txt setting
_AD_HOSTS = re.compile(r"(?:^|\.)(?:doubleclick\.net|googlesyndication\.com|googleadservices\.com|google-analytics\.com|"
                       r"googletagmanager\.com|ads\.linkedin\.com|px\.ads\.linkedin\.com|analytics\.tiktok\.com|"
                       r"facebook\.net|connect\.facebook\.com|hubapi\.com|hubspot\.com|hs-analytics\.net|zoominfo\.com|"
                       r"axept\.io|hotjar\.com|clarity\.ms|bat\.bing\.com|criteo\.net|taboola\.com|outbrain\.com)$", re.I)


def browser_guard(f):
    """Playwright route handler for every request a rendered page makes: public addresses only (SSRF), and the page's own
    DATA requests (documents, frames, XHR / fetch) are refused where robots.txt closes them, exactly as the app's own
    requests are. A job widget whose API host closes itself to robots (TalentLink: 'Disallow: /') therefore stays empty
    instead of being read through the browser. Images, styles, fonts and scripts are not data and are not checked."""
    def guard(route):
        req = route.request
        u = req.url
        if u.startswith(("data:", "blob:")):
            return route.continue_()
        if not syntactic_ok(u):
            return route.abort()
        if req.resource_type in _DATA_REQUESTS and _AD_HOSTS.search(urlparse(u).hostname or ""):
            return route.abort()  # advertising and tracking: never an offer (their own robots.txt closes them too)
        if f is not None and req.resource_type in _DATA_REQUESTS:
            try:
                allowed = f.robots_ok(u)
            except Exception:  # robots.txt unreadable: treated as allowed, like the fetcher does
                allowed = True
            if not allowed:
                f.note(f"robots.txt closes {u[:100]}: not loaded by the browser")
                return route.abort()
        return route.continue_()
    return guard


_SYNTHETIC_PARAM = re.compile(r"([?&])(?:jbcard|jbid|jboffer)=[^&#]*&?")


def offer_link(url, title="", apply_url="") -> str:
    """The address that opens THIS offer. An offer with its own page: that page. An offer the app had to tell apart with an
    invented marker ('?jboffer=…': written as text on a lab page, a panel opened by a click, an id without address):
    its job-platform page when the data gave one, else the list page with a text anchor ('#:~:text=…') that current
    browsers open scrolled to the offer's title, highlighted."""
    url, apply_url = url or "", apply_url or ""
    if not _SYNTHETIC_PARAM.search(url):
        return url or apply_url
    if apply_url.startswith(("http://", "https://")) and not _SYNTHETIC_PARAM.search(apply_url):
        return apply_url
    base = _SYNTHETIC_PARAM.sub(lambda m: m[1], url).rstrip("?&").replace("?&", "?").split("#")[0]
    words = " ".join(re.sub(r"\s+", " ", title or "").strip().split()[:8])
    # in a text anchor '-', ',' and '&' have a meaning: they are always escaped
    return f"{base}#:~:text={quote(words, safe='').replace('-', '%2D')}" if words else base
