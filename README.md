# GOLD (XAUUSD) Telegram siqnal botu — v3.3

Bot yalnız siqnal göndərir. Əməliyyat açmır, MT5 istifadə etmir.

## Telefonla quraşdırma
1. ZIP-i telefonda açın.
2. GitHub-da repozitoriyanı brauzerdə açın.
3. **Add file → Upload files**: `bot.py`, `test_bot.py`, `requirements.txt`, `README.md` seçin, **Commit changes** basın.
4. Workflow üçün: `.github/workflows/bot.yml` faylını açın (yoxdursa **Add file → Create new file**, adına məhz bunu yazın). İçini yeni `bot.yml` mətni ilə tam əvəz edin və saxlayın.
5. Köhnə başqa workflow faylları varsa, silin (yoxsa iki bot işləyər).
6. **Settings → Secrets and variables → Actions → Secrets**: `TG_TOKEN`, `TG_CHAT_ID`, `TD_API_KEY`. Açarları heç kimə və koda yazmayın.

## Yoxlama
1. **Actions → gold-bot → Run workflow**, `check` işarəsini qoyun. Telegram-a mesaj getmir.
2. Log-da `Kritik: yoxdur` və qiyməti görün, qiyməti qrafiklə müqayisə edin.
3. İşarəsiz bir dəfə də işə salın: Telegram-a `TEST — BOT İŞLƏYİR` gəlməlidir.

## Ayarlar (Variables bölməsi, hamısı könüllü)
| Ad | Standart | Mənası |
|---|---|---|
| ZONE_MIN_STRENGTH | 3 | Səviyyənin minimum gücü |
| ZONE_MAX_PER_SIDE | 1 | Hər tərəfdə plan sayı |
| ZONE_NEAR | 12 | Səviyyə qiymətdən ən çox neçə $ uzaq ola bilər |
| ZONE_CANCEL_MSG | 1 | 0: giriş olmamış planın ləğv mesajı gəlmir |
| ZONE_EXPIRE_HOURS | 6 | Gözləyən planın ömrü |
| ZONE_RUNAWAY | 20 | Qiymət bu qədər uzaqlaşsa ləğv |
| ZONE_REPEAT_MIN | 120 | Eyni səviyyənin təkrarına fasilə (dəq) |
| ZONE_SAME_DIST | 3 | Bu qədər yaxın səviyyələr eyni sayılır |
| SL_MAX | 15 | Maksimum SL məsafəsi ($) |
| ALLOW_COUNTER | 1 | 0: yalnız trend istiqaməti |

## Bilməli olduqlarınız
- M15 trendi neytraldırsa, H1 istiqaməti istifadə olunur.
- Plan yalnız real TP səviyyələri və uyğun risk/qazanc olanda verilir. Bəzən bir və ya iki tərəf boş qalır.
- GitHub cron gecikə bilər (bəzən 10-30 dəqiqə və ya daha çox). Dəqiq vaxt üçün VPS-də `LOOP=1` daha yaxşıdır.
- Telegram mesajının təkrarlanmaması zəmanətli deyil.
- `state.json` repozitoriyaya yazılır. Public repozitoriyada siqnallarınız hamıya görünər.
- Testlər yalnız kodun davranışını yoxlayır. Qazanc və ya bazar nəticəsi zəmanəti yoxdur.
