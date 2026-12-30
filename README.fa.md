# signal-collector

[English](README.md) | **فارسی**

ابزار خط فرمان برای جمع‌آوری کانال‌های معاملاتی تلگرام و استخراج سیگنال با
پارسر قطعی قانون‌محور در PostgreSQL محلی. فعلاً پنل وب، API عمومی یا اتصال به
معامله ندارد.

## روش کار

```mermaid
flowchart LR
    TG[تلگرام] --> RAW[پیام خام + رویدادها]
    RAW --> P[پارسر قانون‌محور]
    P --> SIG[جدول‌های سیگنال]
    SIG --> VIEW[unique views]
```

- `channels.md` تنها فهرست منابع فعال است. اتصال با Telethon از طریق پروکسی
  SOCKS5 محلی انجام می‌شود و فقط یک پروسه می‌تواند سشن را باز کند.
- **تاریخچه:** پیام‌های منتشرشده قبل از `live_started_at` ثابت هر کانال.
- **زنده:** پیام‌های از مرز پایش به بعد، به‌همراه ویرایش‌ها و حذف‌های
  مشاهده‌شده در `live_events`. ردیف‌های بازیابی‌شده از آرشیو با
  `archive_recovered` مشخص می‌شوند.

جمع‌آوری تاریخچه قابل‌ادامه است (`collect-history --full`). `listen` پیام‌های
جدید، ویرایش، حذف، catch-up و reconciliation را مدیریت می‌کند. `extract-signals`
پارسر را از دادهٔ خام ذخیره‌شده دوباره اجرا می‌کند؛ ردیف‌های مشاهدهٔ زنده هرگز
بازنویسی نمی‌شوند و تفسیر اصلاح‌شده در ستون‌های `reparsed_*` می‌ماند. حذف تکراری
دقیق و شباهت نزدیک دلیل جدا دارند و ردیف‌های نزدیک در ویوهای یکتا می‌مانند.

## لایه‌های داده

| لایه | اشیا | کاربرد |
|---|---|---|
| خام | `history_messages`، `live_messages`، `live_events` | پیام‌های اصلی و رویدادهای ویرایش/حذف |
| مشاهدهٔ سیگنال | `history_signals`، `live_signals` | خروجی پارسر، شامل شواهد ردشده/حذف‌شده/متعارض |
| ویوهای مصرف | `unique_history_signals`، `unique_live_signals` | سیگنال‌های واجد شرایط و یکتاشده برای تحلیل و بک‌تست |

جدول‌های وضعیت و ممیزی: `history_sync_state`، `recovery_state`،
`history_differences` و جدول‌های ممیزی مهاجرت. اسکیمای قدیمی `history_archive`
و جدول‌های قدیمی فقط برای بازگردانی نگه داشته شده‌اند و در مسیر عملیاتی
استفاده نمی‌شوند.

## راه‌اندازی سریع

Python 3.12 یا بالاتر، `uv` و PostgreSQL نیاز است. `.env.example` را به `.env`
کپی کنید و اطلاعات تلگرام، شماره، پروکسی و `DATABASE_URL` را پر کنید. `.env`،
`sessions/` و لاگ‌ها در گیت نیستند.

```powershell
uv sync
.venv\Scripts\python.exe -m src.cli login
.venv\Scripts\python.exe -m src.cli db-init
.venv\Scripts\python.exe -m src.cli check
.venv\Scripts\python.exe -m src.cli db-stats
```

دستورهای پرکاربرد:

```powershell
.venv\Scripts\python.exe -m src.cli collect-history --full
.venv\Scripts\python.exe -m src.cli listen --duration 7200
.venv\Scripts\python.exe -m src.cli extract-signals --kind all --dry-run
.venv\Scripts\python.exe -m src.cli extract-signals --kind all
.venv\Scripts\python.exe -m src.cli dedupe-signals --kind all --dry-run
.venv\Scripts\python.exe -m pytest -q
```

نمونهٔ خروجی `db-stats`:

```text
Separated data: live=1539 | history=996741 | live events=195 | differences=4
History signals: accepted=438008 | canonical_only=327106 | exact_dedup=351571 | exact_duplicates=86437 | near_similarity_kept=24465
Live signals: original_rows=454 | current_accepted=444 | excluded_unresolved_symbol_conflict=1 | rejected=4 | deleted=5 | canonical_only=397 | exact_dedup=398 | exact_duplicates=46 | near_similarity_kept=1
Database: 38 sources | total size: 3.0 GB
```

`migrate-archive --apply` روی دیتابیس واقعی می‌نویسد و بکاپ و تأیید مالک لازم
دارد؛ `--dry-run` فقط‌خواندنی است. آرشیو قدیمی خودکار حذف نمی‌شود.

## پارسر به‌طور خلاصه

- قطعی و قانون‌محور است؛ سیگنال کامل به ابزار، جهت، ورود، حد ضرر عددی و حداقل
  یک هدف نیاز دارد.
- سخت‌گیر است: نبود ورود، سطوح شرطی یا متناقض، ترکیب هدف قیمتی/درصدی و اعشار
  مبهم با دلیل رد می‌شوند.
- هویت ابزار (`base_asset`، `quote_asset`، `market_type`، `asset_class` و
  `exchange` صریح) از نماد نمایشی جدا می‌ماند؛ متادیتای ناموجود NULL به‌همراه
  هشدار است.
- مرجع کامل قالب‌ها و هشدارها: [docs/PARSER.md](docs/PARSER.md).

## مستندات

- [docs/STATUS.md](docs/STATUS.md) — آمار فعلی، نتیجهٔ اعتبارسنجی، وضعیت بکاپ و محدودیت‌ها
- [docs/PARSER.md](docs/PARSER.md) — قوانین پارسر و قالب‌های پشتیبانی‌شده
- [docs/binance-benchmark-policy.md](docs/binance-benchmark-policy.md) — سیاست مبنای قیمت برای دادهٔ بازار آینده

## ساختار پروژه

- `src/cli.py`، `src/config.py`، `src/sources.py`: دستورها، تنظیمات، منابع فعال
- `src/collectors/`: کلاینت تلگرام، جمع‌آورندهٔ تاریخچه و زنده
- `src/database/`: اسکیما و کوئری‌ها، راه‌اندازی، مهاجرت آرشیو قدیمی
- `src/extraction/`: پارسر، نرمال‌سازی، پایپ‌لاین نسخه‌دار، حذف تکراری
- `tests/`: تست‌های آفلاین و PostgreSQL در اسکیمای موقت
