# Strategiya və sınaq planı (testdən ƏVVƏL sabitlənib)

## Məlumat
- Backtest: yalnız REAL tarixçə. 1) `data/broker_m5.csv` (MT5 ixracı, varsa); 2) Dukascopy M5 bid+ask.
- Mid = (bid+ask)/2; hər şamın tarixi spread-i, minimum 0.30 USD. Slippage 0.10, komissiya 0.07 (fərziyyə).
- M15 və H1 M5-dən qurulur. Canlı siqnal Twelve Data ilə gəlir: fərqli mənbədir, demo-da müqayisə edilməlidir.
- Süni məlumat yalnız proqram testlərindədir; nəticəyə və hökmə daxil olmur.
- Heç bir variant train+validation keçməsə, ən yaxşı validation variantının 2026 nəticəsi yalnız məlumat
  üçün göstərilir (APPROVED mümkün deyil). Bundan sonra 2026 yeni qaydalar üçün "toxunulmamış" sayılmır.

## Namizədlər (SELL güzgü şəklindədir)
| Ad | BUY qurulması (M5 bağlanışında) |
|---|---|
| structure | M15-də HH+HL; son 6 şamda EMA20-yə geri çəkilmə; close son 6 şamın high-ından yuxarı |
| sweep | low dünənki low və ya Asiya (00-07) low-undan aşağı keçir, close geri yuxarıda, yaşıl şam |
| retest | son 12 şamda Asiya high-ı qırılıb; indi səviyyəyə qayıdıb üstündə bağlanır |
| momentum | gövdə > ATR14, close şamın yuxarı 25%-də, 12 şamlıq high qırılır, ATR14 > ATR100 |

Trend filtri: none / H1 / H1+M15 (EMA20>EMA50 və close>EMA50). TP2: 2R / 3R.
Cəmi 4×3×2 = 24 variant. Metodlar qarışdırılmır; hər biri ayrıca ölçülür.

## Ortaq qaydalar
- Siqnal saatı: 07:00-17:00 UTC. Son 12 M5 şamı fasiləsiz olmalıdır.
- SL: son 3 şamın low-u − 0.2 ATR. Risk 0.5-3 ATR arasında və ≥ 2 USD olmalıdır.
- Giriş: növbəti şamın açılışı. Qiymət siqnaldan 0.3 ATR-dən çox qaçıbsa, əməliyyat yoxdur.
- TP1 = 1R (50% bağlanır, SL girişə çəkilir), TP2 = 2R və ya 3R (qalan 50%).
- Maksimum 4 saat (48 şam). Eyni anda yalnız 1 əməliyyat.
- Eyni şamda SL və TP: SL sayılır. Gap olarsa stop daha pis qiymətlə icra olunur.
- Xəbər filtri YOXDUR (etibarlı tarixi xəbər təqvimi ilə test edilməyib).

## Seçim protokolu
- Train 2023-2024, Validation 2025, Out-of-sample (OOS) 2026.
- Train keçidi: ≥150 əməliyyat, PF ≥1.15, orta R >0.05.
- Validation keçidi: ≥60 əməliyyat, PF ≥1.10, orta R >0. Keçənlərdən ən yüksək orta R seçilir.
- OOS yalnız SEÇİLMİŞ 1 variant üçün açılır: ≥60 əməliyyat, PF ≥1.10, orta R >0,
  gün üzrə bootstrap-ın aşağı 5% sərhədi >0, maks. DD ≤20R, xərclər 1.5 dəfə olanda da orta R >0.
- Bir şərt belə pozulsa: REJECTED, bot siqnal göndərmir.
- OOS nəticəsini gördükdən sonra qayda dəyişsəniz, 2026 artıq "toxunulmamış" deyil.
  Yeni hökm üçün yeni canlı məlumat lazımdır. Hər OOS açılışı `oos_log.txt`-yə yazılır.

## Canlı demo
Yalnız APPROVED variant. Ən azı 3 ay və 100 əməliyyat. Canlı orta R backtestdən xeyli
aşağıdırsa (və ya ≤0), strategiya dayandırılır.
