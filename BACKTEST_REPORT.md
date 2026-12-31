# Backtest hesabatı
Yaradılıb: 2026-12-31 23:09 UTC. Mənbə: dukascopy.
Tarix aralığı: 2022-12-01 00:00:00+00:00 — 2026-12-30 23:55:00+00:00.
- Fayl: xauusd-m5-ask-all.csv sha256=771812275717ab4f
- Fayl: xauusd-m5-bid-all.csv sha256=15669042200a53ad
## Məlumatın keyfiyyəti
- Xam sətir: 289155; istifadə olunan: 289153; dublikat vaxt: 0
- 75 dəqiqədən uzun iş günü boşluğu: 29; məlumatsız iş günü (bayramlar daxil): 5
- Tarixi spread (USD): median 0.44, 95% 0.84
Xərclər (USD/unsiya): spread = tarixi, minimum 0.3, slippage 0.1, komissiya 0.07.

## Train və Validation (bütün variantlar)
| Variant | Sayı | Win rate | PF | Net R | Orta R | Maks DD (R) |
|---|---|---|---|---|---|---|
| structure / none / 2R [train] | 956 | 42.8% | 0.70 | -162.6 | -0.170 | 168.8 |
| structure / none / 2R [val] | 594 | 45.8% | 0.83 | -52.2 | -0.088 | 59.9 |
| structure / none / 3R [train] | 933 | 42.9% | 0.71 | -156.3 | -0.168 | 160.2 |
| structure / none / 3R [val] | 579 | 45.4% | 0.83 | -52.5 | -0.091 | 61.3 |
| structure / H1 / 2R [train] | 497 | 43.5% | 0.70 | -84.0 | -0.169 | 84.5 |
| structure / H1 / 2R [val] | 348 | 46.6% | 0.83 | -31.5 | -0.091 | 35.5 |
| structure / H1 / 3R [train] | 488 | 43.4% | 0.66 | -95.2 | -0.195 | 95.7 |
| structure / H1 / 3R [val] | 340 | 46.2% | 0.83 | -30.3 | -0.089 | 35.7 |
| structure / H1+M15 / 2R [train] | 403 | 42.7% | 0.69 | -70.5 | -0.175 | 71.0 |
| structure / H1+M15 / 2R [val] | 281 | 48.8% | 0.90 | -14.2 | -0.050 | 18.8 |
| structure / H1+M15 / 3R [train] | 397 | 42.6% | 0.63 | -83.4 | -0.210 | 83.9 |
| structure / H1+M15 / 3R [val] | 274 | 48.2% | 0.90 | -14.1 | -0.051 | 21.2 |
| sweep / none / 2R [train] | 1241 | 44.4% | 0.74 | -183.3 | -0.148 | 187.5 |
| sweep / none / 2R [val] | 741 | 44.4% | 0.75 | -104.6 | -0.141 | 107.3 |
| sweep / none / 3R [train] | 1178 | 44.7% | 0.75 | -162.8 | -0.138 | 167.5 |
| sweep / none / 3R [val] | 721 | 44.4% | 0.75 | -99.2 | -0.138 | 101.7 |
| sweep / H1 / 2R [train] | 376 | 44.1% | 0.68 | -68.0 | -0.181 | 68.5 |
| sweep / H1 / 2R [val] | 176 | 51.7% | 1.03 | 2.7 | 0.015 | 14.4 |
| sweep / H1 / 3R [train] | 374 | 44.1% | 0.67 | -70.8 | -0.189 | 71.3 |
| sweep / H1 / 3R [val] | 175 | 52.0% | 1.04 | 3.0 | 0.017 | 14.1 |
| sweep / H1+M15 / 2R [train] | 41 | 46.3% | 0.67 | -7.3 | -0.179 | 8.9 |
| sweep / H1+M15 / 2R [val] | 12 | 66.7% | 2.41 | 5.8 | 0.487 | 1.5 |
| sweep / H1+M15 / 3R [train] | 41 | 46.3% | 0.75 | -5.6 | -0.136 | 8.4 |
| sweep / H1+M15 / 3R [val] | 12 | 66.7% | 2.61 | 6.7 | 0.556 | 1.5 |
| retest / none / 2R [train] | 904 | 42.3% | 0.67 | -174.1 | -0.193 | 182.7 |
| retest / none / 2R [val] | 472 | 44.7% | 0.81 | -50.7 | -0.107 | 57.9 |
| retest / none / 3R [train] | 904 | 42.4% | 0.66 | -180.9 | -0.200 | 190.0 |
| retest / none / 3R [val] | 471 | 44.6% | 0.83 | -45.6 | -0.097 | 54.0 |
| retest / H1 / 2R [train] | 505 | 43.8% | 0.74 | -75.3 | -0.149 | 83.7 |
| retest / H1 / 2R [val] | 290 | 48.3% | 0.95 | -7.5 | -0.026 | 19.9 |
| retest / H1 / 3R [train] | 505 | 44.0% | 0.72 | -80.0 | -0.159 | 88.5 |
| retest / H1 / 3R [val] | 290 | 48.3% | 0.98 | -3.2 | -0.011 | 16.2 |
| retest / H1+M15 / 2R [train] | 462 | 43.5% | 0.74 | -69.5 | -0.150 | 80.5 |
| retest / H1+M15 / 2R [val] | 278 | 48.2% | 0.97 | -4.1 | -0.015 | 18.3 |
| retest / H1+M15 / 3R [train] | 462 | 43.7% | 0.73 | -72.5 | -0.157 | 83.5 |
| retest / H1+M15 / 3R [val] | 278 | 48.2% | 1.02 | 3.1 | 0.011 | 12.5 |
| momentum / none / 2R [train] | 967 | 44.1% | 0.73 | -142.3 | -0.147 | 158.7 |
| momentum / none / 2R [val] | 436 | 45.0% | 0.83 | -37.7 | -0.086 | 45.3 |
| momentum / none / 3R [train] | 937 | 43.9% | 0.69 | -159.3 | -0.170 | 170.2 |
| momentum / none / 3R [val] | 419 | 45.6% | 0.83 | -36.4 | -0.087 | 46.1 |
| momentum / H1 / 2R [train] | 458 | 43.0% | 0.69 | -80.2 | -0.175 | 89.9 |
| momentum / H1 / 2R [val] | 198 | 43.9% | 0.81 | -20.0 | -0.101 | 24.7 |
| momentum / H1 / 3R [train] | 449 | 43.4% | 0.65 | -88.4 | -0.197 | 92.7 |
| momentum / H1 / 3R [val] | 196 | 44.4% | 0.83 | -17.7 | -0.090 | 23.6 |
| momentum / H1+M15 / 2R [train] | 351 | 43.9% | 0.74 | -52.2 | -0.149 | 63.6 |
| momentum / H1+M15 / 2R [val] | 159 | 45.3% | 0.88 | -9.8 | -0.062 | 14.4 |
| momentum / H1+M15 / 3R [train] | 343 | 44.6% | 0.71 | -55.8 | -0.163 | 63.5 |
| momentum / H1+M15 / 3R [val] | 158 | 45.6% | 0.92 | -6.9 | -0.044 | 13.6 |

**Heç bir variant train+validation şərtlərini keçmədi.** Aşağıdakı OOS yalnız məlumat üçündür.

## Seçilən variant: sweep / H1 / 3R
### Out-of-sample 2026
| Variant | Sayı | Win rate | PF | Net R | Orta R | Maks DD (R) |
|---|---|---|---|---|---|---|
| OOS | 135 | 37.0% | 0.61 | -34.2 | -0.253 | 43.1 |
| OOS, 1.5x xərc | 137 | 36.5% | 0.56 | -39.4 | -0.288 | 47.5 |
| OOS BUY | 57 | 35.1% | 0.56 | -16.5 | -0.290 | 23.2 |
| OOS SELL | 78 | 38.5% | 0.64 | -17.6 | -0.226 | 24.8 |

Orta R, bootstrap aşağı 5%: -0.405

- ✅ ≥60 əməliyyat
- ❌ PF≥1.10
- ❌ orta R>0
- ❌ bootstrap 5%>0
- ❌ DD≤20R
- ❌ 1.5x xərcdə orta R>0

## HÖKM: REJECTED

Keçmiş nəticələr gələcək qazanca zəmanət vermir.
