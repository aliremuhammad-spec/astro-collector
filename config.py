"""Static configuration: keywords, regions and daily/monthly budgets."""
import os

# ---- budgets (hard caps; the code never exceeds them) -----------------------
YT_SEARCH_PER_DAY = 90          # search.list has its own 100/day quota -> keep margin
YT_UNITS_PER_DAY = 9500         # of the general 10,000 units/day
BD_PER_DAY = int(os.environ.get("BD_PER_DAY", 300))
BD_PER_MONTH = 4500             # 5,000 free credits/month, 500 kept for tests
SERPER_PER_DAY = int(os.environ.get("SERPER_PER_DAY", 150))
SERPER_TOTAL = 2250             # 2,500 one-time credits, 250 kept in reserve

MAX_PAGES_YT = 3                # follow nextPageToken up to this page
MAX_PAGES_DORK = 8              # follow SERP pages while they stay productive

# ---- YouTube discovery -------------------------------------------------------
SIGNS_AR = ["الحمل", "الثور", "الجوزاء", "السرطان", "الأسد", "العذراء",
            "الميزان", "العقرب", "القوس", "الجدي", "الدلو", "الحوت"]
SIGNS_EN = ["aries", "taurus", "gemini", "cancer", "leo", "virgo",
            "libra", "scorpio", "sagittarius", "capricorn", "aquarius", "pisces"]

BASE_AR = ["أبراج", "الأبراج اليومية", "حظك اليوم", "علم الفلك", "الخريطة الفلكية",
           "التوافق بين الأبراج", "تاروت", "قراءة الطالع", "توقعات الأبراج"]
BASE_EN = ["astrology", "natal chart", "zodiac", "horoscope", "synastry",
           "numerology", "tarot"]

YT_KW_AR = BASE_AR + ["برج " + s for s in SIGNS_AR]
YT_KW_EN = BASE_EN + [s + " horoscope" for s in SIGNS_EN]
REGIONS_AR = [None, "SA", "EG", "AE", "MA", "DZ", "IQ", "SY", "JO", "LB", "KW", "TN"]
REGIONS_EN = [None, "US", "GB", "IN", "CA", "AU"]

# ---- Dorks (Telegram channels found through search results only) ------------
DORK_KW = BASE_AR + ["برج " + s for s in SIGNS_AR] + \
          BASE_EN + ["natal chart reading"] + SIGNS_EN
DORK_BD_KW = BASE_EN + ["natal chart reading"] + SIGNS_EN + BASE_AR + ["برج " + s for s in SIGNS_AR]  # english first (verified working)
DORK_BD_TEMPLATES = ['"t.me/s" {kw} channel', '"t.me/s" "{kw}"']
DORK_TEMPLATES = [
    'site:t.me "{kw}"',
    'site:t.me/s "{kw}"',
    'site:t.me "{kw}" channel OR قناة',
]

# ---- relevance vocabulary (matched after Arabic normalisation) --------------
RELEVANCE_TERMS = (BASE_AR + SIGNS_AR + ["برج", "فلك", "فلكي", "فلكية", "طالع", "حظ", "ابراج", "بصارة"]
                   + BASE_EN + SIGNS_EN + ["astro", "astrologer", "horoscopes", "zodiac sign",
                                           "birth chart", "vedic", "jyotish", "tarot reading"])

RESERVED_TG = {"joinchat", "addstickers", "share", "proxy", "socks", "c", "s", "iv", "login",
               "setlanguage", "addemoji", "addtheme", "boost", "invoice", "contact", "bg",
               "confirmphone", "telegram", "durov", "username"}
