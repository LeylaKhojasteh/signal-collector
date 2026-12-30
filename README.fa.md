<div align="center">

# Signal Collector

**زیرساخت جمع‌آوری، استخراج و پایش سیگنال‌های معاملاتی**

[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-Database-4169E1?logo=postgresql&logoColor=white)](https://www.postgresql.org/)
[![Telethon](https://img.shields.io/badge/Telethon-MTProto-26A5E4?logo=telegram&logoColor=white)](https://github.com/LonamiWebs/Telethon)
[![License](https://img.shields.io/badge/License-MIT-64748B)](LICENSE)

[English](README.md) · **فارسی** · [وضعیت پروژه](docs/STATUS.md) · [مستندات پارسر](docs/PARSER.md)

</div>

<div dir="rtl">

## معرفی

**Signal Collector** هستهٔ داده‌ای یک پلتفرم مستقل برای ارزیابی منابع سیگنال معاملاتی است. این پروژه پیام‌های کانال‌های تلگرام را جمع‌آوری می‌کند، سیگنال‌های قابل استخراج را به دادهٔ ساختاریافته تبدیل می‌کند و شواهد لازم برای تحلیل آن‌ها را در PostgreSQL نگه می‌دارد.

هدف نهایی، فراتر از تجمیع سیگنال‌هاست: ایجاد زیرساختی که بتوان بر اساس دادهٔ واقعی بازار، عملکرد منابع سیگنال را به‌شکلی شفاف و قابل بررسی ارزیابی کرد.

در نسخهٔ فعلی، جمع‌آوری تاریخچه، دریافت زندهٔ پیام‌های تلگرام و استخراج سیگنال پیاده‌سازی شده‌اند. اتصال به قیمت زندهٔ بازار و ارزیابی نتیجهٔ سیگنال‌ها مراحل بعدی توسعه هستند.

## قابلیت‌های فعلی

| قابلیت | توضیح |
| :--- | :--- |
| جمع‌آوری تاریخچه | دریافت پیام‌های در دسترس هر کانال، با امکان ادامه از آخرین نقطهٔ ثبت‌شده |
| دریافت زنده | دریافت پیام جدید و مشاهدهٔ رویدادهای ویرایش و حذف |
| بازیابی پس از قطعی | استفاده از قابلیت‌های Telethon در کنار تطبیق تاریخچه و بازیابی پیام‌های قابل دسترس |
| استخراج سیگنال | تبدیل متن چندزبانه به نماد، جهت معامله، ورود، اهداف و حد ضرر با پارسر قانون‌محور |
| مدیریت کیفیت داده | شناسایی پیام‌های ناقص، مبهم و غیرسیگنال و ثبت دلیل عدم پذیرش |
| شناسایی تکرار | تفکیک تکرار دقیق از شباهت نزدیک، بدون یکی فرض کردن دو فرصت معاملاتی مستقل |
| استخراج نسخه‌دار | امکان اجرای مجدد پارسر روی دادهٔ خام با حفظ مشاهدات اولیهٔ زنده |
| ذخیره‌سازی قابل بررسی | تفکیک تاریخچه، دادهٔ زنده، رویدادها و سوابق ممیزی در PostgreSQL |

## معماری

</div>

```mermaid
flowchart TD
    TG["Telegram / MTProto"] --> H["History Collector"]
    TG --> L["Live Collector"]

    H --> RAW["Raw Messages & Events"]
    L --> RAW
    RAW --> P["Rule-based Signal Parser"]
    P --> D["Validation & Deduplication"]
    D --> PG[("PostgreSQL")]

    M["Market Data Feed"] -.-> T["Live Signal Tracker"]
    PG -.-> T
    T -.-> A["Performance Analytics"]

    classDef implemented fill:#173b38,stroke:#39b6a4,color:#ffffff
    classDef planned fill:#272d3b,stroke:#8993a5,color:#ffffff,stroke-dasharray:5 4

    class TG,H,L,RAW,P,D,PG implemented
    class M,T,A planned
```

<div dir="rtl">

خطوط پیوسته بخش‌های پیاده‌سازی‌شده و خطوط نقطه‌چین مسیر توسعهٔ آینده را نشان می‌دهند.

معماری فعلی از یک برنامهٔ پایتون، رابط خط فرمان و PostgreSQL استفاده می‌کند و به زیرساخت جداگانهٔ پردازش پیام یا Docker وابسته نیست.

## وضعیت داده‌ها

نمونه‌ای از آمار ثبت‌شده در مستندات فعلی پروژه:

| شاخص | تعداد |
| :--- | ---: |
| پیام‌های تاریخی ذخیره‌شده | 996,741 |
| سیگنال‌های تاریخی پذیرفته‌شده | 438,008 |
| سیگنال‌های تاریخی پس از حذف تکرارهای دقیق | 351,571 |
| پیام‌های زندهٔ ذخیره‌شده | 1,539 |
| رویدادهای زندهٔ ثبت‌شده | 195 |
| منابع ثبت‌شده در دیتابیس | 38 |

این اعداد مربوط به یک snapshot از دیتابیس توسعه‌اند، نه آمار لحظه‌ای یا ادعای عملکرد معاملاتی. آمار دقیق‌تر و محدودیت‌های اعتبارسنجی در [مستند وضعیت پروژه](docs/STATUS.md) آمده‌اند.

## استخراج سیگنال

پارسر پروژه **قطعی و مبتنی بر قواعد** است و برای استخراج سیگنال‌ها به سرویس مدل زبانی وابسته نیست. ورودی‌های نامعتبر یا مبهم به‌صورت خودکار به سیگنال معاملاتی تبدیل نمی‌شوند.

نمونهٔ فرضی یک پیام و دادهٔ استخراج‌شده از آن:

</div>

| Original message | Structured output |
| :--- | :--- |
| `BTC/USDT — LONG` | `symbol: BTC/USDT` |
| `Entry: 95000 - 95200` | `entry: 95000–95200 (ZONE)` |
| `TP1: 96000` | `targets: [96000, 97000]` |
| `TP2: 97000` | `side: LONG` |
| `SL: 94500` | `stop_loss: 94500` |

<div dir="rtl">

هویت ابزار، نوع بازار و صرافی در صورت وجود شواهد صریح استخراج می‌شوند. اطلاعات نامشخص با متادیتا و هشدار مناسب مشخص می‌شوند، نه اینکه به‌عنوان اطلاعات قطعی ثبت شوند.

این نمونه صرفاً برای نمایش ساختار استخراج است؛ سیگنال واقعی یا پیشنهاد معامله نیست. جزئیات قالب‌ها، شروط پذیرش و هشدارها: [Parser Documentation](docs/PARSER.md).

## مدل داده

| لایه | جدول یا ویو | کاربرد |
| :--- | :--- | :--- |
| پیام خام | `history_messages` / `live_messages` | نگهداری متن اصلی پیام‌ها |
| رویدادها | `live_events` | ثبت ویرایش‌ها و حذف‌های مشاهده‌شده |
| سیگنال | `history_signals` / `live_signals` | نگهداری داده‌های استخراج‌شده و تفسیرهای نسخه‌دار |
| دادهٔ تحلیلی | `unique_history_signals` / `unique_live_signals` | مصرف سیگنال‌های واجد شرایط با حذف تکرار دقیق |
| وضعیت و ممیزی | `history_sync_state` / `recovery_state` / `history_differences` | ادامهٔ جمع‌آوری، بازیابی و بررسی اختلاف‌ها |

مرز ثابت `live_started_at` برای هر منبع، تاریخچه را از مشاهدات زنده جدا می‌کند. پیام تاریخی نباید به‌عنوان یک سیگنال زندهٔ تازه وارد جریان شود. بازاستخراج نیز نباید شواهد اولیهٔ مشاهدهٔ زنده را بازنویسی کند.

## راه‌اندازی

### پیش‌نیازها

- Python 3.12 یا بالاتر
- [uv](https://docs.astral.sh/uv/)
- PostgreSQL
- اعتبارنامهٔ Telegram API از [my.telegram.org](https://my.telegram.org)

### نصب

</div>

```bash
git clone https://github.com/LeylaKhojasteh/signal-collector.git
cd signal-collector
uv sync
```

<div dir="rtl">

فایل `.env.example` را به `.env` کپی کنید و تنظیمات تلگرام، اتصال شبکه و دیتابیس را مطابق محیط خود تکمیل کنید. فهرست منابع فعال در [channels.md](channels.md) مدیریت می‌شود.

برای اولین راه‌اندازی، احراز هویت تلگرام را به‌صورت محلی انجام دهید. دستور ساخت دیتابیس فقط در صورت نیاز به راه‌اندازی اولیه اجرا شود.

</div>

```bash
uv run python -m src.cli login
uv run python -m src.cli db-init
uv run python -m src.cli check
```

<div dir="rtl">

### دستورات اصلی

</div>

| Command | کاربرد |
| :--- | :--- |
| `uv run python -m src.cli collect-history --full` | دریافت تاریخچهٔ در دسترس منابع |
| `uv run python -m src.cli listen --duration 7200` | دریافت زنده به مدت دو ساعت |
| `uv run python -m src.cli extract-signals --kind all --dry-run` | پیش‌نمایش نتیجهٔ استخراج |
| `uv run python -m src.cli extract-signals --kind all` | اجرای استخراج سیگنال |
| `uv run python -m src.cli dedupe-signals --kind all --dry-run` | پیش‌نمایش شناسایی تکرار |
| `uv run python -m src.cli db-stats` | مشاهدهٔ آمار دیتابیس |
| `uv run python -m pytest -q` | اجرای مجموعهٔ تست‌ها |

<div dir="rtl">

## ساختار پروژه

</div>

```text
signal-collector/
├── src/
│   ├── collectors/       # Telegram history & live collection
│   ├── database/         # Persistence, schema & migrations
│   ├── extraction/       # Parser, normalization & deduplication
│   ├── cli.py            # Command-line interface
│   ├── config.py         # Application settings
│   └── sources.py        # Source management
├── tests/                # Unit & integration tests
├── docs/                 # Technical documentation
├── channels.md           # Active source registry
├── .env.example          # Environment template
├── pyproject.toml
└── uv.lock
```

<div dir="rtl">

## نقشهٔ راه

- [x] جمع‌آوری تاریخچهٔ کانال‌های تلگرام
- [x] دریافت زنده و ثبت رویدادهای تغییر پیام
- [x] استخراج، اعتبارسنجی و حذف تکرار سیگنال‌ها
- [ ] اتصال به جریان قیمت معاملات و کندل‌های زندهٔ بازار
- [ ] پایش لحظه‌ای ورود، اهداف و حد ضرر سیگنال‌ها
- [ ] محاسبه و مقایسهٔ عملکرد منابع سیگنال
- [ ] داشبورد و API پلتفرم
- [ ] پشتیبانی از منابع سیگنال غیرتلگرامی، پس از ارزیابی دسترسی و کیفیت
- [ ] تحلیل پیشرفته با اندیکاتورها و بک‌تست تاریخی

اولویت فعلی پایش زنده است؛ بک‌تست تاریخی قابلیت تکمیلی پلتفرم خواهد بود.

## امنیت و محدودیت‌ها

- اطلاعات محرمانهٔ اتصال، فایل‌های نشست تلگرام و گزارش‌های محلی نباید وارد Git شوند.
- محدودیت‌های API و FloodWait رعایت شوند؛ یک فایل نشست نباید هم‌زمان در چند پردازش استفاده شود.
- پیام‌های حذف‌شده پیش از شروع مشاهده یا تغییرات تاریخی ثبت‌نشده الزاماً قابل بازیابی نیستند.
- پارسر قانون‌محور ممکن است برخی قالب‌های ناشناخته را رد کند. پذیرش یک سیگنال به معنی صحت ادعای معاملاتی یا سوددهی آن نیست.
- دستورات مهاجرت دیتابیس، مانند `migrate-archive --apply`، باید پس از تهیهٔ بکاپ و بررسی خروجی dry-run اجرا شوند.
- دریافت و بازنشر داده باید با شرایط استفادهٔ منابع و مجوزهای مربوط سازگار باشد.

این پروژه ابزار جمع‌آوری و تحلیل داده است و در نسخهٔ فعلی معامله‌ای اجرا نمی‌کند، به حساب معاملاتی مشتری متصل نمی‌شود و توصیهٔ مالی ارائه نمی‌دهد.

## مستندات تکمیلی

- [Project Status](docs/STATUS.md) — وضعیت پیاده‌سازی، آمار و نتایج اعتبارسنجی
- [Signal Parser](docs/PARSER.md) — قواعد استخراج و قالب‌های پشتیبانی‌شده
- [Market Benchmark Policy](docs/binance-benchmark-policy.md) — سیاست مبنای قیمت بازار
- [English README](README.md) — مستندات انگلیسی پروژه

## مجوز

کد پروژه تحت مجوز [MIT](LICENSE) منتشر شده است. این مجوز به‌خودی‌خود مجوز استفاده یا بازنشر داده‌های منابع ثالث را اعطا نمی‌کند.

</div>
