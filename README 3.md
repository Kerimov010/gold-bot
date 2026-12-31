# XAUUSD Telegram siqnal sistemi (DEMO)

**Vəziyyət: strategiya real məlumatda hələ sınaqdan keçməyib. Statistik üstünlük sübut olunmayıb.**
Bot `approved.json` faylında APPROVED olmayınca heç bir siqnal göndərmir. MT5-də order açmır.

## Telefondan quraşdırma (GitHub-ı brauzerdə açın)
1. Yeni repository yaradın (**Public**, aşağıda səbəbi var).
2. Add file → Upload files: `bot.py, strategy.py, backtest.py, test_bot.py, requirements.txt, README.md, STRATEGY.md, BACKTEST_REPORT.md`.
3. Add file → Create new file. Ad yerinə `.github/workflows/bot.yml` yazın, `bot.yml` məzmununu yapışdırın.
4. Settings → Secrets and variables → Actions → New repository secret: `TG_TOKEN`, `TG_CHAT_ID`, `TD_API_KEY`.
5. Settings → Actions → General → Workflow permissions → **Read and write**.
6. Actions → xauusd-bot → Run workflow → `test`. Telegram-a test mesajı gəlməlidir.
7. Run workflow → `backtest` (uzun çəkə bilər). Nəticə `BACKTEST_REPORT.md`-dədir.
8. APPROVED olarsa, cədvəl üzrə `loop` özü işə düşür. REJECTED olarsa, bot susur. Bu, düzgün davranışdır.

## Rejimlər
- `test`: yalnız Telegram bağlantısı.
- `backtest`: tarixi yükləyir, sınayır, hökm yazır.
- `check`: bir dəfə yoxlayır (yalnız son 4 dəqiqədə bağlanmış şam üçün siqnal verir).
- `loop`: hər M5 bağlanışında yoxlayır, iş günləri 07-21 UTC.

## Nəyi bilməlisiniz
- **Public repo:** standart Actions dəqiqələri pulsuzdur. Loop private repo-nun pulsuz limitinə sığmır.
  Public olduqda kod və siqnal jurnalı hamıya görünür; secrets görünmür.
- **GitHub cron** gecikə və ya buraxıla bilər. Bot köhnə şama siqnal vermir. Daimi iş üçün VPS daha etibarlıdır.
  60 gün fəaliyyətsiz public repo-da cədvəl söndürülür.
- **Backtest məlumatı:** GitHub Dukascopy-dən real bid/ask M5 yükləyir (açar lazım deyil) və `xauusd-data` adlı artifact kimi saxlayır.
- **Broker tarixçəsi (daha yaxşı):** kompüterdə MT5 → Ctrl+U → Symbols → XAUUSD → Bars, M5, 2022.12-dən → Export.
  Faylı `data/broker_m5.csv` adı ilə yükləyin; Variables: `BROKER_TZ` (server vaxt zonası), lazım olsa `MT5_POINT` (default 0.01).
  Telefondan yükləmə limiti 25 MB-dır. MT5 telefon tətbiqindən bu ixrac mümkün olmaya bilər.
- **Twelve Data** yalnız canlı siqnal üçündür. Pulsuz planın XAU/USD icazəsini `check` göstərəcək; kommersiya istifadəsinə lisenziya lazımdır.
- `SPREAD` (minimum), `SLIPPAGE`, `COMMISSION` dəyişənlərini backtestdən ƏVVƏL öz brokerinizə uyğun yazın.

## Canlı və backtest müqayisəsi
`state/signals.csv`: planlaşdırılan giriş, göndərmə anındakı qiymət, gecikmə, fill, çıxış, R, xərclər.
`fill/exit` real brokerdən deyil, eyni icra modelindən hesablanır. Real slippage-i ölçmək üçün
`price_at_send`-i brokerinizin qiyməti ilə tutuşdurun. 100+ əməliyyatdan sonra orta R-i hesabatdakı OOS ilə müqayisə edin.

## Testlər
`python -m unittest -v test_bot`
