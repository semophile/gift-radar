# Getgems: empirical policy coverage redesign — 2026-10-20

**INSUFFICIENT_EVIDENCE_TO_REDESIGN**

Структурное несоответствие почасовой policy наблюдаемой плотности подтверждено. Более широкие окна увеличивают доступность доказательств, но превосходство новой actionable policy не доказано. Завершена Phase 1; Phase 2 не активирована. Production, alert routing, thresholds, collectors и история не менялись.

## 1. Фиксированный causal cutoff и источники
Cutoff **2026-10-20T11:41:01.566506+00:00 UTC = 20.10.2026 14:41:01 МСК**. Загружены 9 574 версии SOLD, дедуплицированы в **8 357** известных provider events; 4 353 cancelSale, 246 registry records →123 collections, 1 097 metadata records, 957 offer-query observations. Для всех входов observed_at и ingested_at<=T; для событий также event_at<=T. История и registry не capped. Каждое historical quote/offer чтение ограничено 2 000 строк; cap на сетке не сработал. Никаких запросов к marketplace API — только native PostgreSQL READ ONLY и локальные файлы.

Полная книга рынка не доказана. 7d event counts — observed partial history, не certified полный рынок за неделю. Почасовые нули рассчитаны только внутри **46 certified closed hours**. Сертификаты текущих checkpoints не переносились назад во времени; для исторического as-of использованы только известные тогда immutable calibration artifacts. Полное покрытие всех закрытых часов окна восстанавливается из artifact лишь когда certified_closed_hours равен числу всех возможных часов window_start..floor(cutoff); иначе отсутствие остаётся UNKNOWN.

Sanitized evidence: `docs/evidence/getgems-policy-coverage-redesign-2026-10-20.json`: все 123 collection rows, distributions, 24 folds, варианты, frozen research selections и provider outcomes. Исходный frozen snapshot хранится в ignored `.local-runtime/getgems-policy-redesign/inputs.json.gz` (~11 MB compressed). Scripts `acquire.py`, `density.py`, `separation.py`, `walkforward.py`, `validate.py`, `finalize.py`, `offer_context.py` находятся там же. Ничего не добавлено в production imports/startup. Actor hashes остаются только в локальных входах; credentials/private account data не выведены в отчёт.

## 2. Воспроизведение предыдущего failure
Предыдущий audit cutoff 14:10:17 МСК: registry123; SOLD24h >=1/2/3/5/10 =114/100/94/79/58; calibrated1; structural-minimum failures121; latest known calibration110 discount-cohort failures и114 offer-context UNKNOWN.

Новый causal cutoff 14:41:01 МСК:
- >= 1 SOLD24h: **113/123**.
- >= 2 SOLD24h: **100/123**.
- >= 3 SOLD24h: **94/123**.
- >= 5 SOLD24h: **81/123**.
- >= 10 SOLD24h: **58/123**.
- Latest frozen calibration proposal: **1/123**; structural failures121; discount failures110; active-offer UNKNOWN114. Artifact не пересчитывался и не переписывался. Его cutoff 10:59:38 UTC предшествует research cutoff; production worker продолжает собственный штатный цикл.
- С cutover до нового cutoff: 1697 сохранённых native решений, **WATCH=0**; EMPIRICAL_POLICY_NOT_CALIBRATED=1365; UNKNOWN trend first failures=188; stale93; liquidity37; competition5; collection-price4; прочие contract/lifecycle5.
- Последний native cycle: 1 473 candidates →1 470 valid →173 policy-evaluated →167 liquidity/comparable passes →0 trend passes →0 eligible. UNKNOWN не означает FALLING. Прежние 188/197 trend rejections остаются UNKNOWN; более поздние решения прибавились преимущественно в policy/stale/liquidity.
- Current fresh valid listings=**1 470**, quote scope=**26/123 collections**, >=3 visible listings у22. Fresh offer rows18 collections; применимый verified offer хотя бы к одному видимому NFT только у9. Это coverage действующего collector, не весь доступный ассортимент Getgems.

## 3. Реальная плотность по 123 коллекциям
Для каждой коллекции evidence содержит counts 1h/3h/6h/12h/24h/48h/7d, fractions certified hours с >=1/2/3 SOLD, hourly p25/p50/p75, longest certified no-sale interval, median/p75/p90 inter-sale time, distinct NFTs, known provider buyers, missing buyers/prices, TON volume, current inventory и offers. При нуле/одном событии interval statistics=unknown; censored boundaries не продолжаются за доказанное окно.
- SOLD/1h across123: p25=0.00, median=0.00, p75=0.00, p90=2.00, max=7.
- SOLD/3h across123: p25=0.00, median=0.00, p75=2.00, p90=4.00, max=15.
- SOLD/6h across123: p25=0.00, median=1.00, p75=3.00, p90=6.00, max=28.
- SOLD/12h across123: p25=1.00, median=3.00, p75=6.00, p90=11.00, max=43.
- SOLD/24h across123: p25=3.00, median=9.00, p75=15.50, p90=22.80, max=91.
- SOLD/48h across123: p25=6.50, median=14.00, p75=26.00, p90=41.80, max=205.
- SOLD/7d across123: p25=21.00, median=42.00, p75=75.50, p90=132.20, max=556.
- У медианной коллекции за 24h **9 SOLD**, но за 1h **0**. За последний час у >=75% коллекций SOLD=0. Median certified-hour fraction with >=1 SOLD=21.74%; p75=34.78%. Почасовой непрерывный поток не типичен.
- Среди 93 коллекций с >=3 distinct SOLD NFTs24h: cross-collection median inter-sale time p25=1 809s, median=3 357.5s, p75=6 488s; p75 inter-sale gap distribution p25=5 095s, median=7 847s, p75=12 373.5s. Это наблюдаемые интервалы, не оценка гарантированного времени продажи листинга.
- В последнем24h наблюдено 1 469 priced provider SOLD, nominal reported volume=48 448.198476732 TON, unknown-price count=0. Максимальная reported sale=9 000 TON (18.58% суммы), top5=40.92%. Они не удалены. Для цены сохраняются collection median/MAD; большой nominal volume не равен подтверждённому on-chain turnover и сильно зависит от дорогих reports.

## 4. Что именно покрывает p25 hourly SOLD>=2
- Сам structural minimum: 2/123 collections (1.63%); provider SOLD count24h=12.05%; nominal TON volume=1.73%; current observed listings=12.31%.
- Полный текущий proposal eligibility: 1/123 collections (0.81%); provider SOLD count24h=6.19%; nominal TON volume=0.79%; current observed listings=11.77%.
121/123 не выдерживают structural minimum. Условие p25>=2 требует >=2 SOLD во многих certified часах, а не просто накопления нескольких сделок за день. Для HIGH_FREQUENCY это осмысленный строгий режим; как единственный путь допуска к исследованию всего продукта он исключает большую часть observed sale count. Замена p25>=2 на p25>=1 не выполнялась и как решение не предлагалась.

## 5. Исследовательская иерархия liquidity: не production policy
Границы не заданы произвольными sales/day. Они определены **наличием достаточных данных** для временного масштаба. Сохраняется существующий sample design=3 distinct priced NFTs; это минимальное доказательство доступности, а не статистическая гарантия точности.
- HIGH_FREQUENCY: >=3 distinct priced SOLD в recent1h и prior1h. Liquidity и trend доступны на часовом масштабе; действующие economics/identity/freshness проверки остаются отдельными. Confidence: ограниченная временная доказательность; market edge NOT_VALIDATED.
- ACTIVE: hourly evidence нет, но хватает двух соседних более широких окон. Проверены отдельно 3h,6h и hierarchy1→3→6. Дополнительный empirical-age вариант предлагает window=ceil(3×p75 собственного observed inter-sale gap24h /3600), minimum1h; затем **проверяет фактические >=3 distinct NFTs в обоих окнах**, а не предполагает их по формуле. Это эвристика выбора temporal scale, не fitted profit model. Диагностический cap24h — граница bounded исследования, не доказанный оптимальный горизонт.
- SPARSE: ни один допустимый маршрут не имеет достаточных данных. Research only, signal запрещён. UNKNOWN остаётся UNKNOWN. Даже у ACTIVE negative observed median/slope означает FALLING и не проходит guard.
- На последнем T: **HIGH_FREQUENCY=2, ACTIVE=37, SPARSE=84**. ACTIVE означает достаточность некоторого wider-window описания, не готовый WATCH. Derived candidate window distribution among93: p25=5h, median=7h, p75=11h, p90=16h. Более низкая частота требует более медленной интерпретации, а не такой же точности, как1h.
- Price reference: существующая A→C→D→E лестница, минимум3 distinct comparable assets; B визуальная близость не выдумывается. Lower tiers имеют меньшую специфичность. Actionable discount требует **собственных prior collection observations**; при их отсутствии NO_PRIOR_COLLECTION_DISCOUNT_EVIDENCE, research only. Confidence всех новых вариантов LOW/NOT_VALIDATED, не вероятность прибыли.
- Reason codes: INSUFFICIENT_REGIME_HISTORY, NO_PRIOR_COLLECTION_DISCOUNT_EVIDENCE, OBSERVED_FALLING_TREND, INSUFFICIENT_ANY_COMPARABLE_EVIDENCE, BELOW_PRIOR_DISCOUNT_GUARD, COMPETITION_UNKNOWN, FEE_ECONOMICS_UNKNOWN, CONCENTRATION_RISK_UNKNOWN, EXACT_URL_UNKNOWN. Это offline labels; production enum/schema не менялись.

## 6. Сравнение trend methods
Validation:18 cutoffs×123=2 214 collection-cutoffs. Буквальная incumbent1h event-count формула имеет14 известных состояний /2 214 (0.63%); диагностическая pair-family консервативно требует3 **distinct NFTs** в каждой половине, поэтому1h у неё13/2 214. Эти два определения не выдаются за одинаковые. Более широкие варианты сравниваются между собой с одинаковым distinct-asset minimum.
- **PAIR_1H**: known=13/2214 (0.59%); one-expensive-sale stress flips=0/13 (0.00%); state switches=3/3 adjacent known pairs (100.00%); known-window median=1.0h.
- **PAIR_3H**: known=120/2214 (5.42%); one-expensive-sale stress flips=14/120 (11.67%); state switches=33/68 adjacent known pairs (48.53%); known-window median=3.0h.
- **PAIR_6H**: known=406/2214 (18.34%); one-expensive-sale stress flips=39/406 (9.61%); state switches=63/286 adjacent known pairs (22.03%); known-window median=6.0h.
- **HIERARCHY_1_3_6**: known=427/2214 (19.29%); one-expensive-sale stress flips=52/427 (12.18%); state switches=104/299 adjacent known pairs (34.78%); known-window median=6.0h.
- **THEIL_SEN_LAST_6_6H**: known=215/2214 (9.71%); one-expensive-sale stress flips=75/215 (34.88%); state switches=53/146 adjacent known pairs (36.30%); known-window median=6.0h.
- **EMPIRICAL_AGE_PAIR**: known=476/2214 (21.50%); one-expensive-sale stress flips=80/476 (16.81%); state switches=78/309 adjacent known pairs (25.24%); known-window median=8.0h.

Median pair methods и MAD не скрывают экстремальные price reports. Theil–Sen реализован как median попарных slopes, без новой зависимости; определение сверено с [официальной документацией SciPy](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.theilslopes.html). При N=6 он **не оказался лучшим**: price-only stress менял знак примерно в34.88% доступных случаев. Weighted median не добавлялась: оснований для defensible weights нет.

Stress: один последний реальный event временно получает price×1000 **только в отдельном trend-function тесте**. Изменённый event никогда не подаётся в candidate/signal/backtest decision path. Это robustness test, не synthetic WATCH или trade. Повторные sign switches не доказывают ложность тренда: состав продаваемых моделей меняется, а у нас нет независимого ground truth.

По availability6h/ladder лучше1h; по сравнению6h с ladder:6h менее переключающийся и немного устойчивее stress, но медленнее. Empirical-age даёт ещё coverage, преимущественно с8–11h окнами, что не поддерживает обещание быстрых flips. Responsiveness здесь измерена temporal window и adjacent-cutoff transitions; causal delay относительно истинного latent trend неизвестен.

Независимый forward price-direction proxy (future collection median против past median; не return конкретного NFT):
- PAIR_1H: 6h direction agrees=0/4 evaluable; censored insufficient future comps=3, not mature=6.
- PAIR_3H: 6h direction agrees=12/30 evaluable; censored insufficient future comps=51, not mature=39.
- PAIR_6H: 6h direction agrees=31/102 evaluable; censored insufficient future comps=191, not mature=113.
- HIERARCHY_1_3_6: 6h direction agrees=35/103 evaluable; censored insufficient future comps=207, not mature=117.
- THEIL_SEN_LAST_6_6H: 6h direction agrees=16/55 evaluable; censored insufficient future comps=76, not mature=84.
- EMPIRICAL_AGE_PAIR: 6h direction agrees=32/84 evaluable; censored insufficient future comps=230, not mature=162.
Это слабые, составозависимые результаты; совпадение направления не позволяет выбрать superior trading policy. Все24h trend-outcome comparisons ещё NOT_MATURE на frozen cutoff.

## 7. Offers и decoupling calibration
Исторически collection offer query виден у98/123, свежие offer rows у18, применимые active offers для видимых NFT у9. В latest collection-query summaries нет доказанного exhausted-empty результата: active_count=None во всех98 summaries; ноль спроса из этого не следует. Свежие queries/quotes покрывают лишь часть коллекций; отсутствие positive context может означать coverage gap, expired/restricted/domain-mismatched offers, а не provider-verified отсутствие offers.

Sufficiency разнесена: sale history >=3 distinct NFTs24h у93; current listings>=3 у22; current positive-discount calibration cohort sufficient у13 по последнему frozen artifact; unrestricted active offer calibration context sufficient у9; current full proposal лишь у1. Даже коллекция с достаточным SOLD history может не иметь sampled quotes/offers. Это **сцепление независимых условий**, а не отсутствие всей liquidity evidence.

Предлагаемая семантика: liquidity устанавливается по SOLD flow/actors/частоте; trend — по observed price windows; price reference — по native same-tier SOLD; actionable discount — по собственным prior price/discount data и subsequent validation. Offer усиливает buy-side evidence; offer-dependent exit economics при отсутствии offer=UNKNOWN. Missing offer !=zero demand. Однако все10 validation research selections двух новых вариантов фактически имели2–6 applicable offers; данных о качестве **no-offer signals** эта выборка не даёт. Снятие mandatory offer guard в live alerts не доказано и не выполнено.

## 8. Discount model: что проверено и что отвергнуто
Current design требует текущих positive-discount asks для появления policy, которой затем проверяет текущие asks. Это не future leakage по clocks, но создаёт selection/circularity: наличие discounted listings определяет возможность вообще измерить liquidity и другие listings коллекции. Устранено лишь в **offline design**: liquidity/trend сначала оцениваются независимо; discount threshold fit использует только предыдущие hourly anchors (latest training cutoff<T).

LEVEL1 offline: в prior24h anchor observations выбирается последнее observation каждого native NFT, минимум3 distinct NFTs с0<=discount<1, threshold=p75 этих collection-relative discounts — та же descriptive quantile идея, но без current quote training. Проверяются одновременно collection reference и выбранный comparable tier. Threshold не является доказанным profitable margin, fees не обнуляются, actual realized price неизвестен.

LEVEL2 regime pooling **не применён**: нормализация discount не делает разные модели/редкости и коллекции автоматически сопоставимыми; отсутствует достаточная межколлекционная chronological outcome validation. Chill Flames threshold никуда не переносился. LEVEL3: нет prior collection evidence →research-only. На последнем T prior descriptive discount samples есть у39 коллекций; это не39 validated policies.

## 9. Walk-forward: design, baseline и coverage
Frozen grid: 19.10 13:00 UTC →20.10 11:00 UTC почасово +20.10 11:41:01 UTC, всего24 anchors. Первые6 (13:00–18:00 19.10) — initial calibration; следующие18 — validation. Для каждого validation cutoff берутся только уже известные SOLD/metadata/quotes, fit на previous anchors, решения фиксируются локально, outcomes считаются отдельным проходом. Expanding prior-only refit допустим; будущие outcomes в fit не использованы. Нет обучения и оценки на одном будущем интервале.

На6 validation anchors отсутствуют fresh quote rows; это data/availability gap, не отсутствие рыночных возможностей. Всего10 677 valid listing-evaluations на вариант; observations могут повторять NFT. Средняя coverage и signals/day сильно зависят от этой сетки, downtime и повторов; daily extrapolation ниже — описательный rate на ~16.68h validation, не forecast нормального дня.

CURRENT_POLICY — буквальный causal reapplication текущего decide на historical inputs с operational SOLD cap2 000 и **существовавшими тогда** frozen policy artifacts. Не переобучается текущая policy на позднем рынке. Исторические offline candidates19.10 не являются потерянными production alerts после cutover20.10: после cutover incumbent WATCH0 подтверждён отдельным SQL.

### CURRENT_POLICY
- Validation evaluations=10677; natural **offline** selections=3, unique NFTs=3; collection-cutoff groups=1; calendar-rate=4.32/day (не product delivery rate); regimes={'HIGH_FREQUENCY': 3}.
- Policy-eligible visible collections per fold min/median/max=0/1.0/1; mean nominal SOLD-volume coverage=0.73%; pooled observed-listing coverage=18.03%. Latest T visible eligible sets перечислены ниже.
- 1h: elapsed-mature=3/3; outcomes={'CENSORED_NO_OBSERVED_EVENT': 3}; observed provider-SOLD fraction=0.00%; median observed time-to-provider-sale=unknowns; controls=1, mature controls=1, control outcomes={'CENSORED_NO_OBSERVED_EVENT': 1}; same-tier future price direction={'UNKNOWN_INSUFFICIENT_SAME_TIER_SOLD': 3}.
- 6h: elapsed-mature=3/3; outcomes={'CENSORED_NO_OBSERVED_EVENT': 3}; observed provider-SOLD fraction=0.00%; median observed time-to-provider-sale=unknowns; controls=1, mature controls=1, control outcomes={'CENSORED_NO_OBSERVED_EVENT': 1}; same-tier future price direction={'FALLING': 3}.
- 24h: elapsed-mature=0/3; outcomes={'NOT_MATURE': 3}; observed provider-SOLD fraction=unknown; median observed time-to-provider-sale=unknowns; controls=1, mature controls=0, control outcomes={'NOT_MATURE': 1}; same-tier future price direction={'NOT_MATURE': 3}.

### KEEP_POLICY_TREND_3H
- Validation evaluations=10677; natural **offline** selections=3, unique NFTs=3; collection-cutoff groups=1; calendar-rate=4.32/day (не product delivery rate); regimes={'HIGH_FREQUENCY': 3}.
- Policy-eligible visible collections per fold min/median/max=0/1.0/1; mean nominal SOLD-volume coverage=0.73%; pooled observed-listing coverage=18.03%. Latest T visible eligible sets перечислены ниже.
- 1h: elapsed-mature=3/3; outcomes={'CENSORED_NO_OBSERVED_EVENT': 3}; observed provider-SOLD fraction=0.00%; median observed time-to-provider-sale=unknowns; controls=1, mature controls=1, control outcomes={'CENSORED_NO_OBSERVED_EVENT': 1}; same-tier future price direction={'UNKNOWN_INSUFFICIENT_SAME_TIER_SOLD': 3}.
- 6h: elapsed-mature=3/3; outcomes={'CENSORED_NO_OBSERVED_EVENT': 3}; observed provider-SOLD fraction=0.00%; median observed time-to-provider-sale=unknowns; controls=1, mature controls=1, control outcomes={'CENSORED_NO_OBSERVED_EVENT': 1}; same-tier future price direction={'FALLING': 3}.
- 24h: elapsed-mature=0/3; outcomes={'NOT_MATURE': 3}; observed provider-SOLD fraction=unknown; median observed time-to-provider-sale=unknowns; controls=1, mature controls=0, control outcomes={'NOT_MATURE': 1}; same-tier future price direction={'NOT_MATURE': 3}.

### KEEP_POLICY_TREND_6H
- Validation evaluations=10677; natural **offline** selections=3, unique NFTs=3; collection-cutoff groups=1; calendar-rate=4.32/day (не product delivery rate); regimes={'HIGH_FREQUENCY': 3}.
- Policy-eligible visible collections per fold min/median/max=0/1.0/1; mean nominal SOLD-volume coverage=0.73%; pooled observed-listing coverage=18.03%. Latest T visible eligible sets перечислены ниже.
- 1h: elapsed-mature=3/3; outcomes={'CENSORED_NO_OBSERVED_EVENT': 3}; observed provider-SOLD fraction=0.00%; median observed time-to-provider-sale=unknowns; controls=1, mature controls=1, control outcomes={'CENSORED_NO_OBSERVED_EVENT': 1}; same-tier future price direction={'UNKNOWN_INSUFFICIENT_SAME_TIER_SOLD': 3}.
- 6h: elapsed-mature=3/3; outcomes={'CENSORED_NO_OBSERVED_EVENT': 3}; observed provider-SOLD fraction=0.00%; median observed time-to-provider-sale=unknowns; controls=1, mature controls=1, control outcomes={'CENSORED_NO_OBSERVED_EVENT': 1}; same-tier future price direction={'FALLING': 3}.
- 24h: elapsed-mature=0/3; outcomes={'NOT_MATURE': 3}; observed provider-SOLD fraction=unknown; median observed time-to-provider-sale=unknowns; controls=1, mature controls=0, control outcomes={'NOT_MATURE': 1}; same-tier future price direction={'NOT_MATURE': 3}.

### KEEP_POLICY_TREND_LADDER
- Validation evaluations=10677; natural **offline** selections=3, unique NFTs=3; collection-cutoff groups=1; calendar-rate=4.32/day (не product delivery rate); regimes={'HIGH_FREQUENCY': 3}.
- Policy-eligible visible collections per fold min/median/max=0/1.0/1; mean nominal SOLD-volume coverage=0.73%; pooled observed-listing coverage=18.03%. Latest T visible eligible sets перечислены ниже.
- 1h: elapsed-mature=3/3; outcomes={'CENSORED_NO_OBSERVED_EVENT': 3}; observed provider-SOLD fraction=0.00%; median observed time-to-provider-sale=unknowns; controls=1, mature controls=1, control outcomes={'CENSORED_NO_OBSERVED_EVENT': 1}; same-tier future price direction={'UNKNOWN_INSUFFICIENT_SAME_TIER_SOLD': 3}.
- 6h: elapsed-mature=3/3; outcomes={'CENSORED_NO_OBSERVED_EVENT': 3}; observed provider-SOLD fraction=0.00%; median observed time-to-provider-sale=unknowns; controls=1, mature controls=1, control outcomes={'CENSORED_NO_OBSERVED_EVENT': 1}; same-tier future price direction={'FALLING': 3}.
- 24h: elapsed-mature=0/3; outcomes={'NOT_MATURE': 3}; observed provider-SOLD fraction=unknown; median observed time-to-provider-sale=unknowns; controls=1, mature controls=0, control outcomes={'NOT_MATURE': 1}; same-tier future price direction={'NOT_MATURE': 3}.

### RESEARCH_HIERARCHICAL_LIQUIDITY
- Validation evaluations=10677; natural **offline** selections=4, unique NFTs=4; collection-cutoff groups=1; calendar-rate=5.75/day (не product delivery rate); regimes={'ACTIVE': 4}.
- Policy-eligible visible collections per fold min/median/max=0/6.0/11; mean nominal SOLD-volume coverage=3.00%; pooled observed-listing coverage=34.33%. Latest T visible eligible sets перечислены ниже.
- 1h: elapsed-mature=4/4; outcomes={'PROVIDER_SOLD': 2, 'CENSORED_NO_OBSERVED_EVENT': 2}; observed provider-SOLD fraction=50.00%; median observed time-to-provider-sale=1507.0s; controls=4, mature controls=4, control outcomes={'CENSORED_NO_OBSERVED_EVENT': 4}; same-tier future price direction={'UNKNOWN_INSUFFICIENT_SAME_TIER_SOLD': 4}.
- 6h: elapsed-mature=0/4; outcomes={'NOT_MATURE': 4}; observed provider-SOLD fraction=unknown; median observed time-to-provider-sale=unknowns; controls=4, mature controls=0, control outcomes={'NOT_MATURE': 4}; same-tier future price direction={'NOT_MATURE': 4}.
- 24h: elapsed-mature=0/4; outcomes={'NOT_MATURE': 4}; observed provider-SOLD fraction=unknown; median observed time-to-provider-sale=unknowns; controls=4, mature controls=0, control outcomes={'NOT_MATURE': 4}; same-tier future price direction={'NOT_MATURE': 4}.

### RESEARCH_EMPIRICAL_AGE
- Validation evaluations=10677; natural **offline** selections=6, unique NFTs=6; collection-cutoff groups=2; calendar-rate=8.63/day (не product delivery rate); regimes={'ACTIVE': 6}.
- Policy-eligible visible collections per fold min/median/max=0/3.0/10; mean nominal SOLD-volume coverage=1.86%; pooled observed-listing coverage=27.59%. Latest T visible eligible sets перечислены ниже.
- 1h: elapsed-mature=4/6; outcomes={'PROVIDER_SOLD': 2, 'CENSORED_NO_OBSERVED_EVENT': 2, 'NOT_MATURE': 2}; observed provider-SOLD fraction=50.00%; median observed time-to-provider-sale=1507.0s; controls=4, mature controls=4, control outcomes={'CENSORED_NO_OBSERVED_EVENT': 4}; same-tier future price direction={'UNKNOWN_INSUFFICIENT_SAME_TIER_SOLD': 4, 'NOT_MATURE': 2}.
- 6h: elapsed-mature=0/6; outcomes={'NOT_MATURE': 6}; observed provider-SOLD fraction=unknown; median observed time-to-provider-sale=unknowns; controls=4, mature controls=0, control outcomes={'NOT_MATURE': 4}; same-tier future price direction={'NOT_MATURE': 6}.
- 24h: elapsed-mature=0/6; outcomes={'NOT_MATURE': 6}; observed provider-SOLD fraction=unknown; median observed time-to-provider-sale=unknowns; controls=4, mature controls=0, control outcomes={'NOT_MATURE': 4}; same-tier future price direction={'NOT_MATURE': 6}.

Latest cutoff policy/data eligibility:
- CURRENT_POLICY: liquidity-eligible collections with visible quotes=1; full descriptive policy-eligible visible collections=1; nominal SOLD-volume covered=0.79%; visible listings=11.77%; offline selections=0.
- KEEP_POLICY_TREND_3H: liquidity-eligible collections with visible quotes=1; full descriptive policy-eligible visible collections=1; nominal SOLD-volume covered=0.79%; visible listings=11.77%; offline selections=0.
- KEEP_POLICY_TREND_6H: liquidity-eligible collections with visible quotes=1; full descriptive policy-eligible visible collections=1; nominal SOLD-volume covered=0.79%; visible listings=11.77%; offline selections=0.
- KEEP_POLICY_TREND_LADDER: liquidity-eligible collections with visible quotes=1; full descriptive policy-eligible visible collections=1; nominal SOLD-volume covered=0.79%; visible listings=11.77%; offline selections=0.
- RESEARCH_HIERARCHICAL_LIQUIDITY: liquidity-eligible collections with visible quotes=11; full descriptive policy-eligible visible collections=6; nominal SOLD-volume covered=3.63%; visible listings=13.88%; offline selections=0.
- RESEARCH_EMPIRICAL_AGE: liquidity-eligible collections with visible quotes=9; full descriptive policy-eligible visible collections=7; nominal SOLD-volume covered=2.37%; visible listings=23.33%; offline selections=2.
Полный registry до ограничения visible quote scopes: hierarchical liquidity+prior discount eligible у10/123, empirical-age у16/123. Это unvalidated eligibility, не validated policy coverage и не число WATCH.

## 10. Provider outcomes и controls: почему superiority не доказано
Validation hierarchy дал4 реальных кандидата **Snoop Doggs в одном cutoff07:00 UTC20.10**. Два имеют последующий provider SOLD через1 507s. Оба reported sale price=5.4 TON и observed ask=5.4 TON: разность proxy=0 до неизвестных будущих расходов. Это не прибыль. Два других outcome=CENSORED_NO_OBSERVED_EVENT; считать их непроданными нельзя. Две продажи имеют одного известного provider buyer и seller и одинаковый timestamp, хотя hash/lt различаются: независимость наблюдений не доказана.

У4 targets есть4 различных frozen exact-cohort controls; у controls за1h positive SOLD не наблюдено. Сравнение2/4 против0/4 — одна collection/time группа, а не статистически доказанный edge; controls matched по existing exact attributes/nearest log price, другие selection differences не устранены. Controls не являются signal gate. Для двух новых empirical-age selections на самом cutoff нет зрелого даже1h outcome и нет safe matched control — они остаются research records, без блокировки по control availability.

Для новых hierarchy/empirical-age selections ни6h, ни24h outcome пока не mature; все3d/7d также не mature. Для incumbent ретроспективных3 кандидатов доступен6h, но event absence остаётся censored. Subsequent same-tier price direction всех mature selected candidates пока UNKNOWN: недостаточно distinct future comps. Ни одного реализованного entry/exit, net PnL или подтверждённой execution эти расчёты не содержат.

## 11. Проверка sparse-market failure hypothesis
Данные поддерживают утверждение, что для большинства observed collections короткий1h signal плохо обеспечен данными: median SOLD1h=0, literal1h trend available0.63% collection-cutoffs. Даже6h trend доступен18.34%, empirical-age21.50%, и часто требует8–18h. Поэтому нельзя обещать массовый краткосрочный flipping product за счёт одной замены окна.

Но недостаточно доказательств для общего вывода «вне нескольких коллекций ничего actionable нет»: registry/quote/offer coverage неполная, matured independent cohorts мало,24h validation отсутствует. Wider-window варианты — гипотеза для будущего bounded shadow сравнения, а не доказанная superior policy. Максимизировать число WATCH по этой истории нельзя.

## 12. Рекомендация и условия следующей фазы
**Не переключать production policy и не внедрять v2 сейчас.** Разделение liquidity, trend, price-reference и discount evidence логически обосновано; количественное преимущество actionable replacement ещё не подтверждено. Простой wider trend при прежнем calibration gate оставляет policy coverage прежней и даёт те же3 validation candidates. Полный redesigned research route расширяет coverage, но качества4–6 selections в1–2 groups недостаточно.

Для следующего сравнения сохранить зафиксированные варианты и параметры исследования, накопить будущие6h/24h outcomes и независимые collection/cutoff группы, затем сравнить с incumbent на одинаковом будущем universe. Предварительно описать неизменяемые метрики и критерии достаточности; не выбирать победителя по росту WATCH или одному2/4. Ближайший минимальный технический horizon для этих frozen selections —24h после последнего cutoff (21.10 14:41 МСК), но один день **не становится автоматически достаточной историей**. Pooling и no-offer actionable branch требуют отдельных доказательств; пока они не допускаются к product cutover.

## 13. Проверки и безопасность
- Реальные read-only SQL/probe +frozen offline walk-forward выполнены. Clock assertions=17224; prefix invariance на4 real cutoffs PASS; repeated provider outcomes175/175 идентичны; sparse signal count0. Dataset SHA256 `6f85071ac225d0e1c0d5ad59a38eede0a7bc92d9ec9e2e166365a72f1aa4b0e4`; selection digest `ac3be0618b0e587ab1e3230572522a60b6344d466afb295bc12dfd068aa51158`. Метод повторно даёт те же результаты при удалении future/late-known records из входа.
- Финальные GET health: collector OK (getgems/getgems_evidence), liquidity OK (getgems_liquidity, collectors_started=false), private bot ONLINE без error; все в paper/getgems-only. Перезапуск не выполнялся.
- Изменены только local research scripts и docs/evidence. App/migrations/tests/.env/DB/runtime/autostart/collectors/bot не менялись. Новый worker/collector не запускался. Полный pytest, Ruff, Mypy не запускались: production code не изменён; это не выдаётся за PASS suite. Проверены фактические offline causal assertions, deterministic prefix comparisons и повторяемость outcomes.
- Thresholds не ослаблялись в production ради WATCH. Offline quantile descriptors явно NOT_VALIDATED. UNKNOWN !=FALLING. Missing offer !=zero demand. Provider SOLD остаётся provider evidence, не execution proof. Исторические решения не переписаны; synthetic profitable signal не создан. Price-only outlier stress не использовался для сигналов. Getgems-only topology и PAPER ONLY сохранены. NO AUTOBUY. NO LIVE TRADING.

**Research verdict: INSUFFICIENT_EVIDENCE_TO_REDESIGN. Phase2 not deployed.**
