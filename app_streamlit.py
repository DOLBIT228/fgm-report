import hmac
import html as html_lib
import re
import requests
import streamlit as st
import streamlit.components.v1 as components
import time
from urllib.parse import urlencode
from datetime import datetime, date, timedelta
from collections import Counter, defaultdict

try:
    from zoneinfo import ZoneInfo  # Python 3.9+
except Exception:
    ZoneInfo = None

# ======================================================
# STREAMLIT PAGE
# ======================================================
st.set_page_config(page_title="FGM Daily Report", page_icon="📊", layout="wide")

def canonical_streamlit_url(url: str) -> str:
    """
    Streamlit migrated hosted apps from *.share.streamlit.io to *.streamlit.app.
    If a legacy URL leaks into config/browser history, it can trigger redirect loops.
    """
    raw = (url or "").strip()
    if not raw:
        return ""
    return raw.replace(".share.streamlit.io", ".streamlit.app")

# ======================================================
# CONFIG (from Streamlit secrets)
# ======================================================
def get_secret(name: str, default=None):
    try:
        return st.secrets.get(name, default)
    except Exception:
        return default

WEBHOOK_URL = get_secret("WEBHOOK_URL", "")
LOCAL_TZ_NAME = get_secret("LOCAL_TZ_NAME", "Europe/Kyiv")

DASHBOARD_URL = "https://panel-for-manager-call.streamlit.app/"
st.link_button("⬅ Назад до панелі менеджера", DASHBOARD_URL)
st.divider()

if not WEBHOOK_URL:
    st.error("Не задано WEBHOOK_URL у secrets. Додайте його в Streamlit secrets.")
    st.stop()

USERS = get_secret("USERS", {})
if not USERS:
    st.error("Не задано USERS у secrets (логіни/паролі/ID менеджерів).")
    st.stop()

# ======================================================
# CONSTANTS
# ======================================================
CAT_CRM_FGM = 59
CAT_SITE = 47  # ✅ Сайт (окрема воронка)
CAT_ONLINE = 61
CAT_OFFLINE = 63
CAT_CHAT_SALES = 57
CAT_VG = 41
CAT_RINGS_TO_OTHER = 65  # Каблучки ЦА Ближчим часом
CAT_BASE = 35            # База

ALL_CATEGORIES = [CAT_CRM_FGM, CAT_SITE, CAT_ONLINE, CAT_OFFLINE, CAT_CHAT_SALES, CAT_VG, CAT_RINGS_TO_OTHER, CAT_BASE]

APPOINTMENT_CATEGORIES = {CAT_ONLINE, CAT_OFFLINE, CAT_VG, CAT_RINGS_TO_OTHER}
# Воронки консультацій: перехід у них = запис (65 сюди не входить — у неї окрема логіка)
CONSULTATION_CATEGORIES = {CAT_ONLINE, CAT_OFFLINE, CAT_VG}

DIRECTIONS = {"instagram": "Інстаграм", "site": "Сайт", "chatbot": "Чат-бот"}
REGIONS = ["Україна", "Закордон", "Інше"]

# Поле "Менеджер, який запланував консультацію": заповнюється при переході в онлайн/офлайн
# консультацію і не змінюється, навіть коли відповідальним стає інший співробітник.
# Тип поля — список: у угоді лежить ID варіанта (54283 = "Джох Даніела"), а не ID користувача.
# Не плутати зі схожим полем "Хто запланував:" (UF_CRM_1624460778096).
PLANNER_FIELD = str(get_secret("PLANNER_FIELD", "") or "").strip() or "UF_CRM_5E3936F03A085"
# Варіанти списку, що означають "нікого": угода не зараховується за цим полем
PLANNER_EMPTY_LABELS = {"без запису"}

TERM_FIELD = "UF_CRM_1749123119"              # "Термін" (list)
PHONE_REGION_FIELD = "UF_CRM_1765791110365"   # "Номер країни" (list)
BOOKING_METHOD_FIELD = "UF_CRM_1750870964613" # "Спосіб запису" (list)

PHONE_REGION_ENUM = {
    "54065": "Україна",
    "54067": "Закордон",
    "54069": "Немає номеру",
}

BOOKING_METHOD_ENUM = {
    "47063": "Дзвінок",
    "47065": "Повідомлення",
}

CATALOG_SITE_SOURCE_ID = "UC_CATALOG"  # Каталог (Сайт)
CHAT_BOT_SOURCE_ID = "UC_O6X5A5"       # Чат-бот

# База (повторна робота зі старими картками)
BASE_IDLE_DAYS = 14                                  # стільки днів без зміни стадії перед підйомом
BASE_RINGS_SOURCE_NAMES = {"клієнт з бази каблучок"} # «База каблучки» — лише за джерелом
BASE_CATEGORY_BY_DIRECTION = {"instagram": "База", "site": "База Сайт"}  # Чат-бот поки не виділяємо
BASE_RINGS_CATEGORY = "База каблучки"
BASE_INSTAGRAM_SOURCE_IDS = {"UC_PA64VK"}            # «З каблучок в обручки» — завжди «База» (Інстаграм)

# ======================================================
# HELPERS
# ======================================================
def _norm(s: str) -> str:
    return (s or "").strip().casefold()

class BitrixError(RuntimeError):
    """Помилка Бітрікс24 без URL вебхука: текст безпечно показувати на сторінці."""

B24_MAX_ATTEMPTS = 5
B24_RETRY_STATUSES = {429, 500, 502, 503, 504}

def _b24_error_hint(status: int, code: str) -> str:
    code = code.upper()
    if code == "QUERY_LIMIT_EXCEEDED":
        return "Забагато запитів до Бітрікс24. Спробуйте ще раз за хвилину."
    if code == "OPERATION_TIME_LIMIT":
        return "Вичерпано ліміт часу методу в Бітрікс24. Спробуйте за 10 хвилин."
    if code == "INSUFFICIENT_SCOPE":
        return "Вебхуку бракує прав (потрібен доступ до CRM)."
    if status == 401:
        return "Бітрікс24 відхилив вебхук. Перевірте WEBHOOK_URL у secrets."
    if status == 403:
        return "Бітрікс24 заборонив доступ. Перевірте права вебхука та його власника."
    if status == 404:
        return "Метод або адресу не знайдено. Перевірте WEBHOOK_URL у secrets."
    if status >= 500 or status == 429:
        return "Бітрікс24 тимчасово недоступний. Спробуйте пізніше."
    return ""

def _b24_request(method: str, timeout: int = 30, **kwargs) -> dict:
    url = f"{WEBHOOK_URL}{method}"
    for attempt in range(1, B24_MAX_ATTEMPTS + 1):
        last = attempt == B24_MAX_ATTEMPTS
        try:
            r = requests.request("POST" if "json" in kwargs else "GET", url, timeout=timeout, **kwargs)
        except (requests.ConnectionError, requests.Timeout) as exc:
            if last:
                # from None: у тексті винятку requests є URL із токеном вебхука
                raise BitrixError(f"{method}: немає зв'язку з Бітрікс24 ({type(exc).__name__}).") from None
            time.sleep(2 ** (attempt - 1))
            continue

        try:
            data = r.json()
        except ValueError:
            data = None
        body = data if isinstance(data, dict) else {}
        code = str(body.get("error") or "")

        if r.ok and isinstance(data, dict) and "error" not in data:
            return data

        # OPERATION_TIME_LIMIT знімається лише за ~10 хв, короткі повтори не допоможуть
        retryable = code.upper() != "OPERATION_TIME_LIMIT" and (
            r.status_code in B24_RETRY_STATUSES or code.upper() == "QUERY_LIMIT_EXCEEDED"
        )
        if retryable and not last:
            time.sleep(2 ** (attempt - 1))
            continue

        details = " ".join(x for x in (code, str(body.get("error_description") or "")) if x)
        hint = _b24_error_hint(r.status_code, code)
        raise BitrixError(" ".join(x for x in (f"{method}: HTTP {r.status_code}.", hint, details) if x))

def b24_get(method: str, params=None) -> dict:
    return _b24_request(method, params=params or {})

def b24_batch(method: str, params_list: list[dict]) -> list:
    """До 50 викликів методу одним HTTP-запитом. Повертає result кожного в тому ж порядку."""
    cmd = {f"c{i}": f"{method}?{urlencode(p, doseq=True)}" for i, p in enumerate(params_list)}
    data = _b24_request("batch", timeout=90, json={"halt": 0, "cmd": cmd})
    body = data.get("result") or {}
    errors = body.get("result_error") or {}
    if errors:
        err = next(iter(errors.values())) if isinstance(errors, dict) else errors[0]
        err = err if isinstance(err, dict) else {"error": str(err)}
        code = str(err.get("error") or "")
        raise BitrixError(" ".join(x for x in (
            f"{method}:", _b24_error_hint(0, code), code, str(err.get("error_description") or "")
        ) if x))
    results = body.get("result") or {}
    missing = [key for key in cmd if key not in results]
    if missing:
        # Не повертаємо неповні дані: звіт мовчки занизив би цифри
        raise BitrixError(f"{method}: Бітрікс24 повернув неповну відповідь.")
    return [results[key] for key in cmd]

def parse_dt(value: str):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except Exception:
        try:
            return datetime.strptime(value[:19], "%Y-%m-%dT%H:%M:%S")
        except Exception:
            return None

def to_local_date(dt: datetime):
    if not dt:
        return None
    if ZoneInfo is None or dt.tzinfo is None:
        return dt.date()
    return dt.astimezone(ZoneInfo(LOCAL_TZ_NAME)).date()

def local_day_bounds(target_day: date) -> tuple[str, str]:
    # Межі доби в локальному часовому поясі (ISO з офсетом) для фільтрів Bitrix
    tz = ZoneInfo(LOCAL_TZ_NAME) if ZoneInfo is not None else None
    start = datetime.combine(target_day, datetime.min.time(), tzinfo=tz)
    end = datetime.combine(target_day + timedelta(days=1), datetime.min.time(), tzinfo=tz)
    return start.isoformat(), end.isoformat()

def phone_region_group_from_raw(raw) -> str:
    # Строго за полем "Номер країни". Порожнє поле чи "Немає номеру" -> "Інше":
    # менеджер має виправити картку, а не отримати автоматичну "Україну".
    if raw is None:
        return "Інше"
    if isinstance(raw, list):
        raw = raw[0] if raw else ""
    val = str(raw).strip()
    if val == "54065":
        return "Україна"
    if val == "54067":
        return "Закордон"
    return "Інше"

def phone_region_label_from_raw(raw) -> str:
    # Для рядка угоди (може бути "Немає номеру")
    if raw is None:
        return "Немає номеру"
    if isinstance(raw, list) and raw:
        raw = raw[0]
    val = str(raw).strip()
    return PHONE_REGION_ENUM.get(val, "Немає номеру")

def region_from_phone(phone: str) -> str:
    """Країна за номером телефону: 380… (або 0XXXXXXXXX без коду) -> Україна, інший номер -> Закордон.
    Порожньо, якщо номера немає."""
    digits = re.sub(r"\D", "", str(phone or ""))
    if not digits:
        return ""
    if digits.startswith("380") or (len(digits) == 10 and digits.startswith("0")):
        return "Україна"
    return "Закордон"

def booking_method_from_raw(raw) -> str:
    # "" якщо пусте (без "Невідомо")
    if raw is None:
        return ""
    if isinstance(raw, list) and raw:
        raw = raw[0]
    val = str(raw).strip()
    if not val:
        return ""
    return BOOKING_METHOD_ENUM.get(val, "")

# ======================================================
# LEVELS
# ======================================================
LEVEL_NAMES = {1: "Взято", 2: "Дозвон", 3: "ЦА", 4: "Зацікавлені", 5: "Запис"}

def empty_counts():
    return {
        "Взято": 0,
        "Дозвон": 0,
        "ЦА": 0,
        "Зацікавлені": 0,
        "Запис": 0,
        "Онлайн-продаж": 0,
        "В дзвінку": 0,
        "В повідомленнях": 0,
        "База": 0,
    }

def add_levels(counter: dict, levels: set[int]):
    for lvl in sorted(levels):
        if lvl in LEVEL_NAMES:
            counter[LEVEL_NAMES[lvl]] += 1

def add_booking(counter: dict, booking_method: str):
    if booking_method == "Дзвінок":
        counter["В дзвінку"] += 1
    elif booking_method == "Повідомлення":
        counter["В повідомленнях"] += 1

# ======================================================
# STAGE -> LEVEL (INSTAGRAM / CRM FGM)
# ======================================================
CRM_STAGE_TO_LEVEL = {
    "C59:UC_DN9449": 0,
    "C59:UC_IJZE1R": 0,

    "C59:NEW": 1,
    "C59:EXECUTING": 1,
    "C59:UC_25G325": 1,
    "C59:UC_G1DKQI": 1,
    "C59:UC_2118IT": 1,

    "C59:UC_XO1ZPS": 2,
    "C59:FINAL_INVOICE": 2,

    "C59:UC_XJ1V70": 3,

    "C59:UC_FDDLVQ": 4,
    "C59:1": 4,
    "C59:UC_PL0BXK": 4,
    "C59:UC_L3UWWD": 4,
    "C59:UC_MBXOE8": 4,
    "C59:UC_1H0IN4": 4,

    "C59:2": 5,
}

UNSUCCESSFUL_IGNORE_59 = {"C59:UC_QA06H6", "C59:WON", "C59:UC_A7YB3V", "C59:15"}
UNSUCCESSFUL_AS_TAKEN_59 = {"C59:LOSE"}
UNSUCCESSFUL_AS_CALL_59 = {"C59:APOLOGY", "C59:14", "C59:16", "C59:17", "C59:18"}

# ======================================================
# STAGE -> LEVEL (SITE funnel 47)
# ======================================================
SITE_STAGE_TO_LEVEL = {
    # Взято = Угода в роботі > ... > не додзвон (включно) (+ Немає в месенджерах)
    "C47:UC_4LUBZ2": 1,        # Угода в роботі
    "C47:UC_J2LBU1": 1,        # Набрані
    "C47:PREPARATION": 1,      # Розсилка
    "C47:PREPAYMENT_INVOIC": 1,# 2 дзвінок
    "C47:UC_FN3M0F": 1,        # 3 дзвінок
    "C47:EXECUTING": 1,        # не додзвон
    "C47:UC_D56N3S": 1,        # Немає в месенджерах

    # Дозвон
    "C47:UC_3PMDY3": 2,        # Додзвон
    "C47:UC_TZULBZ": 2,        # Відповіли в повідомленнях

    # ЦА
    "C47:UC_U7J18A": 3,        # ЦА

    # Зацікавлені > Очікуємо бронювання
    "C47:UC_X314BU": 4,        # Зацікавлені
    "C47:UC_RYMD4E": 4,        # Очікуємо бронювання
    "C47:UC_P2WOJL": 4,        # Обирають час

    # Запис
    "C47:UC_K9ZT4D": 5,        # Запланована консультація
}

SITE_IGNORE = {
    "C47:NEW",          # Новий
    "C47:UC_DBKQMB",    # Подвійні
    "C47:WON",          # Успішна угода
}
SITE_AS_TAKEN = {"C47:LOSE"}  # Угода провалена
SITE_AS_CALL = {              # Не ЦА/Придбали/Не в пошуках — рахувати як "Дозвон"
    "C47:UC_GVG7E9",          # Не ЦА
    "C47:UC_KOEVQT",          # Придбали
    "C47:UC_0TGJPJ",          # Не в пошуках обручок
}

# ======================================================
# STAGE -> LEVEL (funnel 65 для угод Чат-бота, створених одразу в ній)
# ======================================================
# Як і при переході в 65 з інших воронок, рахуємо максимум до "Дозвон"
RINGS_BORN_IGNORE = {
    "C65:NEW",          # Новий запит
    "C65:WON",
    "C65:UC_0THY0L", "C65:UC_BWC9TT", "C65:UC_92SR19", "C65:APOLOGY",  # роздільники "----"
}
RINGS_BORN_AS_TAKEN = {
    "C65:PREPAYMENT_INVOIC",  # Взяті у роботу
    "C65:UC_A6D68J",          # Написали в бот
    "C65:UC_6S9IKE",          # НЕ НАПИСАЛИ В БОТ
    "C65:LOSE",               # Угода програна
}

def rings_born_level_from_stage(stage_id: str) -> int:
    if stage_id in RINGS_BORN_IGNORE:
        return 0
    if stage_id in RINGS_BORN_AS_TAKEN:
        return 1
    return 2  # Додзвон і далі

def site_level_from_stage(stage_id: str) -> int:
    if stage_id in SITE_IGNORE:
        return 0
    if stage_id in SITE_AS_TAKEN:
        return 1
    if stage_id in SITE_AS_CALL:
        return 2
    return SITE_STAGE_TO_LEVEL.get(stage_id, 0)

def level_from_stage(direction_key: str, category_id: int, stage_id: str) -> int:
    # direction_key: "instagram", "site" або "chatbot"
    if category_id == CAT_SITE:
        return site_level_from_stage(stage_id)
    if category_id == CAT_BASE:
        return BASE35_STAGE_LEVEL.get(stage_id, 0)

    if direction_key == "site":
        # Раніше для Сайту бралась лише воронка 47: перехід одразу в консультацію
        # (без стадії "Запланована консультація") не давав Запису.
        if category_id == CAT_CHAT_SALES:
            return 4
        if category_id in CONSULTATION_CATEGORIES:
            return 5
        return 0

    # instagram / chatbot (чат-бот працює і в 47, і в 59)

    if category_id == CAT_CRM_FGM:
        if stage_id in UNSUCCESSFUL_IGNORE_59:
            return 0
        if stage_id in UNSUCCESSFUL_AS_TAKEN_59:
            return 1
        if stage_id in UNSUCCESSFUL_AS_CALL_59:
            return 2
        return CRM_STAGE_TO_LEVEL.get(stage_id, 0)

    if category_id == CAT_CHAT_SALES:
        return 4

    if category_id in APPOINTMENT_CATEGORIES:
        return 5

    return 0

# ======================================================
# SOURCES (ID -> NAME) + BUCKET RULES
# ======================================================
SOURCE_ID_TO_NAME = {
    "CALL": "Хочу каталог обручок",
    "WEBFORM": "Хочу каталог каблучок",
    "CALLBACK": "Ціна обручки",
    "RC_GENERATOR": "Ціна каблучки",
    "STORE": "Консультація обручки",
    "2|FACEBOOK": "Консультація каблучки",
    "12|TELEGRAM": "Платина каблучки",
    "UC_75HTWO": "Даймонд Обручки",
    "UC_SBD46Q": "Даймонд Каблучки",
    "REPEAT_SALE": "Даймонд",
    "17": "Даймонд платина",
    "18": "Сертифікат каблучки",
    "19": "Сертифікат 1 грам обручки",
    "22": "Класичний каталог",
    "UC_1HZ0KB": "Каталог 375",
    "23": "Конструктор",
    "UC_FYN3AR": "Реклама Обручки",
    "24": "Лендинг",
    "25": "Обмін",
    "27": "Самі прийшли",
    "28": "Адміністратор",
    "29": "Телеграм канал",
    "31": "Фейсбук",
    "33": "Хочу додаток",
    "UC_O6X5A5": "Чат-бот",
    "UC_38YOV1": "Реклама Каблучки",
    "UC_6NOQF2": "Інші прикраси",
    "26": "По рекомендації друзів",
    "UC_PA64VK": "З каблучок в обручки",
    "UC_FENQX0": "Обручки (сторіз)",
    "UC_C0TC57": "Обручки (сторіз) - Даймонд",
    "UC_3K0GOG": "Каблучка (сторіз)",
    "UC_LE749Q": "Каблучка (сторіз) - Даймонд",
    "UC_CVY9CE": "Підбірка каблучок",
    "UC_LKUF6G": "Діамант ЧП 2025",
    "UC_SSIUWU": "Розтермінування",
    "UC_WPFWO3": "2=1 ЧП 2025",
    "UC_YTU5Y0": "Класика ЧП 2025",
    "UC_IS25OB": "Платина ЧП 2025",
    "UC_4NEBL6": "1 грам ЧП 2025",
    "UC_4487XM": "Каблучка Діаманти",
    "UC_RHTET1": "Каблучка 2026",
    "UC_BVY6UB": "2 за 1 + розтермінування",
    "UC_A59GN4": "1 грам золота",
    "UC_EXVKWF": "Даймонд 1 грам",
    "UC_OQC3IZ": "Даймонд 2=1 2025",
    "UC_KTISNO": "1 грам - інст",
    "UC_H0FXZX": "Вікторія Гарденс",
    "UC_Q55M4S": "Платина Обручки",
    "UC_4ES7KL": "ТікТок",
    "UC_27P86X": "Квіз обручки",
    "UC_BCCISU": "5 Діаман в подарунок ТГ",
    "UC_DHJKYW": "5 Діамант в подарунок інст",
    "UC_JL9RSA": "Лендинг -2=1",
    "UC_9FJEWZ": "Лендинг 1 грам",
    "UC_WEFXCG": "Лендинг Каблучки 100$",
    "34": "Лендинг Каблучки 1 грам",
    "35": "Лендинг 2 за 1 ОФФЕР",
    "UC_61JD9N": "Лендинг - стара ціна 2025",
    "UC_UGA39I": "РК лендинг основа Укр",
    "UC_UFNUCY": "РК лендинг основа Закордон",
    "UC_JRKND5": "Лендинг реклама біо",
    "UC_I4TZBI": "Лендинг раннє бронювання",
    "UC_YM6LI5": "Лендинг раннє бронювання (тест)",
    "UC_6ZN170": "Лендинг бронювання каблучки",
    "UC_0KVHEY": "Лендинг діамант каблучки",
    "UC_DEWDEX": "Лендинг умови 2027",
    "UC_UM9TLI": "Телеграм ширина ЧП 2025",
    "UC_WC44MV": "Телеграм діаманат ЧП 2025",
    "UC_ZCTGEP": "Телеграм платина ЧП 2025",
    "UC_MW9CGP": "Телеграм 2=1 ЧП 2025",
    "UC_CP8H2V": "Телеграм розтермінування ЧП 2025",
    "UC_J51RMG": "Телеграм 1 грам",
    "UC_YOEZMX": "Раннє бронювання",
    CATALOG_SITE_SOURCE_ID: "Каталог (Сайт)",
}

INSTAGRAM_SOURCE_NAMES = {
    "Хочу каталог обручок","Хочу каталог каблучок","Ціна обручки","Ціна каблучки",
    "Консультація обручки","Консультація каблучки","Платина каблучки",
    "Даймонд Обручки","Даймонд Каблучки","Даймонд","Даймонд платина",
    "Класичний каталог","Каталог 375","Реклама Обручки","Обмін","Хочу додаток",
    "Самі прийшли","Адміністратор","Фейсбук","Реклама Каблучки","Інші прикраси",
    "По рекомендації друзів","З каблучок в обручки",
    "Обручки (сторіз)","Обручки (сторіз) - Даймонд","Каблучка (сторіз)",
    "Каблучка (сторіз) - Даймонд","Підбірка каблучок","Діамант ЧП 2025",
    "Розтермінування","2=1 ЧП 2025","Класика ЧП 2025","Платина ЧП 2025",
    "1 грам ЧП 2025","Каблучка Діаманти","Каблучка 2026","2 за 1 + розтермінування",
    "Даймонд 1 грам","Даймонд 2=1 2025","1 грам - інст","Вікторія Гарденс",
    "Платина Обручки","ТікТок","5 Діамант в подарунок інст",
    "Конструктор","Сертифікат каблучки","Сертифікат 1 грам обручки","1 грам золота",
    "Раннє бронювання",
}

LANDING_SOURCE_NAMES = {
    "Лендинг -2=1",
    "Лендинг 1 грам",
    "Лендинг Каблучки 100$",
    "Лендинг Каблучки 1 грам",
    "Лендинг 2 за 1 ОФФЕР",
    "Лендинг - стара ціна 2025",
    "РК лендинг основа Укр",
    "РК лендинг основа Закордон",
    "Лендинг реклама біо",
    "Лендинг раннє бронювання",
    "Лендинг раннє бронювання (тест)",
    "Лендинг бронювання каблучки",
    "Лендинг діамант каблучки",
    "Лендинг умови 2027",
}

TELEGRAM_SOURCE_NAMES = {
    "Телеграм канал",
    "Телеграм ширина ЧП 2025",
    "Телеграм діаманат ЧП 2025",
    "Телеграм платина ЧП 2025",
    "Телеграм 2=1 ЧП 2025",
    "Телеграм розтермінування ЧП 2025",
    "Телеграм 1 грам",
    "5 Діаман в подарунок ТГ",
}

# Назви джерел, завантажені з Бітрікс24 (crm.status.list): для джерел, яких ще немає
# у довіднику SOURCE_ID_TO_NAME. Заповнюється в build_report.
DYNAMIC_SOURCE_NAMES: dict[str, str] = {}

def is_known_source(source_id: str) -> bool:
    return str(source_id or "").strip() in SOURCE_ID_TO_NAME

def source_name_from_id(source_id: str) -> str:
    sid = str(source_id or "").strip()
    return SOURCE_ID_TO_NAME.get(sid) or DYNAMIC_SOURCE_NAMES.get(sid, "")

def _looks_like_site_source(sname: str) -> bool:
    low = _norm(sname)
    return "лендинг" in low or "сайт" in low

def classify_new_source_instagram(sname: str):
    """Джерело, якого ще немає в довіднику. Окремі канали впізнаємо за назвою,
    усе інше (офери: "Обручки 2027", "Раннє бронювання" тощо) — Інстаграм."""
    low = _norm(sname)
    if _looks_like_site_source(sname):
        return None
    if "квіз" in low or "лідоген" in low:
        return "Лідогенерація"
    if "телеграм" in low or low.endswith(" тг") or " тг " in f" {low} ":
        return "Телеграм"
    return "Інстаграм"

def bucket_from_source_instagram(source_id: str, term_text: str) -> str:
    sname = source_name_from_id(source_id)
    # Джерела сайту рахуються тільки в напрямку "Сайт"
    if sname in ("Лендинг", "Каталог (Сайт)") or sname in LANDING_SOURCE_NAMES:
        return None
    # Конструктор — окрема категорія, без поділу на Ближчий час / Майбутнє
    if sname == "Конструктор":
        return "Конструктор"
    if sname in INSTAGRAM_SOURCE_NAMES:
        return "Інстаграм"
    if sname == "Чат-бот":
        return "Чат-бот"
    if sname == "Квіз обручки":
        return "Лідогенерація"
    if sname in TELEGRAM_SOURCE_NAMES:
        return "Телеграм"
    if str(source_id or "").strip() and not is_known_source(source_id):
        return classify_new_source_instagram(sname)
    return "Інше"

def bucket_from_source_site(source_id: str) -> str:
    sname = source_name_from_id(source_id)
    # ✅ Сайт: "Лендинг" (джерело 24) -> bucket "Сайт"
    if sname == "Лендинг":
        return "Сайт"
    # ✅ "Каталог (Сайт)" -> окремий bucket "Каталог"
    if sname == "Каталог (Сайт)":
        return "Каталог"
    # ✅ всі інші "лендинги" -> bucket "Лендинг"
    if sname in LANDING_SOURCE_NAMES:
        return "Лендинг"
    # Новий лендинг, якого ще немає в довіднику
    if str(source_id or "").strip() and not is_known_source(source_id) and _looks_like_site_source(sname):
        return "Лендинг"
    return None

# Угода рахується в напрямку тієї воронки, де її опрацьовували, а не за джерелом:
# напр. Чат-бот буває і в 47 (Сайт), і в 59 (Інстаграм)
WORK_FUNNEL_DIRECTION = {CAT_SITE: "site", CAT_CRM_FGM: "instagram"}

def work_funnel_on_day(history_rows, target_day: date):
    # Остання робоча воронка (47 або 59) в історії стадій до кінця дня звіту включно
    last_dt = None
    last_cat = None
    for row in history_rows:
        cat = int(row.get("CATEGORY_ID", -1))
        if cat not in WORK_FUNNEL_DIRECTION:
            continue
        dt = parse_dt(row.get("CREATED_TIME"))
        if not dt:
            continue
        d = to_local_date(dt)
        if d is None or d > target_day:
            continue
        if last_dt is None or dt > last_dt:
            last_dt = dt
            last_cat = cat
    return last_cat

def deal_direction(history_rows, target_day: date, source_id: str) -> str:
    # Чат-бот — окремий напрямок, у якій би воронці (47, 59, 65) його не опрацьовували
    if str(source_id or "").strip() == CHAT_BOT_SOURCE_ID:
        return "chatbot"
    cat = work_funnel_on_day(history_rows, target_day)
    if cat is not None:
        return WORK_FUNNEL_DIRECTION[cat]
    # Угода не була в робочих воронках (напр. створена одразу в 65) — за джерелом
    return "site" if bucket_from_source_site(source_id) else "instagram"

def deal_bucket(direction_key: str, source_id: str, term_text: str) -> str:
    if direction_key == "chatbot":
        return "Чат-бот"
    if direction_key == "site":
        return bucket_from_source_site(source_id) or "Інше"
    return bucket_from_source_instagram(source_id, term_text) or "Інше"

def instagram_term_segment(term_text: str) -> str:
    return "Ближчий час" if _norm(term_text) == _norm("Ближчим часом") else "Майбутнє"

# ======================================================
# USERFIELD ENUM MAP (TERM)
# ======================================================
@st.cache_data(ttl=3600, show_spinner=False)
def fetch_deal_userfield_enum_map(field_name: str) -> dict:
    params = {"filter[FIELD_NAME]": field_name}
    data = b24_get("crm.deal.userfield.list", params)
    res = data.get("result", [])
    if isinstance(res, dict):
        res = [res]
    if not isinstance(res, list) or not res:
        return {}
    field = res[0] if isinstance(res[0], dict) else {}
    enum_list = field.get("LIST") or field.get("list") or []
    out = {}
    if isinstance(enum_list, list):
        for it in enum_list:
            if not isinstance(it, dict):
                continue
            eid = str(it.get("ID") or "").strip()
            val = str(it.get("VALUE") or "").strip()
            if eid:
                out[eid] = val
    return out

def term_text_from_raw(raw, enum_map: dict) -> str:
    if raw is None:
        return ""
    if isinstance(raw, list) and raw:
        raw = raw[0]
    if isinstance(raw, dict):
        raw = raw.get("VALUE") or raw.get("value") or ""
    s = str(raw).strip()
    if not s:
        return ""
    return enum_map.get(s, s)

BASE35_STAGE_LEVEL: dict = {}  # стадія воронки 35 «База» -> рівень (заповнюється на початку звіту)

# Стадії воронки 35 «База (обручки)» -> рівень. Рівень включає всі рівні лівіше
# (ЦА = Взято, Дозвон, ЦА). Ключ — назва стадії (нижній регістр), або її початок.
BASE35_LEVEL_BY_NAME = {
    "2 стадія": 0,                        # відклали підбір — лежить, поки не візьмуть як базу
    "новий лід (клієнт з каблуч": 1,      # нові картки «Клієнт з бази каблучок»
    "2-3 дзвінок": 1,                     # недодзвон
    "вийшов у переписці": 2,              # відписав на розсилку після недодзвону = Додзвон
    "ца на потім": 2,                     # обручки потрібні на потім — Взято, Дозвон (без ЦА)
    "ца актуально зараз": 3,
    "зацікавлені в консультації": 4,
    "обирають час": 4,
    "запланована консультація": 5,        # фінал: далі картку переводять у воронку за форматом запису
}

def _base35_level_from_name(name: str) -> int | None:
    n = _norm(name)
    for key, level in BASE35_LEVEL_BY_NAME.items():
        if n == key or n.startswith(key):
            return level
    return None  # невідома стадія — рівня не дає, показується в таблиці відповідностей

@st.cache_data(ttl=3600, show_spinner=False)
def fetch_base35_stage_levels() -> dict:
    try:
        data = b24_get("crm.status.list", {"filter[ENTITY_ID]": f"DEAL_STAGE_{CAT_BASE}"})
    except BitrixError:
        return {}
    out = {}
    for it in data.get("result", []) or []:
        if not isinstance(it, dict) or not it.get("STATUS_ID"):
            continue
        out[str(it["STATUS_ID"])] = {"name": str(it.get("NAME") or ""),
                                     "level": _base35_level_from_name(str(it.get("NAME") or ""))}
    return out

@st.cache_data(ttl=3600, show_spinner=False)
def fetch_source_names() -> dict:
    """Усі джерела з Бітрікс24: ID -> назва (щоб нові джерела мали назву, а не код)."""
    try:
        data = b24_get("crm.status.list", {"filter[ENTITY_ID]": "SOURCE"})
    except BitrixError:
        return {}
    return {
        str(it.get("STATUS_ID") or "").strip(): str(it.get("NAME") or "").strip()
        for it in data.get("result", []) or []
        if isinstance(it, dict) and it.get("STATUS_ID")
    }

def enum_id_from_raw(raw) -> str:
    # Поле-список: ID варіанта (рядок, число або список з одного значення)
    if isinstance(raw, list):
        raw = raw[0] if raw else ""
    if isinstance(raw, dict):
        raw = raw.get("ID") or raw.get("VALUE") or ""
    return str(raw or "").strip()

def _name_tokens(text: str) -> frozenset:
    return frozenset(re.findall(r"\w+", _norm(text)))

@st.cache_data(ttl=3600, show_spinner=False)
def fetch_bitrix_user_full_name(user_id: int) -> str:
    """Прізвище та ім'я з профілю Бітрікс24. Порожньо, якщо вебхуку бракує прав (scope user)."""
    try:
        data = b24_get("user.get", {"ID": int(user_id)})
    except BitrixError:
        return ""
    result = data.get("result") or []
    profile = result[0] if isinstance(result, list) and result else {}
    if not isinstance(profile, dict):
        return ""
    return " ".join(str(profile.get(k) or "").strip() for k in ("LAST_NAME", "NAME") if profile.get(k)).strip()

def match_planner_options_by_name(name_text: str, enum_map: dict) -> tuple[set[str], str]:
    name = _name_tokens(name_text)
    if not name:
        return set(), "not_found"
    matches = {
        option_id for option_id, label in enum_map.items()
        if _norm(label) not in PLANNER_EMPTY_LABELS
        and _name_tokens(label)
        and (name <= _name_tokens(label) or _name_tokens(label) <= name)
    }
    if not matches:
        return set(), "not_found"
    if len(matches) > 1:
        return set(), "ambiguous"
    return matches, "matched"

def resolve_planner_options(user: dict, enum_map: dict, bitrix_full_name: str = "") -> tuple[set[str], str]:
    """Варіанти поля "Менеджер, який запланував консультацію", що відповідають менеджеру.

    1) USERS.<login>.planner_option_id у secrets (якщо задано вручну);
    2) повне ім'я з профілю Бітрікс24 (за manager_id);
    3) ім'я з налаштувань входу.
    Порядок слів неважливий: "Даніела Джох" == "Джох Даніела".
    Повертає (ID варіантів, статус): "secret", "matched", "not_found" або "ambiguous".
    """
    explicit = user.get("planner_option_id")
    if explicit not in (None, "", []):
        values = explicit if isinstance(explicit, (list, tuple)) else [explicit]
        return {str(v).strip() for v in values if str(v).strip()}, "secret"
    status = "not_found"
    for name_text in (bitrix_full_name, str(user.get("name") or "")):
        options, status = match_planner_options_by_name(name_text, enum_map)
        if options:
            return options, status
    return set(), status

def user_id_from_raw(raw) -> int:
    # Поле типу "Співробітник": ID користувача (буває рядком, числом або списком)
    if isinstance(raw, list):
        raw = raw[0] if raw else None
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return 0

def bitrix_portal_url() -> str:
    # https://<портал>/rest/<user>/<token>/ -> https://<портал>
    return WEBHOOK_URL.split("/rest/")[0].rstrip("/")

def deal_url(deal_id: int) -> str:
    return f"{bitrix_portal_url()}/crm/deal/details/{int(deal_id)}/"

# ======================================================
# FETCH: DEALS + STAGEHISTORY
# ======================================================
STAGEHISTORY_PAGE = 50   # розмір сторінки Бітрікс24, фіксований
STAGEHISTORY_BATCH = 25  # сторінок в одному batch-запиті (максимум 50)

def fetch_deal_ids_with_stage_change_on_day(target_day: date, categories: list[int]) -> list[int]:
    # Беремо угоди за історією стадій, а не за DATE_MODIFY:
    # DATE_MODIFY — дата ОСТАННЬОЇ зміни картки, тож будь-яка пізніша правка
    # викидала угоду зі звіту за минулий день.
    day_start, day_end = local_day_bounds(target_day)
    params = {
        "entityTypeId": 2,
        "filter[>=CREATED_TIME]": day_start,
        "filter[<CREATED_TIME]": day_end,
        "filter[CATEGORY_ID][]": categories,
        "order[ID]": "ASC",  # стабільний порядок: за сьогодні записи додаються під час вибірки
        "select[]": ["ID", "OWNER_ID", "CATEGORY_ID"],
    }
    wanted = set(categories)
    ids = set()
    start = 0
    while True:
        # Сторінок за день бувають сотні: по одній вони впираються в ліміт запитів (503)
        starts = range(start, start + STAGEHISTORY_PAGE * STAGEHISTORY_BATCH, STAGEHISTORY_PAGE)
        pages = b24_batch("crm.stagehistory.list", [{**params, "start": n} for n in starts])
        finished = False
        for page in pages:
            items = page.get("items", []) if isinstance(page, dict) else []
            for it in items:
                if int(it.get("CATEGORY_ID", -1)) in wanted:
                    ids.add(int(it.get("OWNER_ID")))
            if len(items) < STAGEHISTORY_PAGE:
                finished = True
                break
        if finished:
            break
        start = starts[-1] + STAGEHISTORY_PAGE
    return sorted(ids)

def fetch_deals_by_ids(manager_id: int, deal_ids: list[int], planner_options: set[str] = frozenset()):
    """Угоди менеджера: де він відповідальний, а також де він у полі "Менеджер, який
    запланував консультацію" — відповідальним там уже може бути інший співробітник."""
    by_id = {}
    queries = [("filter[ASSIGNED_BY_ID]", manager_id)]
    if planner_options:
        queries.append((f"filter[{PLANNER_FIELD}][]", sorted(planner_options)))
    for filter_key, filter_value in queries:
        for d in _fetch_deals_by_ids_filtered(filter_key, filter_value, deal_ids):
            by_id[int(d.get("ID"))] = d
    return [by_id[k] for k in sorted(by_id)]

def _fetch_deals_by_ids_filtered(filter_key, filter_value, deal_ids: list[int]):
    deals = []
    chunk_size = 50
    for i in range(0, len(deal_ids), chunk_size):
        params = {
            "filter[ID][]": deal_ids[i:i + chunk_size],
            **({filter_key: filter_value} if filter_key else {}),
            "select[]": [
                "ID", "TITLE", "STAGE_ID", "CATEGORY_ID", "DATE_MODIFY",
                "ASSIGNED_BY_ID",
                "CONTACT_ID", "SOURCE_ID",
                "UTM_SOURCE",
                "UTM_MEDIUM",
                "UTM_CAMPAIGN",
                "UTM_CONTENT",
                "UTM_TERM",
                TERM_FIELD, PHONE_REGION_FIELD, BOOKING_METHOD_FIELD,
                PLANNER_FIELD, "DATE_CREATE",
            ],
            "start": 0
        }
        while True:
            data = b24_get("crm.deal.list", params)
            deals.extend(data.get("result", []))
            if data.get("next") is None:
                break
            params["start"] = data["next"]
    return deals

def fetch_stagehistory(deal_id: int, limit: int = 2000):
    params = {
        "entityTypeId": 2,
        "filter[OWNER_ID]": deal_id,
        "order[CREATED_TIME]": "ASC",
        "select[]": ["CREATED_TIME", "STAGE_ID", "CATEGORY_ID"],
        "start": 0
    }
    rows = []
    while True:
        data = b24_get("crm.stagehistory.list", params)
        items = (data.get("result") or {}).get("items", [])
        if isinstance(items, list):
            rows.extend(items)
        if data.get("next") is None:
            break
        params["start"] = data["next"]
        if len(rows) >= limit:
            rows = rows[-limit:]
            break
    return rows

# ======================================================
# CONTACT PHONES
# ======================================================
def normalize_phone(phones):
    if not phones:
        return ""
    if isinstance(phones, str):
        return phones.strip()
    if isinstance(phones, list):
        for x in phones:
            if isinstance(x, dict):
                v = (x.get("VALUE") or "").strip()
                if v:
                    return v
    return ""

def fetch_contacts_phones(contact_ids: list[int]) -> dict[int, str]:
    contact_ids = [int(x) for x in contact_ids if x]
    contact_ids = sorted(set(contact_ids))
    if not contact_ids:
        return {}
    phones = {}
    chunk_size = 50
    for i in range(0, len(contact_ids), chunk_size):
        chunk = contact_ids[i:i + chunk_size]
        params = {
            "filter[ID][]": chunk,
            "select[]": ["ID", "PHONE"],
            "start": 0
        }
        while True:
            data = b24_get("crm.contact.list", params)
            res = data.get("result", [])
            for c in res:
                cid = int(c.get("ID"))
                phones[cid] = normalize_phone(c.get("PHONE"))
            if data.get("next") is None:
                break
            params["start"] = data["next"]
    return phones

# ======================================================
# STAGEHISTORY ANALYSIS
# ======================================================
def last_stage_key_before_day(history_rows, target_day: date):
    last_dt = None
    last_key = None
    for row in history_rows:
        dt = parse_dt(row.get("CREATED_TIME"))
        if not dt:
            continue
        d = to_local_date(dt)
        if d is None or d >= target_day:
            continue
        if last_dt is None or dt > last_dt:
            last_dt = dt
            last_key = (int(row.get("CATEGORY_ID", -1)), row.get("STAGE_ID", ""))
    return last_dt, last_key

def has_real_stage_change_on_day(history_rows, target_day: date) -> bool:
    _, prev_key = last_stage_key_before_day(history_rows, target_day)
    if prev_key is None:
        for row in history_rows:
            dt = parse_dt(row.get("CREATED_TIME"))
            if not dt:
                continue
            if to_local_date(dt) == target_day:
                return True
        return False
    for row in history_rows:
        dt = parse_dt(row.get("CREATED_TIME"))
        if not dt:
            continue
        if to_local_date(dt) != target_day:
            continue
        key = (int(row.get("CATEGORY_ID", -1)), row.get("STAGE_ID", ""))
        if key != prev_key:
            return True
    return False

def last_stage_change_before_day(history_rows, target_day: date):
    last_dt = None
    for row in history_rows:
        dt = parse_dt(row.get("CREATED_TIME"))
        if not dt:
            continue
        d = to_local_date(dt)
        if d is None:
            continue
        if d < target_day:
            if last_dt is None or dt > last_dt:
                last_dt = dt
    return last_dt

def born_in_category(history_rows, category_id: int) -> bool:
    # Угода створена одразу в цій воронці (перший запис історії стадій)
    first_dt = None
    first_cat = None
    for row in history_rows:
        dt = parse_dt(row.get("CREATED_TIME"))
        if not dt:
            continue
        if first_dt is None or dt < first_dt:
            first_dt = dt
            first_cat = int(row.get("CATEGORY_ID", -1))
    return first_cat == category_id

def max_levels_before_and_on_day(direction_key: str, history_rows, target_day: date, rings_by_stage: bool = False):
    # rings_by_stage: угода створена одразу в 65 — рівні в 65 рахуються за її стадіями
    max_before = 0
    max_today = 0
    had_today = False

    for row in history_rows:
        dt = parse_dt(row.get("CREATED_TIME"))
        if not dt:
            continue

        cat = int(row.get("CATEGORY_ID", -1))
        stg = row.get("STAGE_ID", "")

        if rings_by_stage and cat == CAT_RINGS_TO_OTHER:
            lvl = rings_born_level_from_stage(stg)
        else:
            lvl = level_from_stage(direction_key, cat, stg)
        if lvl <= 0:
            continue

        d = to_local_date(dt)
        if d is None:
            continue

        if d < target_day:
            max_before = max(max_before, lvl)
        elif d == target_day:
            had_today = True
            max_today = max(max_today, lvl)

    return had_today, max_before, max_today

def levels_gained_on_day(direction_key: str, history_rows, target_day: date, rings_by_stage: bool = False):
    had_today, max_before, max_today = max_levels_before_and_on_day(direction_key, history_rows, target_day, rings_by_stage)

    if not had_today:
        return set(), "Не було змін статусів у цей день", max_before, max_today
    if max_today <= max_before:
        return set(), "Статус не піднявся вище (повторна робота)", max_before, max_today

    return set(range(max_before + 1, max_today + 1)), "OK", max_before, max_today

def moved_to_category_on_day(history_rows, target_day: date, category_id: int) -> bool:
    _, prev_key = last_stage_key_before_day(history_rows, target_day)
    prev_cat = prev_key[0] if prev_key else None

    day_rows = []
    for row in history_rows:
        dt = parse_dt(row.get("CREATED_TIME"))
        if not dt:
            continue
        if to_local_date(dt) == target_day:
            day_rows.append((dt, int(row.get("CATEGORY_ID", -1))))

    for _, cat in sorted(day_rows, key=lambda x: x[0]):
        if cat == category_id and prev_cat != category_id:
            return True
        prev_cat = cat

    return False

def was_in_category_before_day(history_rows, target_day: date, category_id: int) -> bool:
    for row in history_rows:
        dt = parse_dt(row.get("CREATED_TIME"))
        if not dt:
            continue
        d = to_local_date(dt)
        if d is not None and d < target_day and int(row.get("CATEGORY_ID", -1)) == category_id:
            return True
    return False

def deal_belongs_to_manager(deal: dict, history_rows, target_day: date, manager_id: int,
                            planner_options: set[str], planner_empty_ids: set[str]) -> bool:
    """Чий це результат за день.

    Якщо в цей день угоду записали на консультацію (перехід у 61/63/41) і заповнене
    поле "Менеджер, який запланував консультацію" — угода належить тому, хто в полі,
    навіть якщо відповідальним уже став консультант. Інакше — поточному відповідальному.
    Якщо варіант менеджера в полі не визначено — лишаємо стару логіку (відповідальний).
    """
    assigned = user_id_from_raw(deal.get("ASSIGNED_BY_ID"))
    planner = enum_id_from_raw(deal.get(PLANNER_FIELD))
    if planner_options and planner and planner not in planner_empty_ids and any(
        moved_to_category_on_day(history_rows, target_day, c) for c in CONSULTATION_CATEGORIES
    ):
        return planner in planner_options
    return assigned == int(manager_id)

def is_base_rings_source(source_id: str) -> bool:
    return _norm(source_name_from_id(source_id)) in BASE_RINGS_SOURCE_NAMES

def _sorted_history(history_rows):
    rows = []
    for r in history_rows:
        dt = parse_dt(r.get("CREATED_TIME"))
        if dt:
            rows.append((dt, r))
    return sorted(rows, key=lambda x: x[0])

def base_session_start(history_rows, deal_created, target_day: date):
    """Підйом картки з бази: зміна стадії, перед якою картка BASE_IDLE_DAYS+ днів стояла без руху,
    і картку створено в попередньому календарному місяці (або раніше) відносно цієї зміни.
    Обидві умови — разом. З моменту підйому всі наступні рухи — теж база.
    Повертає (відсортована історія, індекс останнього підйому до кінця дня або None)."""
    rows = _sorted_history(history_rows)
    if len(rows) < 2:
        return rows, None
    created_dt = parse_dt(deal_created) if deal_created else None
    created = to_local_date(created_dt) if created_dt else to_local_date(rows[0][0])
    start = None
    for i in range(1, len(rows)):
        day = to_local_date(rows[i][0])
        if day > target_day:
            break
        prev = to_local_date(rows[i - 1][0])
        if (day - prev).days >= BASE_IDLE_DAYS and (created.year, created.month) < (day.year, day.month):
            start = i
    return rows, start

def base35_session_start(rows, target_day: date):
    """Воронка 35 «База»: угода точно база, правило місяця/14 днів не потрібне.
    Відлік — від останнього входу у воронку 35 (або пізнішого підйому після 14+ днів без руху)."""
    start = None
    for i, (dt, r) in enumerate(rows):
        day = to_local_date(dt)
        if day > target_day:
            break
        in_base = int(r.get("CATEGORY_ID", -1)) == CAT_BASE
        prev_in_base = i > 0 and int(rows[i - 1][1].get("CATEGORY_ID", -1)) == CAT_BASE
        if in_base and not prev_in_base:
            start = i
        elif start is not None and i > 0 and (day - to_local_date(rows[i - 1][0])).days >= BASE_IDLE_DAYS:
            start = i
    return start

def base_levels_on_day(direction_key: str, rows, start: int, target_day: date) -> set[int]:
    """Рівні бази рахуються з нуля від підйому, з усіма рівнями лівіше:
    картка була на ЦА, її перевели в Запис — Взято, Дозвон, ЦА, Зацікавлені, Запис."""
    max_before = max_today = 0
    for dt, r in rows[start:]:
        day = to_local_date(dt)
        lvl = level_from_stage(direction_key, int(r.get("CATEGORY_ID", -1)), str(r.get("STAGE_ID") or ""))
        if day < target_day:
            max_before = max(max_before, lvl)
        elif day == target_day:
            max_today = max(max_today, lvl)
    return set(range(max_before + 1, max_today + 1))

def explain_not_owner(deal: dict, history_rows, target_day: date, planner_options: set[str],
                      planner_status: str, planner_empty_ids: set[str], planner_enum: dict) -> str:
    """Людське пояснення, чому угода зарахована іншому менеджеру."""
    assigned = user_id_from_raw(deal.get("ASSIGNED_BY_ID"))
    assigned_name = (fetch_bitrix_user_full_name(assigned) if assigned else "") or f"ID {assigned}"
    planner = enum_id_from_raw(deal.get(PLANNER_FIELD))
    planner_label = planner_enum.get(planner, planner) if planner else ""
    booked_today = any(moved_to_category_on_day(history_rows, target_day, c) for c in CONSULTATION_CATEGORIES)

    if booked_today and planner and planner not in planner_empty_ids and planner_options:
        return (f"Угоду в цей день записали на консультацію, і в полі «Менеджер, який запланував "
                f"консультацію» вказано «{planner_label}». Запис зараховано цьому менеджеру. "
                "Якщо запис ваш — виправте поле в картці і сформуйте звіт ще раз.")
    if booked_today and not planner_options:
        return ("Угоду в цей день записали на консультацію, але звіт не зміг знайти вас у списку поля "
                f"«Менеджер, який запланував консультацію» (статус: {planner_status}). Тому угода "
                f"рахується за відповідальним — зараз це {assigned_name}. Напишіть адміністратору звіту.")
    if booked_today:
        empty = f"«{planner_label}»" if planner_label else "порожнє"
        return ("Угоду в цей день записали на консультацію, але поле «Менеджер, який запланував "
                f"консультацію» — {empty}. Тому угода рахується за відповідальним — зараз це "
                f"{assigned_name}. Заповніть поле своїм ім'ям і сформуйте звіт ще раз.")
    return (f"Відповідальний за угоду — {assigned_name}, а в цей день її не переводили у воронку "
            "консультацій (онлайн / офлайн / ВГ), тому зараховується відповідальному.")

def fetch_deal_ids_by_phone(phone: str, limit: int = 10) -> list[int]:
    digits = re.sub(r"\D", "", phone)
    variants = {digits, "+" + digits}
    if len(digits) == 10 and digits.startswith("0"):
        variants |= {"38" + digits, "+38" + digits}
    found = b24_get("crm.duplicate.findbycomm", {
        "entity_type": "CONTACT", "type": "PHONE", "values[]": sorted(variants),
    }).get("result") or {}
    contact_ids = found.get("CONTACT", []) if isinstance(found, dict) else []
    deal_ids = set()
    for cid in contact_ids[:20]:
        data = b24_get("crm.deal.list", {
            "filter[CONTACT_ID]": int(cid), "order[ID]": "DESC", "select[]": ["ID"],
        })
        deal_ids.update(int(d["ID"]) for d in data.get("result", []))
    return sorted(deal_ids, reverse=True)[:limit]

def parse_deal_query(text: str) -> tuple[list[int], str]:
    """Номер угоди, посилання на картку або телефон -> (ID угод, як шукали)."""
    text = (text or "").strip()
    m = re.search(r"/deal/details/(\d+)", text)
    if m:
        return [int(m.group(1))], "посилання"
    digits = re.sub(r"\D", "", text)
    if not digits:
        return [], ""
    if len(digits) >= 9:
        return fetch_deal_ids_by_phone(digits), "телефон"
    return [int(digits)], "номер угоди"

def diagnose_deals(deal_ids: list[int], manager_id: int, target_day: date, user: dict) -> list[dict]:
    results = []
    active = []
    for deal_id in deal_ids:
        history = fetch_stagehistory(deal_id)
        day_rows = [r for r in history
                    if (dt := parse_dt(r.get("CREATED_TIME"))) and to_local_date(dt) == target_day
                    and int(r.get("CATEGORY_ID", -1)) in ALL_CATEGORIES]
        if not history:
            results.append({"deal_id": deal_id, "text": "Угоду не знайдено або в неї немає історії стадій."})
        elif not day_rows:
            last = max((parse_dt(r.get("CREATED_TIME")) for r in history if parse_dt(r.get("CREATED_TIME"))),
                       default=None)
            when = to_local_date(last).strftime("%d.%m.%Y") if last else "—"
            results.append({"deal_id": deal_id, "text":
                            f"У цей день угода не змінювала стадію у воронках звіту. Остання зміна стадії: {when}. "
                            "Якщо запис був сьогодні — перевірте, чи угоду справді перевели у воронку консультацій."})
        else:
            active.append(deal_id)
    if active:
        trace = {}
        build_report(manager_id, target_day, user, only_deal_ids=active, trace=trace)
        for deal_id in active:
            results.append({"deal_id": deal_id, "text": trace.get(deal_id, "Угоду не вдалося прочитати.")})
    return sorted(results, key=lambda r: -r["deal_id"])

# ======================================================
# REPORT
# ======================================================
def build_report(manager_id: int, target_day: date, user: dict, only_deal_ids=None, trace=None):
    """Звіт за день одразу по всіх напрямках: Інстаграм, Сайт, Чат-бот.

    only_deal_ids + trace — режим перевірки «Чому угоди немає у звіті?»: рахуються лише ці
    угоди (без фільтра за менеджером), а в trace[deal_id] пишеться, на якому кроці угода
    випала або що їй зараховано.
    """
    categories = ALL_CATEGORIES

    def note(deal_id, text):
        if trace is not None:
            trace[deal_id] = text

    DYNAMIC_SOURCE_NAMES.clear()
    DYNAMIC_SOURCE_NAMES.update(fetch_source_names())
    base35_stages = fetch_base35_stage_levels()
    BASE35_STAGE_LEVEL.clear()
    BASE35_STAGE_LEVEL.update({sid: info["level"] or 0 for sid, info in base35_stages.items()})

    planner_enum = fetch_deal_userfield_enum_map(PLANNER_FIELD)
    planner_options, planner_status = resolve_planner_options(
        user, planner_enum, fetch_bitrix_user_full_name(manager_id)
    )
    planner_empty_ids = {oid for oid, label in planner_enum.items() if _norm(label) in PLANNER_EMPTY_LABELS}

    if only_deal_ids is not None:
        deals_day = _fetch_deals_by_ids_filtered(None, None, list(only_deal_ids))
    else:
        deal_ids = fetch_deal_ids_with_stage_change_on_day(target_day, categories)
        deals_day = fetch_deals_by_ids(manager_id, deal_ids, planner_options)

    contact_ids = []
    for d in deals_day:
        cid = d.get("CONTACT_ID")
        if cid:
            contact_ids.append(int(cid))
    phones_map = fetch_contacts_phones(contact_ids)

    term_enum_map = fetch_deal_userfield_enum_map(TERM_FIELD)

    totals = {key: empty_counts() for key in DIRECTIONS}
    # direction -> region -> category_label -> source_name -> counts
    tables = {key: defaultdict(lambda: defaultdict(lambda: defaultdict(empty_counts))) for key in DIRECTIONS}

    ignored_no_real_stage_change = 0
    skipped = Counter()
    rows = []
    no_region_deals = []          # враховані угоди без країни: менеджер має виправити поле
    new_sources = {}              # source_id -> {"name", "direction", "category", "deals"}

    def add_row(**values):
        row = {
            "Угода №": values["deal_id"],
            "Посилання": deal_url(values["deal_id"]),
            "Напрямок": DIRECTIONS[values["direction_key"]],
            "Номер телефона": values["phone"],
            "Назва картки": values["title"],
            "Поточний статус": values["status"],
            "Джерело (ID)": values["source_id"],
            "Джерело": values["source_name"],
            "Термін": values["term_text"],
            "Країна номера": values["region_label"],
            "Категорія": values["category"],
            "Інстаграм сегмент": values.get("insta_term", ""),
            "Спосіб запису": values["booking_method"],
            "Результат": values["result"],
            "Причина / коментар": values.get("reason", ""),
        }
        rows.append(row)
        if values.get("region_group") == "Інше":
            no_region_deals.append(row)

    for d in deals_day:
        deal_id = int(d.get("ID"))
        title = d.get("TITLE", "—")
        cat_now = int(d.get("CATEGORY_ID", -1))
        stage_now = d.get("STAGE_ID", "")
        contact_id = int(d.get("CONTACT_ID") or 0)
        phone = phones_map.get(contact_id, "")

        source_id = str(d.get("SOURCE_ID") or "").strip()
        source_name = source_name_from_id(source_id) or source_id or "Без джерела"

        utm_campaign = str(d.get("UTM_CAMPAIGN") or "").strip().lower()

        # Джерело 24 (Лендинг): органіка або реклама
        if source_id == "24":
            if utm_campaign == "bio":
                source_name = "Лендинг (органіка)"
            else:
                source_name = "Лендинг (реклама)"

        term_raw = d.get(TERM_FIELD, "")
        term_text = term_text_from_raw(term_raw, term_enum_map)

        region_raw = d.get(PHONE_REGION_FIELD)
        region_group = phone_region_group_from_raw(region_raw)
        region_label = phone_region_label_from_raw(region_raw)

        booking_raw = d.get(BOOKING_METHOD_FIELD)
        booking_method = booking_method_from_raw(booking_raw)

        # Подвійні у воронці 47 не рахуються в жодному напрямку (там бувають і угоди Чат-бота)
        if stage_now == "C47:UC_DBKQMB":
            note(deal_id, "Угода у стадії «Подвійні» (воронка Сайт) — такі не рахуються.")
            continue

        history = fetch_stagehistory(deal_id)

        # Чия це угода за цей день (запис на консультацію — за полем "хто запланував")
        if not deal_belongs_to_manager(d, history, target_day, manager_id, planner_options, planner_empty_ids):
            note(deal_id, explain_not_owner(d, history, target_day, planner_options, planner_status,
                                            planner_empty_ids, planner_enum))
            continue

        direction_key = deal_direction(history, target_day, source_id)
        # Чат-бот: якщо менеджер не заповнив країну — визначаємо за кодом номера
        # Номера немає зовсім — країну ще не визначити, такі угоди рахуються в Україну.
        if direction_key == "chatbot" and region_group == "Інше":
            phone_region = region_from_phone(phone)
            if phone_region:
                region_group = phone_region
                region_label = f"{phone_region} (за номером)"
            else:
                region_group = "Україна"
                region_label = "Україна (без номера)"
        bucket = deal_bucket(direction_key, source_id, term_text)
        status = f"{cat_now}:{stage_now}"
        common = dict(
            deal_id=deal_id, direction_key=direction_key, phone=phone, title=title, status=status,
            source_id=source_id, source_name=source_name, term_text=term_text,
            region_label=region_label, booking_method=booking_method,
        )
        total = totals[direction_key]
        table = tables[direction_key]

        # Угоди Чат-бота, створені одразу в 65, рахуються за стадіями 65, а не як перехід у воронку:
        # інакше "Взято, Дозвон" ставились у день створення, а не в день, коли угоду взяли
        born_in_rings = source_id == CHAT_BOT_SOURCE_ID and born_in_category(history, CAT_RINGS_TO_OTHER)
        moved_to_rings_today = not born_in_rings and moved_to_category_on_day(history, target_day, CAT_RINGS_TO_OTHER)

        # ---------- БАЗА ----------
        base_category = None
        base_levels = None
        sorted_rows = _sorted_history(history)
        base35_start = base35_session_start(sorted_rows, target_day)
        if base35_start is not None:
            # Воронка 35: напрямок і категорія бази — за джерелом
            if direction_key != "chatbot":
                direction_key = "site" if bucket_from_source_site(source_id) else "instagram"
                total = totals[direction_key]
                table = tables[direction_key]
                common["direction_key"] = direction_key
            base_category = (BASE_RINGS_CATEGORY if is_base_rings_source(source_id)
                             else BASE_CATEGORY_BY_DIRECTION.get(direction_key, "База"))
            base_levels = base_levels_on_day(direction_key, sorted_rows, base35_start, target_day)
        elif direction_key != "chatbot":
            sorted_rows, base_start = base_session_start(history, d.get("DATE_CREATE"), target_day)
            if base_start is not None:
                base_levels = base_levels_on_day(direction_key, sorted_rows, base_start, target_day)
            if is_base_rings_source(source_id):
                base_category = BASE_RINGS_CATEGORY  # без правила місяця і 14 днів
            elif source_id in BASE_INSTAGRAM_SOURCE_IDS:
                base_category = "База"               # «З каблучок в обручки»: без правила місяця і 14 днів
            elif base_start is not None:
                base_category = BASE_CATEGORY_BY_DIRECTION.get(direction_key)
            if base_category and base_start is None:
                base_levels = None                   # свіжа картка — рівні як звичайно
        if base_category:
            if not has_real_stage_change_on_day(history, target_day):
                ignored_no_real_stage_change += 1
                note(deal_id, "У цей день не було реальної зміни стадії (лише повтор тієї самої стадії).")
                continue
            if base_levels is None:
                base_levels, base_reason, _, _ = levels_gained_on_day(direction_key, history, target_day, born_in_rings)
            else:
                base_reason = "база: рівні з нуля від підйому картки"
            online_sale_today = (
                moved_to_category_on_day(history, target_day, CAT_CHAT_SALES)
                and not was_in_category_before_day(history, target_day, CAT_CHAT_SALES)
            )
            if not base_levels and not online_sale_today:
                skipped[base_reason] += 1
                note(deal_id, f"Угода рахується як «{base_category}», але в цей день не піднялася на новий рівень.")
                continue
            cell = table[region_group][base_category][source_name]
            total["База"] += 1
            add_levels(total, base_levels)
            add_levels(cell, base_levels)
            if 5 in base_levels:
                add_booking(total, booking_method)
                add_booking(cell, booking_method)
            if online_sale_today:
                total["Онлайн-продаж"] += 1
                cell["Онлайн-продаж"] += 1
            result_parts = [LEVEL_NAMES[l] for l in sorted(base_levels)]
            if online_sale_today:
                result_parts.append("Онлайн-продаж")
            add_row(**common, category=base_category, region_group=region_group,
                    result="ДЕНЬ: " + ", ".join(result_parts),
                    reason=("воронка 35 «База»" if base35_start is not None else
                            "джерело «Клієнт з бази каблучок»" if base_category == BASE_RINGS_CATEGORY else
                            "джерело «З каблучок в обручки»" if source_id in BASE_INSTAGRAM_SOURCE_IDS else
                            f"стара картка (створена в минулому місяці), {BASE_IDLE_DAYS}+ днів без руху — база"))
            note(deal_id, f"Зараховано як «{base_category}»: " + ", ".join(result_parts)
                 + f" ({DIRECTIONS[direction_key]}, {region_group}).")
            continue

        if moved_to_rings_today:
            category_label = bucket
            add_levels(total, {1, 2})
            add_levels(table[region_group][category_label][source_name], {1, 2})

            add_row(**common, category=category_label, region_group=region_group,
                    result="ДЕНЬ: Взято, Дозвон",
                    reason="CATEGORY 65: перехід у воронку Каблучки ЦА Ближчим часом")
            note(deal_id, f"Зараховано: Взято, Дозвон ({DIRECTIONS[direction_key]}, {category_label}, {region_group}).")
            continue

        if cat_now == CAT_RINGS_TO_OTHER and not born_in_rings:
            skipped["CATEGORY 65: не було переходу в цю воронку у цей день"] += 1
            note(deal_id, "Угода зараз у воронці «Каблучки ЦА Ближчим часом», але перейшла туди не в цей день.")
            continue

        if not has_real_stage_change_on_day(history, target_day):
            ignored_no_real_stage_change += 1
            note(deal_id, "У цей день не було реальної зміни стадії (лише повтор тієї самої стадії).")
            continue

        insta_term = instagram_term_segment(term_text) if bucket == "Інстаграм" else ""
        category_label = f"Інстаграм {insta_term}" if insta_term else bucket

        # ---------- DAY ----------
        day_levels, day_reason, _, _ = levels_gained_on_day(direction_key, history, target_day, born_in_rings)
        # Онлайн-продаж: угода перейшла в "Продаж в переписці" (57) — окремо від Запису.
        # Рахуємо навіть якщо рівень не виріс (угода вже була "Зацікавлені").
        online_sale_today = (
            moved_to_category_on_day(history, target_day, CAT_CHAT_SALES)
            and not was_in_category_before_day(history, target_day, CAT_CHAT_SALES)
        )

        if not day_levels and not online_sale_today:
            skipped[day_reason] += 1
            note(deal_id, "Угода ваша, але в цей день вона не піднялася на новий рівень "
                 "(Взято → Дозвон → ЦА → Зацікавлені → Запис): цей рівень уже був зарахований раніше. "
                 f"Технічна причина: {day_reason}")
            continue

        cell = table[region_group][category_label][source_name]
        add_levels(total, day_levels)
        add_levels(cell, day_levels)
        if 5 in day_levels:
            add_booking(total, booking_method)
            add_booking(cell, booking_method)
        if online_sale_today:
            total["Онлайн-продаж"] += 1
            cell["Онлайн-продаж"] += 1

        result_parts = [LEVEL_NAMES[l] for l in sorted(day_levels)]
        if online_sale_today:
            result_parts.append("Онлайн-продаж")

        if source_id and not is_known_source(source_id):
            info = new_sources.setdefault(source_id, {
                "name": source_name, "direction": DIRECTIONS[direction_key], "category": bucket, "deals": 0,
            })
            info["deals"] += 1

        add_row(**common, category=bucket, insta_term=insta_term, region_group=region_group,
                result="ДЕНЬ: " + ", ".join(result_parts))
        note(deal_id, "Зараховано: " + ", ".join(result_parts)
             + f" ({DIRECTIONS[direction_key]}, {category_label}, {region_group}).")

    meta = {
        "deals_modified": len(deals_day),
        "ignored_no_real_stage_change": ignored_no_real_stage_change,
        "skipped_total": int(sum(skipped.values())),
        "skipped_reasons": dict(skipped),
        "planner_status": planner_status,
        "planner_labels": sorted(planner_enum.get(oid, oid) for oid in planner_options),
        "base35_stages": base35_stages,
    }

    return {
        "totals": totals,
        "tables": tables,
        "rows": rows,
        "no_region_deals": no_region_deals,
        "new_sources": new_sources,
        "meta": meta,
    }

# ======================================================
# AUTH
# ======================================================
def auth_block():
    st.sidebar.header("🔐 Вхід")
    login = st.sidebar.text_input("Логін")
    password = st.sidebar.text_input("Пароль", type="password")

    if st.sidebar.button("Увійти"):
        user = USERS.get(login)
        if not user:
            st.sidebar.error("Невірний логін або пароль")
            return None
        if not hmac.compare_digest(password.encode(), str(user.get("password", "")).encode()):
            st.sidebar.error("Невірний логін або пароль")
            return None

        st.session_state["user"] = {"login": login, **dict(user)}
        st.sidebar.success(f"Вітаю, {user['name']}!")
        return st.session_state["user"]

    return st.session_state.get("user")

# ======================================================
# UI HELPERS
# ======================================================
TABLE_METRICS = ["Взято", "Дозвон", "ЦА", "Зацікавлені", "Запис", "Онлайн-продаж", "В дзвінку", "В повідомленнях"]
SUMMARY_METRICS = TABLE_METRICS + ["База"]
CELL = "border:1px solid #ddd; padding:8px;"

def grouped_region_table(region_data: dict):
    out = []
    for category_label in sorted(region_data.keys(), key=lambda x: str(x)):
        sources = region_data.get(category_label, {})
        category_totals = empty_counts()
        first = True
        for source_name in sorted(sources.keys(), key=lambda x: str(x)):
            counts = sources[source_name]
            for key in category_totals:
                category_totals[key] += counts.get(key, 0)
            out.append({
                "Категорія": category_label if first else "",
                "Джерело": source_name,
                **{key: counts.get(key, 0) for key in TABLE_METRICS},
            })
            first = False

        if sources:
            out.append({
                "Категорія": "",
                "Джерело": "Разом по категорії",
                **{key: category_totals.get(key, 0) for key in TABLE_METRICS},
            })
    return out

def render_html_table(headers: list[str], rows: list[list], bold_rows: set[int] = frozenset()):
    html = ["<table style='width:100%; border-collapse:collapse;'>", "<thead><tr>"]
    for h in headers:
        html.append(f"<th style='{CELL} text-align:left;'>{html_lib.escape(str(h))}</th>")
    html.append("</tr></thead><tbody>")
    for index, row in enumerate(rows):
        weight = " font-weight:600;" if index in bold_rows else ""
        html.append("<tr>")
        for value in row:
            html.append(f"<td style='{CELL}{weight}'>{html_lib.escape(str(value))}</td>")
        html.append("</tr>")
    html.append("</tbody></table>")
    st.markdown("".join(html), unsafe_allow_html=True)

def render_grouped_region_table(region_data: dict):
    rows = grouped_region_table(region_data)
    if not rows:
        st.info("Немає даних за обраний день.")
        return

    headers = ["Категорія", "Джерело"] + TABLE_METRICS
    html = ["<table style='width:100%; border-collapse:collapse;'>", "<thead><tr>"]
    for h in headers:
        html.append(f"<th style='{CELL} text-align:left;'>{h}</th>")
    html.append("</tr></thead><tbody>")

    for r in rows:
        html.append("<tr>")
        if r.get("Джерело") == "Разом по категорії":
            html.append(f"<td colspan='2' style='{CELL} font-weight:600;'>Разом по категорії</td>")
        else:
            html.append(f"<td style='{CELL}'>{html_lib.escape(str(r.get('Категорія', '')))}</td>")
            html.append(f"<td style='{CELL}'>{html_lib.escape(str(r.get('Джерело', '')))}</td>")
        for key in TABLE_METRICS:
            html.append(f"<td style='{CELL}'>{html_lib.escape(str(r.get(key, 0)))}</td>")
        html.append("</tr>")

    html.append("</tbody></table>")
    st.markdown("".join(html), unsafe_allow_html=True)

def render_summary_table(totals: dict):
    grand = empty_counts()
    rows = []
    for key, label in DIRECTIONS.items():
        counts = totals.get(key, empty_counts())
        for metric in grand:
            grand[metric] += counts.get(metric, 0)
        rows.append([label] + [counts.get(m, 0) for m in SUMMARY_METRICS])
    rows.append(["Разом"] + [grand.get(m, 0) for m in SUMMARY_METRICS])
    render_html_table(["Напрямок"] + SUMMARY_METRICS, rows, bold_rows={len(rows) - 1})

# ======================================================
# UI
# ======================================================
st.title("📊 Звіт менеджера")

user = auth_block()
if not user:
    st.info("Увійдіть зліва (логін + пароль), щоб отримати звіт.")
    st.stop()

manager_id = int(user["manager_id"])
manager_name = user.get("name", "Менеджер")

cols = st.columns([2, 2, 6])
with cols[0]:
    st.metric("Менеджер", manager_name)
with cols[1]:
    target_day = st.date_input("Дата звіту", value=date.today())
with cols[2]:
    st.caption("Звіт рахує лише реальні зміни статусів. Інстаграм, Сайт і Чат-бот — на одній сторінці.")

report_key = f"v2:{manager_id}:{target_day.isoformat()}"

if st.button("🔎 Сформувати звіт", type="primary"):
    t0 = time.time()
    with st.spinner("Формую звіт..."):
        try:
            report = build_report(manager_id, target_day, user)
        except BitrixError as exc:
            st.error(f"Не вдалося сформувати звіт. {exc}")
            st.stop()
    elapsed = time.time() - t0
    st.session_state["report"] = report
    st.session_state["report_key"] = report_key
    st.session_state["report_elapsed"] = elapsed

with st.expander("🔍 Чому угоди немає у звіті?"):
    st.caption("Введіть номер угоди, посилання на картку або телефон клієнта. "
               "Перевірка — за обраною вище датою і для вас як менеджера.")
    q_col, b_col = st.columns([3, 1])
    with q_col:
        deal_query = st.text_input("Угода або телефон", key="deal_query", label_visibility="collapsed",
                                   placeholder="87345, посилання або 380 66 559 9830")
    with b_col:
        check_clicked = st.button("Перевірити", use_container_width=True)
    if check_clicked and deal_query.strip():
        with st.spinner("Перевіряю угоду..."):
            try:
                found_ids, how = parse_deal_query(deal_query)
                checks = diagnose_deals(found_ids, manager_id, target_day, user) if found_ids else []
            except BitrixError as exc:
                st.error(f"Не вдалося перевірити. {exc}")
                checks, how = None, ""
        if checks is not None:
            if not checks:
                st.warning("Угод за цим запитом не знайдено.")
            for item in checks:
                text = item["text"]
                box = st.success if text.startswith("Зараховано") else st.warning
                box(f"**[Угода №{item['deal_id']}]({deal_url(item['deal_id'])})** — {text}")

if st.session_state.get("report_key") != report_key or "report" not in st.session_state:
    st.info("Натисніть «Сформувати звіт», щоб завантажити дані.")
    st.stop()

report = st.session_state["report"]
totals = report["totals"]
tables = report["tables"]
rows = report["rows"]
meta = report["meta"]

elapsed = st.session_state.get("report_elapsed")
if elapsed is not None:
    st.success(f"✅ Звіт сформовано за {elapsed:.1f} сек")

planner_status = meta.get("planner_status")
if planner_status in ("not_found", "ambiguous"):
    reason = (
        "не знайдено варіант з вашим ім'ям" if planner_status == "not_found"
        else "вашому імені відповідає кілька варіантів"
    )
    st.warning(
        f"У полі «Менеджер, який запланував консультацію» {reason}. Записи, де відповідальним уже "
        "став консультант, можуть не потрапити у звіт. Попросіть адміністратора вказати ID вашого "
        "варіанта в secrets: USERS.<логін>.planner_option_id."
    )

# --------------------------------------------------
# ПОПЕРЕДЖЕННЯ: КРАЇНА НЕ ЗАПОВНЕНА
# --------------------------------------------------
no_region = report["no_region_deals"]
if no_region:
    st.warning(
        f"⚠️ У {len(no_region)} угод не вказана країна номера (або «Немає номеру») — вони в групі «Інше». "
        "Виправте поле «Номер країни» в картці та сформуйте звіт ще раз."
    )
    for r in no_region:
        st.markdown(
            f"- [Угода №{r['Угода №']}]({r['Посилання']}) — {html_lib.escape(str(r['Назва картки']))} "
            f"({r['Напрямок']}, {r['Категорія']})"
        )

# --------------------------------------------------
# ПОПЕРЕДЖЕННЯ: НОВІ ДЖЕРЕЛА
# --------------------------------------------------
new_sources = report["new_sources"]
if new_sources:
    lines = [
        f"- **{info['name']}** (ID `{sid}`): зараховано як {info['direction']} → {info['category']}, угод: {info['deals']}"
        for sid, info in sorted(new_sources.items())
    ]
    st.warning(
        "❗ Виявлено нові джерела, яких ще немає в довіднику звіту. "
        "Перевірте, чи правильно їх зараховано, і передайте, щоб додати їх у довідник:\n\n" + "\n".join(lines)
    )

# --------------------------------------------------
# ПІДСУМОК ЗА ДЕНЬ (ВСІ НАПРЯМКИ)
# --------------------------------------------------
st.subheader("✅ Підсумок за день")
render_summary_table(totals)

st.divider()

# --------------------------------------------------
# НАПРЯМКИ: УКРАЇНА / ЗАКОРДОН / ІНШЕ
# --------------------------------------------------
REGION_TITLES = {"Україна": "🇺🇦 Україна", "Закордон": "🌍 Закордон", "Інше": "❔ Інше (країна не вказана)"}
for direction_key, direction_label in DIRECTIONS.items():
    st.header(direction_label)
    direction_tables = tables.get(direction_key, {})
    if not any(direction_tables.get(region) for region in REGIONS):
        st.info("Немає даних за обраний день.")
        continue
    for region in REGIONS:
        region_data = direction_tables.get(region, {})
        if region == "Інше" and not region_data:
            continue
        st.subheader(REGION_TITLES[region])
        render_grouped_region_table(region_data)
    st.divider()

# --------------------------------------------------
# DEAL LIST
# --------------------------------------------------
st.subheader("🧾 Деталізація по угодам")
st.dataframe(
    rows,
    use_container_width=True,
    column_config={"Посилання": st.column_config.LinkColumn("Посилання", display_text="Відкрити")},
)

# CSV export
import csv, io
buf = io.StringIO()
fieldnames = [
    "Угода №", "Посилання", "Напрямок", "Номер телефона", "Назва картки", "Поточний статус",
    "Джерело (ID)", "Джерело", "Термін", "Країна номера", "Категорія",
    "Інстаграм сегмент", "Спосіб запису",
    "Результат", "Причина / коментар"
]
w = csv.DictWriter(buf, fieldnames=fieldnames)
w.writeheader()
for r in rows:
    w.writerow({k: r.get(k, "") for k in fieldnames})

st.download_button(
    "⬇️ Завантажити CSV",
    data=buf.getvalue().encode("utf-8"),
    file_name=f"report_{manager_name}_{target_day.isoformat()}.csv",
    mime="text/csv",
)

base35_stages = meta.get("base35_stages") or {}
if base35_stages:
    with st.expander("ℹ️ Воронка «База»: як стадії переводяться в рівні"):
        st.caption("Рівень стадії включає всі рівні лівіше. Якщо стадію перейменують або додадуть нову — "
                   "повідомте адміністратору звіту.")
        def level_text(level):
            if level is None:
                return "❓ не визначено — не рахується"
            if level == 0:
                return "— (лежить, ще не взята в роботу)"
            return ", ".join(LEVEL_NAMES[l] for l in range(1, level + 1))
        unknown = [info["name"] for info in base35_stages.values() if info["level"] is None]
        if unknown:
            st.warning("Стадії воронки «База» без відповідності: " + ", ".join(unknown)
                       + ". Рух у ці стадії не дає рівня — повідомте адміністратору звіту.")
        render_html_table(["Стадія", "Рівні у звіті"],
                          [[info["name"], level_text(info["level"])] for info in base35_stages.values()])
