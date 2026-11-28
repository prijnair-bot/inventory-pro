"""Rule-based categorisation of bank transactions.

Generic Australian merchant rules live here. Household-specific merchant names
(the local grocer, a favourite restaurant) go in the config's ``[rules]``
section, which is checked first, so they never need to be committed.
"""

from __future__ import annotations

import re

from .config import Config
from .models import Transaction

LABELS = {
    "groceries": "Groceries",
    "eating_out": "Eating out & takeaway",
    "shopping": "Shopping",
    "bnpl": "Amex / Afterpay / Zip",
    "overseas": "Money sent overseas",
    "rent": "Rent",
    "car_loan": "Car loan",
    "insurance": "Insurance",
    "bills": "Phone, internet & utilities",
    "subscriptions": "Subscriptions",
    "fitness": "Gym & fitness",
    "fuel": "Fuel",
    "transport": "Transport, tolls & parking",
    "medical": "Medical & pharmacy",
    "travel": "Travel",
    "entertainment": "Entertainment",
    "gambling": "Gambling",
    "cash": "Cash withdrawals",
    "fees": "Fees & government",
    "transfers_out": "Transfers to people",
    "other": "Other",
    "income": "Income & refunds",
    "internal": "Between own accounts",
}

# Categories that count as "everyday discretionary" spending: watched closely.
DISCRETIONARY = {"groceries", "eating_out", "shopping", "entertainment", "other"}
# Categories that are commitments, not choices; never flagged as "large purchases".
COMMITTED = {"rent", "car_loan", "insurance", "bills", "subscriptions", "fitness", "overseas", "bnpl", "fees"}

RULES: list[tuple[str, str]] = [
    ("bnpl", r"AFTERPAY|ZIPMONEY|ZIP ?PAY|ZIPPLUS|ZIP CO\b|AMERICAN EXPRESS|\bAMEX\b|HUMM\b|LATITUDE PAY|KLARNA|PAYPAL PAY IN 4"),
    ("overseas", r"\bWU\b|WESTERN UNION|REMITLY|WISE\b|TRANSFERWISE|XE\.COM|ORBITREMIT|INSTAREM"),
    ("car_loan", r"TOYOTA FINANCE|CAR LOAN|MONEY3|PLENTI|MACQUARIE LEASING"),
    ("insurance", r"INSURANCE|MEDIBANK|BUPA|NIB\b|HCF\b|SUNCORP|AAMI|NRMA|ALLIANZ|AIOI NISSAY|BUDGET DIRECT|YOUI"),
    ("gambling", r"TATTS|THE LOTT|SPORTSBET|\bTAB\b|LADBROKES|BET365|POINTSBET|NEDS\b"),
    ("bills", r"OPTUS|SUPERLOOP|TPG|LEBARA|TELSTRA|VODAFONE|AMAYSIM|BOOST MOBILE|AUSSIE BROADBAND|BELONG|AGL\b|ORIGIN ENERGY|ENERGYAUSTRALIA|RED ENERGY|SYDNEY WATER|JEMENA|SAMSUNG FINANCE"),
    ("subscriptions", r"NETFLIX|PRIME VID|AMZNPRIME|AMAZON PRIME|YOUTUBE|GOOGLE ONE|GOOGLE G1|ZEE5|SONY LIV|HOTSTAR|DISNEY|BINGE|\bSTAN\b|KAYO|FOXTEL|SPOTIFY|APPLE\.COM|APP STORE|ITUNES|AUDIBLE|CLAUDE|ANTHROPIC|OPENAI|CHATGPT|MICROSOFT|CANVA|LINKEDIN|UBER \*ONE|UBER ONE|GOOGLE FLO|MANORAMAMAX|BYTEPLUS"),
    ("fitness", r"FITNESS|\bGYM\b|ANYTIME FIT|SNAP FIT|FITBOX|F45|PLUS FITNESS|JETTS"),
    ("fuel", r"\bOTR\b|AMPOL|EG GROUP|7-ELEVEN|7 ELEVEN|\bSHELL\b|CALTEX|\bBP\b|NEXTRA|METRO PETROLEUM|UNITED PETROL|LIBERTY OIL|COSTCO FUEL|PUMA ENERGY"),
    ("transport", r"TRANSPORTFORNSW|OPAL|LINKT|E-?TOLL|PARKING|WILSON PARK|SECURE PARK|\bDIDI\b|UBER \*?TRIP|13CABS|SERVICE NSW|TOYOTA MOTOR CORP|EPARK"),
    ("eating_out", r"UBER \*?EATS|MENULOG|DOORDASH|DELIVEROO|MCDONALD|\bKFC\b|HUNGRY JACK|DOMINO|PIZZA|SUBWAY|NANDO|GUZMAN|\bGYG\b|OPORTO|RED ROOSTER|CAFE|COFFEE|RESTAURANT|RISTORANTE|BAKERY|DESSERT|GELAT|BIRYANI|BHAVAN|KEBAB|SHAWARMA|SUSHI|RAMEN|DUMPLING|NOODLE|BURGER|GRILL|KITCHEN|TAVERN|\bPUB\b|\bBAR\b|BREWERY|THAI\b|CHAI|BOBA|DONUT|CHICKEN|CURRY|DOSA|DHABA|MANDI|DAN MURPHY|BWS\b|LIQUOR"),
    ("groceries", r"COLES|WOOLWORTHS|\bALDI\b|COSTCO|\bIGA\b|HARRIS FARM|FOODWORKS|SPUDSHED|SUPERMAR|GROCER|FRESH PRODUCE|FRUIT|FISH MARKET|BUTCHER|MEATS?\b|SPICE|BAKERS DELIGHT|ASIAN FOOD|INDIAN STORE"),
    ("medical", r"OPTICAL|CARE FOR WOM|CHEMIST|PHARMAC|PRICELINE|MEDICAL|\bDR\b|DOCTOR|DENTAL|CLINIC|HEALTH PTY|PATHOLOGY|RADIOLOGY|ULTRASOUND|PHYSIO|OPTOM|SPECSAVERS|HOSPITAL|SURG"),
    ("travel", r"FLIGHT|AIRLINE|AIRWAYS|AIR NEW ZEALAND|AIR NZ|QANTAS|VIRGIN AUS|JETSTAR|EMIRATES|AIR INDIA|BOOKING\.?COM|AIRBNB|EXPEDIA|AGODA|HOTEL|RESORT|HIPCAMP|DUTY FREE|TRAVELEX|CROWN CURRENCY|VFS"),
    ("shopping", r"KMART|TARGET|BIG W|AMAZON|AMZN|JB HI|MYER|DAVID JONES|BUNNINGS|HARVEY NORMAN|IKEA|THE GOOD GUYS|OFFICEWORKS|REBEL|UNIQLO|ZARA|H ?& ?M\b|COTTON ON|TEMU|SHEIN|EBAY|ALIEXPRESS|HALARA|SEPHORA|MECCA|LOVISA|SPOTLIGHT|DAISO|MINISO|SMIGGLE|TK MAXX|BEST & LESS|TOYMATE|BATH ?& ?BODY|BBW\b|JEWELL|GOLD & DIAMOND|SAREES|PERFUME|DISTACART"),
    ("entertainment", r"HOYTS|EVENT CINEMA|READING CINEMA|TICKETEK|TICKETMASTER|TRYBOOKING|BOWLING|TIMEZONE|EVENTBRITE|\bEB \*"),
    ("cash", r"\bATM\b|WDL ATM|CASH OUT"),
    ("fees", r"\bFEE\b|INTEREST CHARGED|\bATO\b|POLICE|PASSPORT|COUNCIL|TFN WITHHOLDING|GOVT"),
]

# Hints coming from the bank/Basiq categorisation, used only when no rule matched.
HINTS: list[tuple[str, str]] = [
    ("groceries", r"GROCER|SUPERMARKET"),
    ("eating_out", r"RESTAURANT|TAKEAWAY|CAFE|COFFEE|FAST FOOD|ALCOHOL|LIQUOR"),
    ("fuel", r"FUEL"),
    ("shopping", r"SHOPPING|CLOTHING|HOMEWARE|HOME IMPROVEMENT|HOBBIES|PERSONAL CARE|DEPARTMENT|ELECTRONIC"),
    ("medical", r"MEDICAL|HEALTH|PHARMAC"),
    ("transport", r"PUBLIC TRANSPORT|PARKING|TOLL|TAXI"),
    ("entertainment", r"ATTRACTION|EVENT|ENTERTAINMENT|CINEMA"),
    ("gambling", r"GAMBLING"),
    ("cash", r"^CASH$"),
    ("subscriptions", r"MEDIA|STREAMING"),
    ("travel", r"TRAVEL|ACCOMMODATION|AIR TRANSPORT"),
    ("fees", r"FEES|GOVERNMENT"),
]

# Default patterns for transfers between the household's own accounts.
INTERNAL_DEFAULT = [
    r"Transfer (to|from) xx\d{4}",  # CommBank internal transfers
    r"Payment Received,? Thank You",  # credit card repayment, seen on the card side
]


def _compile(rules):
    return [(c, re.compile(p, re.I)) for c, p in rules]


_RULES = _compile(RULES)
_HINTS = _compile(HINTS)


class Categorizer:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        extra = []
        for cat, pats in cfg.extra_rules.items():
            for p in pats:
                extra.append((cat, re.compile(p, re.I)))
        self.extra = extra
        self.internal = [re.compile(p, re.I) for p in INTERNAL_DEFAULT + cfg.internal_patterns]

    def is_internal(self, t: Transaction) -> bool:
        if t.hint and t.hint.lower() in ("internal", "transfers in") and t.amount > 0:
            return True
        return any(p.search(t.text) for p in self.internal)

    def category(self, t: Transaction) -> str:
        if self.is_internal(t):
            return "internal"
        text = t.text
        if t.amount > 0:
            return "income"
        for cat, p in self.extra:
            if p.search(text):
                return cat
        for cat, p in _RULES:
            if p.search(text):
                return cat
        if t.hint:
            for cat, p in _HINTS:
                if p.search(t.hint):
                    return cat
        if re.search(r"Transfer to |PayID|Osko|Fast Transfer", text, re.I):
            return "transfers_out"
        return "other"

    def apply(self, txns: list[Transaction]) -> list[Transaction]:
        for t in txns:
            t.category = self.category(t)
            t.internal = t.category == "internal"
        return txns


def label(cat: str) -> str:
    return LABELS.get(cat, cat.replace("_", " ").title())
