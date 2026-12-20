# GETGEMS WATCH=0 — root-cause audit, 2026-10-20

**WATCH_ZERO_POLICY_BOTTLENECK: policy отсутствует у 122/123 коллекций; в доступной policy основное препятствие — UNKNOWN короткого тренда. Отдельные дошедшие до цены кандидаты не проходят существующий ценовой guard.**

NATURAL_WATCH_COUNT=0. PAPER ONLY. NO AUTOBUY. NO LIVE TRADING.

## Границы и воспроизводимость
Окно: **2026-10-20 09:55:48.122094+00:00 — 2026-10-20 11:10:17.417372+00:00 UTC**, то есть **12:55:48–14:10:17 МСК**. Это фиксированный аудит, а не обещание отсутствия будущих сигналов. PostgreSQL native, production DB; все диагностические транзакции READ ONLY, statement_timeout 12 секунд. Использованы только существующие локальные GET health/status. Marketplace API, Bot API и операции записи не вызывались.

Полный SQL подсчёт за окно: **1158 сохранённых native решений, 939 уникальных NFT, 66 cycle artifacts**. Все решения прочитаны, выборки вместо полного подсчёта нет. Числа ниже относятся к decision observations, если не написано иначе; один NFT может встречаться повторно. Решения сохраняются вращающейся выборкой до 20 за цикл. Поэтому 1 158 сохранённых решений нельзя выдавать за все просмотренные listings или весь рынок.

Отдельно агрегированы все 66 cycle funnels: 74 727 повторных candidate-evaluations, а не уникальных NFT. Для 65 различных decision cutoffs повторно прочитаны существующие ограниченные operational inputs: последние 2 000 SOLD, metadata, свежие quotes. Все 242 сохранённых policy evaluations совпали по первому не пройденному gate: **0 расхождений**. Для остальных 911 корректных кандидатов без policy вычислена только описательная доступность comparables с уже существующим design minimum=3; policy им не присваивалась, WATCH не генерировался.

Везде соблюдены observed_at<=T, ingested_at<=T и для SOLD event_at<=T. SOLD дедуплицированы по существующему provider_event_key через metrics.latest; повторные версии не считаются новой продажей. Provider SOLD — свидетельство провайдера, не confirmed execution. Отсутствующий quote/offer/peer в partial coverage означает UNKNOWN, а не доказанное отсутствие на рынке.

Источник воспроизведения: `.local-runtime/getgems-watch-zero-audit/{audit.py,replay.py,coverage.py,summarize.py}`. Публичное очищенное evidence: `docs/evidence/getgems-watch-zero-root-cause-2026-10-20.json`; полный census: `docs/evidence/getgems-watch-zero-collection-census-2026-10-20.csv`. Credentials, cookies, sessions и данные кошельков не включены.

## Фактический путь решения
1. `app/getgems_flow/service.py:329 read_rows`, `:556 cycle`: bounded evidence с обоими knowledge clocks; dedup последних quote по native asset. `:145 candidate`: native identity, clocks/freshness, FixPriceSale, TON nano, поздний SOLD/cancel, точная ссылка.
2. `service.py:665–706`: выбирается **policy раньше liquidity gate**, из frozen calibration artifact, известного в T. Без proposal немедленно `EMPIRICAL_POLICY_NOT_CALIBRATED`. Legacy canonical identity и paused marketplaces не требуются.
3. `app/getgems_flow/metrics.py:370 decide`: identity → policy freshness → collection liquidity → provider SOLD comparables → applicable offer → known/non-falling trend → competition → verified fee fields → known concentration → collection-calibrated discount → selected-tier discount.
4. `metrics.py:281 select_comparables`: A exact Model+Backdrop → C Model → D Backdrop → E collection. B отсутствует: доказанной visual similarity нет. Требование distinct comparable assets=3 берётся из действующей policy/design, а не придумано для аудита. Кандидат исключается из своих comparables. Reference — медиана provider SOLD в frozen calibration window.
5. `service.py:105 current_context`, `app/getgems_flow/context.py:119 applicable_offers`, `:28 fee_context`: точное применение offer к native NFT/domain/атрибутам и сроку, отдельные buyer-paid/seller-net/fee/royalty; offer никогда не становится SOLD. Competition считает наблюдаемых exact Model+Backdrop peers, coverage incomplete.
6. `service.py:742`: eligible set формируется **до** controls. `:818–845`: matched controls либо UNAVAILABLE; при точной ссылке оба варианта сохраняют WATCH. Отсутствие ссылки — отдельный безопасный отказ. Только вращающиеся 20 payloads сохраняются; cycle funnel отдельно фиксирует eligibility до этого cap.
7. `app/alerts/repository.py:136 new_decisions`: только новые native WATCH/STRONG_WATCH после activation, не обработанные ранее. `app/alerts/worker.py:65 valid_decision`: native version, LIQUID_WATCH/HOT_FLOW, exact Getgems URL, корректные clocks/freshness. Затем native rendering/delivery; synthetic alert не отправлялся.

## Воронки — разные знаменатели не смешиваются
**Все cycle artifacts (повторные evaluations):**
- TOTAL listings considered: **74,727**.
- Fresh/current по source freshness: **74,431**.
- Collection policy applied: **11,459**.
- Collection liquidity passed: **9,041**.
- Выбран A exact: **260**.
- Выбран C Model: **2,128**.
- Выбран D Backdrop: **781**.
- Выбран E collection: **5,872**.
- Trend passed: **870**.
- Competition passed: **160**.
- Final discount passed: **0**.
- Eligible before output cap: **0**.
- Persisted WATCH: **0**.

Fresh→policy: 62 972 evaluations не имеют policy (84.60% от 74 431 valid source candidates). До source freshness/identity не дошли 296 (0.40% от TOTAL). Policy→liquidity: 2 418 не проходят policy freshness и/или liquidity; cycle payload не сохраняет отдельное разбиение этих двух причин. Нельзя объявлять все 2 418 неликвидными. После liquidity 9 041 имеют usable tiers; trend проходят 870, competition 160; конечный price guard не проходит никто. Cycle payload не хранит отдельные BUY_SIDE_DEMAND/FEE/CONCENTRATION счётчики и reason для каждого несохранённого кандидата: точное разбиение ниже дано для всех сохранённых решений.

**Все 1 158 сохранённых решений (SQL full interval):**
- Fresh/source-valid: 1 153 (99.57%); 5 отклонены на contract/lifecycle. Во всех 1 153 operational views есть SOLD collection activity за 24h. Это observed bounded flow, не complete market census.
- Policy available: 242 (20.90% TOTAL); policy absent: 911 (78.67% TOTAL). Из 242 policy candidates свежесть по policy проходят 208; 34 отвергнуты как stale (14.05% policy / 2.94% TOTAL).
- Liquidity passes 197 (94.71% из 208); 11 reject (5.29% из 208). Все 197 получают usable comparable tier и проходят applicable offer gate.
- Trend passes 9/197 (4.57%); 188 UNKNOWN (95.43%), FALLING=0 среди фактических trend rejections. Competition passes 4/9 (44.44%); 5 UNKNOWN (55.56%).
- Fee algebra и concentration passes 4/4; collection discount passes 0/4, reject 4/4. Selected-tier final discount не достигнут. Signal eligible=0; WATCH=0; WATCH+matched control=0; WATCH+unavailable control=0.

**Параллельная доступность comparables**, а не последовательные взаимоисключающие stages:
- Exact Model+Backdrop: 8 решений / 5 уникальных NFT (0.69% из 1 153); с действующей policy — 8, без policy — 0 описательных observations.
- Model: 62 решений / 36 уникальных NFT (5.38% из 1 153); с действующей policy — 59, без policy — 3 описательных observations.
- Backdrop: 33 решений / 21 уникальных NFT (2.86% из 1 153); с действующей policy — 33, без policy — 0 описательных observations.
- Collection: 1122 решений / 904 уникальных NFT (97.31% из 1 153); с действующей policy — 242, без policy — 880 описательных observations.
B related backdrop: unavailable, не выдумывался. Любой usable tier: 1 122/1 153 (97.31%); у 31 нет ни одного tier с 3 distinct assets. Среди 242 policy decisions usable collection evidence есть у всех. Независимо от раннего отказа applicable offers наблюдались у 1 145/1 153; verified current listing fees у 1 153/1 153. Эти availability counts не означают прохождение всей policy.

## Отказы: ранг, доля и реальные примеры
### EMPIRICAL_POLICY_NOT_CALIBRATED: 911, 78.67% TOTAL
- [EQBF-4rwexhk3YrN90i8v_dFegP3I9Z4h-tU1tdnxda1L9Rh](https://getgems.io/collection/EQBbUKx5CalEly2TekDNeFbv4e02pj6xsAqXZP0X_AprKj4I/EQBF-4rwexhk3YrN90i8v_dFegP3I9Z4h-tU1tdnxda1L9Rh); T=2026-10-20T09:56:58.659349+00:00; ask=5 TON; collection=`EQBbUKx5CalEly2TekDNeFbv4e02pj6xsAqXZP0X_AprKj4I`.
- [EQBG9RL6TIZI7UHaxF6bHrEIwLmAnewqEV4KHr5EaQzEb2Xq](https://getgems.io/collection/EQBw2tO5UaJ4c_YXt3I8y5KD0k37staZxedV2O5HmryiK0dN/EQBG9RL6TIZI7UHaxF6bHrEIwLmAnewqEV4KHr5EaQzEb2Xq); T=2026-10-20T09:56:58.659349+00:00; ask=70 TON; collection=`EQBw2tO5UaJ4c_YXt3I8y5KD0k37staZxedV2O5HmryiK0dN`.
- [EQBGLnFLSLc4wccwkdOuMLgDOnJ7jWYRQbQnZ6PujP8LBHeo](https://getgems.io/collection/EQBw2tO5UaJ4c_YXt3I8y5KD0k37staZxedV2O5HmryiK0dN/EQBGLnFLSLc4wccwkdOuMLgDOnJ7jWYRQbQnZ6PujP8LBHeo); T=2026-10-20T09:56:58.659349+00:00; ask=68 TON; collection=`EQBw2tO5UaJ4c_YXt3I8y5KD0k37staZxedV2O5HmryiK0dN`.

### FALLING_OR_UNKNOWN_PRICE_TREND: 188, 16.23% TOTAL
- [EQBH4WNiPYvb0ivw4eSuFCZcdBDftMe0F37_4-y-IzhkgUYZ](https://getgems.io/collection/EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7/EQBH4WNiPYvb0ivw4eSuFCZcdBDftMe0F37_4-y-IzhkgUYZ); T=2026-10-20T09:56:58.659349+00:00; ask=4.49 TON; collection=`EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7`.
- [EQBHnbcae9FA_-kIDEZVCoyWgXhUJGYJ108nprPZczat3WMy](https://getgems.io/collection/EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7/EQBHnbcae9FA_-kIDEZVCoyWgXhUJGYJ108nprPZczat3WMy); T=2026-10-20T09:56:58.659349+00:00; ask=4.219999999 TON; collection=`EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7`.
- [EQBOWy42bJa2r9FnW0pq9_136HN6IWiOYbnc6A7ddO1tZjiW](https://getgems.io/collection/EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7/EQBOWy42bJa2r9FnW0pq9_136HN6IWiOYbnc6A7ddO1tZjiW); T=2026-10-20T09:56:58.659349+00:00; ask=4.49 TON; collection=`EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7`.

### STALE_OR_FUTURE_LISTING: 34, 2.94% TOTAL
- [EQBtXAqg0S3wVfCqlcv44cdVK2ugIXIkkUI4B-Eu5NE-8-3Q](https://getgems.io/collection/EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7/EQBtXAqg0S3wVfCqlcv44cdVK2ugIXIkkUI4B-Eu5NE-8-3Q); T=2026-10-20T10:59:46.110148+00:00; ask=4.48 TON; collection=`EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7`.
- [EQBwRBeFovFmyGjpWiFaNYw2szv_pGl0_UOBcOY9VAg21TDB](https://getgems.io/collection/EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7/EQBwRBeFovFmyGjpWiFaNYw2szv_pGl0_UOBcOY9VAg21TDB); T=2026-10-20T10:59:46.110148+00:00; ask=4.4 TON; collection=`EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7`.
- [EQBxvMLpCZhsx7hrwd4om_2f0VLeKSOyqVcDTEn5Q_qnt41e](https://getgems.io/collection/EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7/EQBxvMLpCZhsx7hrwd4om_2f0VLeKSOyqVcDTEn5Q_qnt41e); T=2026-10-20T10:59:46.110148+00:00; ask=4.48 TON; collection=`EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7`.

### INSUFFICIENT_COLLECTION_LIQUIDITY: 11, 0.95% TOTAL
- [EQBgPigK4fP7tMbxPcPafjtHTtNyt3OY0k_FdPqnLgRmZtVJ](https://getgems.io/collection/EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7/EQBgPigK4fP7tMbxPcPafjtHTtNyt3OY0k_FdPqnLgRmZtVJ); T=2026-10-20T10:56:16.611457+00:00; ask=4.2 TON; collection=`EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7`.
- [EQBhyT17GgcCi73mNAdcWu15RY5NFUVNNA_BnN6JkCe3vNmz](https://getgems.io/collection/EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7/EQBhyT17GgcCi73mNAdcWu15RY5NFUVNNA_BnN6JkCe3vNmz); T=2026-10-20T10:56:16.611457+00:00; ask=4.5 TON; collection=`EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7`.
- [EQBkXMLZKs0ICoenEYq1C4CidcBEGhDw_DekxiMse1ZYJjjY](https://getgems.io/collection/EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7/EQBkXMLZKs0ICoenEYq1C4CidcBEGhDw_DekxiMse1ZYJjjY); T=2026-10-20T10:57:24.898511+00:00; ask=4.5 TON; collection=`EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7`.

### COMPETITION_UNKNOWN: 5, 0.43% TOTAL
- [EQBgPigK4fP7tMbxPcPafjtHTtNyt3OY0k_FdPqnLgRmZtVJ](https://getgems.io/collection/EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7/EQBgPigK4fP7tMbxPcPafjtHTtNyt3OY0k_FdPqnLgRmZtVJ); T=2026-10-20T10:50:39.087436+00:00; ask=4.2 TON; collection=`EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7`.
- [EQBhyT17GgcCi73mNAdcWu15RY5NFUVNNA_BnN6JkCe3vNmz](https://getgems.io/collection/EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7/EQBhyT17GgcCi73mNAdcWu15RY5NFUVNNA_BnN6JkCe3vNmz); T=2026-10-20T10:50:39.087436+00:00; ask=4.5 TON; collection=`EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7`.
- [EQBkXMLZKs0ICoenEYq1C4CidcBEGhDw_DekxiMse1ZYJjjY](https://getgems.io/collection/EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7/EQBkXMLZKs0ICoenEYq1C4CidcBEGhDw_DekxiMse1ZYJjjY); T=2026-10-20T10:50:39.087436+00:00; ask=4.5 TON; collection=`EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7`.

### DISCOUNT_BELOW_CALIBRATED_COLLECTION_THRESHOLD: 4, 0.35% TOTAL
- [EQBlHyyhj-jFFEh7TP29d6ugolxOdfv0_vrFtsr-jUnkIuk1](https://getgems.io/collection/EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7/EQBlHyyhj-jFFEh7TP29d6ugolxOdfv0_vrFtsr-jUnkIuk1); T=2026-10-20T10:50:39.087436+00:00; ask=4.3393897 TON; collection=`EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7`.
- [EQBXmoqZzJYDby9fd8b4gAw66zww5U4SxDM_vYQAb1VcNUfQ](https://getgems.io/collection/EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7/EQBXmoqZzJYDby9fd8b4gAw66zww5U4SxDM_vYQAb1VcNUfQ); T=2026-10-20T10:51:46.640768+00:00; ask=4.48 TON; collection=`EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7`.
- [EQBPq6EGTjY0ir-FwoC8a6SAMumEVQv0UAdsPaPi-mJ3Td0D](https://getgems.io/collection/EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7/EQBPq6EGTjY0ir-FwoC8a6SAMumEVQv0UAdsPaPi-mJ3Td0D); T=2026-10-20T10:53:59.990271+00:00; ask=4.339390001 TON; collection=`EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7`.

### PRICE_UNIT_UNKNOWN: 3, 0.26% TOTAL
- `EQCf8aVVeoKjC8vnYwWILdyOhIIK4zxEKkGhuDHvRObClJMV` (verified URL unavailable); T=2026-10-20T10:12:53.147421+00:00; ask=unknown TON; collection=`EQDumy3bnZYzV4bSWMSSZkmXqx50XuH5d9RlX_yEi2FNlivk`.
- `EQBn0H5u4BEm9vr4No9tBHtEEYgQfLVzPPiblS5C0ieYKFlx` (verified URL unavailable); T=2026-10-20T10:58:31.748868+00:00; ask=unknown TON; collection=`EQDx-SqQEhP9Rzfi2cqdehTVUvQbArsUz1X7t-ul8IiKZpYb`.
- `EQCf8aVVeoKjC8vnYwWILdyOhIIK4zxEKkGhuDHvRObClJMV` (verified URL unavailable); T=2026-10-20T10:16:14.531489+00:00; ask=unknown TON; collection=`EQDumy3bnZYzV4bSWMSSZkmXqx50XuH5d9RlX_yEi2FNlivk`.

### LATER_PROVIDER_LIFECYCLE: 1, 0.09% TOTAL
- `EQDmIzJXCFbdHWsIuaKOWrmCOA0WWM5rgtucDkJGKwow0IA1` (verified URL unavailable); T=2026-10-20T10:22:58.964018+00:00; ask=unknown TON; collection=`EQAaTIR7oJyowDiumYLVN0oe61kGE3I6EPEn7WgHPGuWAeCy`.
Доступно только 1 таких решений; дополнительные примеры не создавались.

### FIXED_PRICE_REQUIRED: 1, 0.09% TOTAL
- `EQBUgmpTyYHxHzfZEX-j7e242EZfpPCQkT3Ej1zT_er0j5VF` (verified URL unavailable); T=2026-10-20T10:52:52.917977+00:00; ask=unknown TON; collection=`EQDQ6DjRabTYSAxf2xrZsnsXtqcIm1bj9dF5x_h8lNjWPmH4`.
Доступно только 1 таких решений; дополнительные примеры не создавались.

Коды traced: policy absent — service.cycle до decide; STALE — metrics.decide freshness; liquidity — metrics.decide COLLECTION_LIQUIDITY; trend — PRICE_TREND (UNKNOWN и FALLING различаются в funnel); competition — ACTIVE_COMPETITION; discount — COLLECTION_PRICE_DISCOUNT; PRICE_UNIT_UNKNOWN/FIXED_PRICE_REQUIRED/LATER_PROVIDER_LIFECYCLE — service.candidate. Controls/exact-combo/legacy identity не являются зарегистрированными first-fail причинами.

## Изолированное снятие одного blocker: только диагностический подсчёт
Ни gate, ни production policy не изменены. Ниже независимые gate predicates на тех же real as-of inputs; новый decision/WATCH artifact не создавался.
- Policy absent (911): все 911 уже source-valid, но численно вычислить дальнейшую eligibility без policy невозможно: отсутствуют разрешённые calibrated thresholds. Можно направить 911 в следующий policy-dependent evaluation entry point, **нельзя утверждать, что 911 пройдут liquidity или станут WATCH**. Ответ о числе, проходящем следующий gate: UNKNOWN, а не оценка на выдуманных порогах.
- UNKNOWN trend (188): при исключении только этого gate 188 доходят до competition; 39 проходят competition, 149 остаются COMPETITION_UNKNOWN. Все 39 затем проваливают collection discount. Полностью проходящих оставшиеся gates: 0.
- Policy freshness (34): при исключении только этого gate все 34 доходят до liquidity, 0 его проходят. Freshness не ослаблялась.
- Collection liquidity (11): при исключении только этого gate 11/11 проходят comparables и offers, далее 11 UNKNOWN trend. Итог remaining-gates=0.
- Competition (5): при исключении только этого gate 5/5 проходят fee algebra/concentration, далее все 5 проваливают collection discount. Итог=0.
- Collection discount (4): при исключении только этого gate все 4 доходят до selected-tier discount и 0 проходят его. Итог=0.
- Invalid price/fixed-price/later lifecycle (5): безопасного однопараметрического counterfactual с неизменёнными достоверными данными нет. Удаление проверки не создаёт неизвестную цену/действующий listing; следующие passes UNKNOWN.

## Controls и fallback
Controls не блокируют eligibility: eligible до matching=0 во всех cycle artifacts. Код явно допускает WATCH+MATCHED и WATCH+UNAVAILABLE. Естественных WATCH за окно нет, поэтому ни одну из этих двух delivery branches невозможно заявить live-tested на реальном сигнале; synthetic WATCH ради проверки не создавался.

Exact-combo **не является универсальным comparables gate**: в полной cycle воронке реально выбирались C=2 128, D=781, E=5 872, A=260. В сохранённых policy evaluations 197 прошли comparables без универсального требования A. Fallback уже работает. Однако отдельный conservative **competition guard требует хотя бы одного наблюдаемого exact Model+Backdrop peer**. Отсутствие такого peer даёт UNKNOWN, даже когда E-comparables есть. Это фактически ограничивает fallback-кандидатов на другом этапе: 5 first-fail решений; 191/242 не имеют этого context при независимом просмотре всех gates. Менять определение competition в этом audit нельзя: это иной economic guard, а не сломанный comparable selector. Среди этих 5 изолированное снятие competition всё равно не даёт проходящего price guard кандидата.

## Calibration census: 123 коллекции
Последний известный calibration artifact: `d59a03ac-4cd2-594b-a7e4-210206044a7f`, cutoff=2026-10-20T10:59:38.920617+00:00, window_start=2026-10-18T12:00:00+00:00. Его окно около 47 часов, **не равно 24h**. Для census 24h выполнен отдельный SQL по event_at и обоим knowledge clocks с dedup provider_event_key.
- >= 1 provider SOLD / 24h: **114/123**.
- >= 2 provider SOLD / 24h: **100/123**.
- >= 3 provider SOLD / 24h: **94/123**.
- >= 5 provider SOLD / 24h: **79/123**.
- >= 10 provider SOLD / 24h: **58/123**.
- Policy proposal available: **1/123 — Chill Flames**; not calibrated: **122/123**. Validated strategy policy: не доказана; artifact status DESCRIPTIVE_RESEARCH_ONLY, proposal PROPOSED_REQUIRES_VALIDATION, edge_tested=false.
- Действующий design minimum — **3 distinct assets**, не default=10 из сигнатуры calibrate: research.py передаёт analytics_min_comparables=3. Минимум certified closed hours — 24; реально у всех 123 по 46. Недостаток общей хронологии сейчас не dominant blocker.

- EMPIRICAL_ACTIVITY_BELOW_POLICY_STRUCTURAL_MINIMUM: 121/123; среди 113 active uncalibrated — 112. Причины пересекаются.
- ACTIVE_OFFER_CONTEXT_UNKNOWN: 114/123; среди 113 active uncalibrated — 105. Причины пересекаются.
- INSUFFICIENT_CURRENT_DISCOUNT_COHORT: 110/123; среди 113 active uncalibrated — 101. Причины пересекаются.
- INSUFFICIENT_DISTINCT_PRICED_NFTS: 14/123; среди 113 active uncalibrated — 8. Причины пересекаются.
- BUYER_DIVERSITY_PARTIALLY_UNKNOWN: 6/123; среди 113 active uncalibrated — 1. Причины пересекаются.

Структурное требование: p25 количества SOLD в certified hour >=2. Это требует устойчивого потока во многих часах, а не просто 10 SOLD/сутки. 121/123 его не выполняют. Дополнительно нужны >=3 current nonnegative-discount quotes, известные buyers и достоверный unrestricted collection offer context. В calibration inputs quotes есть лишь у 24/123 collections, offer rows у 18/123, metadata у 110/123; presence offer row не означает applicable active unrestricted offer. Поэтому ACTIVE_OFFER_CONTEXT_UNKNOWN не доказывает отсутствие спроса у всей коллекции. 114 активных коллекций имеют хотя бы один SOLD24h, но policy proposal лишь у одной; это сильный policy/coverage bottleneck. Одного ожидания большей давности может не хватить: редкий почасовой flow не станет dense от накопления месяцев.

Top observed SOLD24h и причины:
- Chill Flames: SOLD24h=93; p25/hour=2.00; policy=YES; no calibration rejection.
- Vice Creams: SOLD24h=88; p25/hour=2.00; policy=NO; INSUFFICIENT_CURRENT_DISCOUNT_COHORT, ACTIVE_OFFER_CONTEXT_UNKNOWN.
- Snoop Doggs: SOLD24h=82; p25/hour=1.00; policy=NO; INSUFFICIENT_CURRENT_DISCOUNT_COHORT, ACTIVE_OFFER_CONTEXT_UNKNOWN, EMPIRICAL_ACTIVITY_BELOW_POLICY_STRUCTURAL_MINIMUM.
- Liberty Figures: SOLD24h=44; p25/hour=1.00; policy=NO; INSUFFICIENT_CURRENT_DISCOUNT_COHORT, ACTIVE_OFFER_CONTEXT_UNKNOWN, EMPIRICAL_ACTIVITY_BELOW_POLICY_STRUCTURAL_MINIMUM.
- Ice Creams: SOLD24h=40; p25/hour=0.00; policy=NO; ACTIVE_OFFER_CONTEXT_UNKNOWN, EMPIRICAL_ACTIVITY_BELOW_POLICY_STRUCTURAL_MINIMUM.
- Lol Pops: SOLD24h=37; p25/hour=0.25; policy=NO; ACTIVE_OFFER_CONTEXT_UNKNOWN, EMPIRICAL_ACTIVITY_BELOW_POLICY_STRUCTURAL_MINIMUM.
- Instant Ramens: SOLD24h=36; p25/hour=0.00; policy=NO; ACTIVE_OFFER_CONTEXT_UNKNOWN, EMPIRICAL_ACTIVITY_BELOW_POLICY_STRUCTURAL_MINIMUM.
- Snow Mittens: SOLD24h=29; p25/hour=0.00; policy=NO; INSUFFICIENT_CURRENT_DISCOUNT_COHORT, ACTIVE_OFFER_CONTEXT_UNKNOWN, EMPIRICAL_ACTIVITY_BELOW_POLICY_STRUCTURAL_MINIMUM.
- Jolly Chimps: SOLD24h=29; p25/hour=0.00; policy=NO; INSUFFICIENT_CURRENT_DISCOUNT_COHORT, ACTIVE_OFFER_CONTEXT_UNKNOWN, EMPIRICAL_ACTIVITY_BELOW_POLICY_STRUCTURAL_MINIMUM.
- Light Swords: SOLD24h=28; p25/hour=0.00; policy=NO; INSUFFICIENT_CURRENT_DISCOUNT_COHORT, ACTIVE_OFFER_CONTEXT_UNKNOWN, EMPIRICAL_ACTIVITY_BELOW_POLICY_STRUCTURAL_MINIMUM.
- Happy Brownies: SOLD24h=24; p25/hour=0.00; policy=NO; ACTIVE_OFFER_CONTEXT_UNKNOWN, EMPIRICAL_ACTIVITY_BELOW_POLICY_STRUCTURAL_MINIMUM.
- Spiced Wines: SOLD24h=23; p25/hour=0.00; policy=NO; INSUFFICIENT_CURRENT_DISCOUNT_COHORT, EMPIRICAL_ACTIVITY_BELOW_POLICY_STRUCTURAL_MINIMUM.

## Почему trend/liquidity UNKNOWN: ограниченная operational история и плотность
Во всех 65 replay cutoffs reader SOLD capped=2 000; quotes и metadata не capped. Это ограниченный observed рынок, не доказательство отсутствия продаж. Проверен отдельный DB-only полный известный SOLD набор Chill Flames на последнем T=11:09:46 UTC: 93 raw=93 logical SOLD24h, против 85 в operational view; 83 distinct vs 76. Но за 1h в обоих наборах только **2 distinct SOLD**, а policy требует minimum_comparables=3 для AVAILABLE hourly summary. Числовой minimum_hourly_sales=2 выполнен, дополнительный sample status — нет. Full known DB trend также UNKNOWN: снятие cap само по себе на этом T не устраняет отсутствие достаточной recent/prior часовой выборки. Аудит не менял cap.

Trend requires >=3 priced events отдельно в последнем и предыдущем часе. 188 actual trend-first failures — UNKNOWN; FALLING=0. На всех 242 policy observations независимо от ранних gates UNKNOWN=233, rising=9. Называть эти отказы доказанным падением рынка неправильно. У трёх frozen policy artifact версий freshness=438/528/217 секунд, hourly sales=2, comparables=3; minimum discount=0.0025/0/0. Это уже сохранённые автоматические версии, не изменения аудита. Последняя policy freshness короче предыдущей — часть source-valid quotes становится policy-stale.

## Лучшие отклонённые real samples
Детерминированно выбраны 6 уникальных NFT с наибольшим observed selected-reference discount и 3 лучших из calibrated cohort. Это screening по provider SOLD proxy; коллекционный reference не доказывает fair value конкретной модели. Цены/ссылки ниже **исторические as-of T**, не обещание текущего listing или исполнимого offer.
### 1. Tama Gadgets: ask 4.29 TON; EMPIRICAL_POLICY_NOT_CALIBRATED
- NFT `EQf_tg_gift_______________________82gtxhAAEg2myP`; collection `EQA_kx2WOydXWzYUYO1DP80aHl4yhlLGYhxjPAtRPNjMgfYM`; T=2026-10-20T10:25:12.717231+00:00; [сохранённая точная Getgems ссылка](https://getgems.io/collection/EQA_kx2WOydXWzYUYO1DP80aHl4yhlLGYhxjPAtRPNjMgfYM/EQf_tg_gift_______________________82gtxhAAEg2myP). Model=Amber, Backdrop=French Blue; policy=not calibrated.
- SOLD counts 1h/6h/24h=0/1/1; latest SOLD age=16667.717231s; trend=UNKNOWN; distinct comps A/C/D/E=0/0/0/3, sample minimum=3; window=165552s.
- Selected-tier reference=19; collection reference=19 TON; selected discount=0.7742105263157894736842105263; collection discount=0.7742105263157894736842105263. Lower-tier references retain lower specificity.
- Collection offers: count=0, best buyer-paid=unknown, best seller-net=unknown TON. NFT offers: count=0, best buyer-paid=unknown, best seller-net=unknown. Missing means unknown; no fill assumed.
- Observed exact-cohort competing listings=0, cheaper=0; complete market inventory=unknown. Current listing fee status=VERIFIED; buyer-paid=4.29, seller-net=4.2042, fee=0.0858, royalty=0 TON. Offer-net minus ask=unknown TON. Future exit net/profit=unknown.

### 2. Bow Ties: ask 5.7 TON; EMPIRICAL_POLICY_NOT_CALIBRATED
- NFT `EQDVB227jAOkpkc74aHy1i3jzKanjqfsPlpQrsBqwR57Cyow`; collection `EQDpxJ6VAwUA-tX6w8ACnoAJLrP3hKWmieBl71uv1_qKRD3x`; T=2026-10-20T10:20:44.248085+00:00; [сохранённая точная Getgems ссылка](https://getgems.io/collection/EQDpxJ6VAwUA-tX6w8ACnoAJLrP3hKWmieBl71uv1_qKRD3x/EQDVB227jAOkpkc74aHy1i3jzKanjqfsPlpQrsBqwR57Cyow). Model=Ladybug, Backdrop=Tactical Pine; policy=not calibrated.
- SOLD counts 1h/6h/24h=0/1/11; latest SOLD age=11462.248085s; trend=UNKNOWN; distinct comps A/C/D/E=0/0/0/13, sample minimum=3; window=165552s.
- Selected-tier reference=11; collection reference=11 TON; selected discount=0.4818181818181818181818181818; collection discount=0.4818181818181818181818181818. Lower-tier references retain lower specificity.
- Collection offers: count=2, best buyer-paid=5.181600003, best seller-net=5.077968003 TON. NFT offers: count=0, best buyer-paid=unknown, best seller-net=unknown. Missing means unknown; no fill assumed.
- Observed exact-cohort competing listings=0, cheaper=0; complete market inventory=unknown. Current listing fee status=VERIFIED; buyer-paid=5.7, seller-net=5.643, fee=0.057, royalty=0 TON. Offer-net minus ask=-0.622031997 TON. Future exit net/profit=unknown.

### 3. Bow Ties: ask 5.97 TON; EMPIRICAL_POLICY_NOT_CALIBRATED
- NFT `EQCcJSaBlzY-bVQWDI0_gMI7e9eu05oKF34LfOamLpH1F_Ri`; collection `EQDpxJ6VAwUA-tX6w8ACnoAJLrP3hKWmieBl71uv1_qKRD3x`; T=2026-10-20T10:12:53.147421+00:00; [сохранённая точная Getgems ссылка](https://getgems.io/collection/EQDpxJ6VAwUA-tX6w8ACnoAJLrP3hKWmieBl71uv1_qKRD3x/EQCcJSaBlzY-bVQWDI0_gMI7e9eu05oKF34LfOamLpH1F_Ri). Model=Mistletoe, Backdrop=Tactical Pine; policy=not calibrated.
- SOLD counts 1h/6h/24h=0/1/11; latest SOLD age=10991.147421s; trend=UNKNOWN; distinct comps A/C/D/E=0/1/0/13, sample minimum=3; window=165552s.
- Selected-tier reference=11; collection reference=11 TON; selected discount=0.4572727272727272727272727273; collection discount=0.4572727272727272727272727273. Lower-tier references retain lower specificity.
- Collection offers: count=2, best buyer-paid=5.181600003, best seller-net=5.077968003 TON. NFT offers: count=0, best buyer-paid=unknown, best seller-net=unknown. Missing means unknown; no fill assumed.
- Observed exact-cohort competing listings=1, cheaper=0; complete market inventory=unknown. Current listing fee status=VERIFIED; buyer-paid=5.97, seller-net=5.6715, fee=0, royalty=0.2985 TON. Offer-net minus ask=-0.892031997 TON. Future exit net/profit=unknown.

### 4. Bow Ties: ask 5.99 TON; EMPIRICAL_POLICY_NOT_CALIBRATED
- NFT `EQDQ1faDVUaZ3ngGVnu1mxRNCBDbc2vUmGc01HI1mf8VEYuL`; collection `EQDpxJ6VAwUA-tX6w8ACnoAJLrP3hKWmieBl71uv1_qKRD3x`; T=2026-10-20T10:19:37.524753+00:00; [сохранённая точная Getgems ссылка](https://getgems.io/collection/EQDpxJ6VAwUA-tX6w8ACnoAJLrP3hKWmieBl71uv1_qKRD3x/EQDQ1faDVUaZ3ngGVnu1mxRNCBDbc2vUmGc01HI1mf8VEYuL). Model=Cherries, Backdrop=Rifle Green; policy=not calibrated.
- SOLD counts 1h/6h/24h=0/1/11; latest SOLD age=11395.524753s; trend=UNKNOWN; distinct comps A/C/D/E=0/0/0/13, sample minimum=3; window=165552s.
- Selected-tier reference=11; collection reference=11 TON; selected discount=0.4554545454545454545454545455; collection discount=0.4554545454545454545454545455. Lower-tier references retain lower specificity.
- Collection offers: count=2, best buyer-paid=5.181600003, best seller-net=5.077968003 TON. NFT offers: count=0, best buyer-paid=unknown, best seller-net=unknown. Missing means unknown; no fill assumed.
- Observed exact-cohort competing listings=0, cheaper=0; complete market inventory=unknown. Current listing fee status=VERIFIED; buyer-paid=5.99, seller-net=5.8702, fee=0.1198, royalty=0 TON. Offer-net minus ask=-0.912031997 TON. Future exit net/profit=unknown.

### 5. Bow Ties: ask 6 TON; EMPIRICAL_POLICY_NOT_CALIBRATED
- NFT `EQC_8eGvD9KiR2YgJMT_J9i1MXhmqf3fTrfwk6ULF9fx2kLA`; collection `EQDpxJ6VAwUA-tX6w8ACnoAJLrP3hKWmieBl71uv1_qKRD3x`; T=2026-10-20T10:15:06.736580+00:00; [сохранённая точная Getgems ссылка](https://getgems.io/collection/EQDpxJ6VAwUA-tX6w8ACnoAJLrP3hKWmieBl71uv1_qKRD3x/EQC_8eGvD9KiR2YgJMT_J9i1MXhmqf3fTrfwk6ULF9fx2kLA). Model=Squid Tie, Backdrop=Azure Blue; policy=not calibrated.
- SOLD counts 1h/6h/24h=0/1/11; latest SOLD age=11124.73658s; trend=UNKNOWN; distinct comps A/C/D/E=0/0/0/13, sample minimum=3; window=165552s.
- Selected-tier reference=11; collection reference=11 TON; selected discount=0.4545454545454545454545454545; collection discount=0.4545454545454545454545454545. Lower-tier references retain lower specificity.
- Collection offers: count=2, best buyer-paid=5.181600003, best seller-net=5.077968003 TON. NFT offers: count=0, best buyer-paid=unknown, best seller-net=unknown. Missing means unknown; no fill assumed.
- Observed exact-cohort competing listings=0, cheaper=0; complete market inventory=unknown. Current listing fee status=VERIFIED; buyer-paid=6, seller-net=5.7, fee=0, royalty=0.3 TON. Offer-net minus ask=-0.922031997 TON. Future exit net/profit=unknown.

### 6. Bow Ties: ask 6 TON; EMPIRICAL_POLICY_NOT_CALIBRATED
- NFT `EQDoifS8ZSvzCDqtwkoLSudtJNaQGAa_3xkARDpihFrrhUco`; collection `EQDpxJ6VAwUA-tX6w8ACnoAJLrP3hKWmieBl71uv1_qKRD3x`; T=2026-10-20T10:22:58.964018+00:00; [сохранённая точная Getgems ссылка](https://getgems.io/collection/EQDpxJ6VAwUA-tX6w8ACnoAJLrP3hKWmieBl71uv1_qKRD3x/EQDoifS8ZSvzCDqtwkoLSudtJNaQGAa_3xkARDpihFrrhUco). Model=Modern Art, Backdrop=Celtic Blue; policy=not calibrated.
- SOLD counts 1h/6h/24h=0/1/11; latest SOLD age=11596.964018s; trend=UNKNOWN; distinct comps A/C/D/E=0/0/0/13, sample minimum=3; window=165552s.
- Selected-tier reference=11; collection reference=11 TON; selected discount=0.4545454545454545454545454545; collection discount=0.4545454545454545454545454545. Lower-tier references retain lower specificity.
- Collection offers: count=2, best buyer-paid=5.181600003, best seller-net=5.077968003 TON. NFT offers: count=0, best buyer-paid=unknown, best seller-net=unknown. Missing means unknown; no fill assumed.
- Observed exact-cohort competing listings=0, cheaper=0; complete market inventory=unknown. Current listing fee status=VERIFIED; buyer-paid=6, seller-net=5.7, fee=0, royalty=0.3 TON. Offer-net minus ask=-0.922031997 TON. Future exit net/profit=unknown.

### 7. Chill Flames: ask 4 TON; FALLING_OR_UNKNOWN_PRICE_TREND
- NFT `EQf_tg_gift_______________________8BeU3lAAHeO3Tv`; collection `EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7`; T=2026-10-20T10:29:44.098961+00:00; [сохранённая точная Getgems ссылка](https://getgems.io/collection/EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7/EQf_tg_gift_______________________8BeU3lAAHeO3Tv). Model=Spring Grove, Backdrop=Hunter Green; policy=available.
- SOLD counts 1h/6h/24h=6/17/84; latest SOLD age=1021.098961s; trend=UNKNOWN; distinct comps A/C/D/E=0/1/0/118, sample minimum=3; window=165552s.
- Selected-tier reference=4; collection reference=4 TON; selected discount=0; collection discount=0. Lower-tier references retain lower specificity.
- Collection offers: count=4, best buyer-paid=3.66, best seller-net=3.5868 TON. NFT offers: count=0, best buyer-paid=unknown, best seller-net=unknown. Missing means unknown; no fill assumed.
- Observed exact-cohort competing listings=0, cheaper=0; complete market inventory=unknown. Current listing fee status=VERIFIED; buyer-paid=4, seller-net=3.92, fee=0.08, royalty=0 TON. Offer-net minus ask=-0.4132 TON. Future exit net/profit=unknown.

### 8. Chill Flames: ask 4 TON; FALLING_OR_UNKNOWN_PRICE_TREND
- NFT `EQf_tg_gift_______________________8BeU3lAAK_kjFn`; collection `EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7`; T=2026-10-20T10:29:44.098961+00:00; [сохранённая точная Getgems ссылка](https://getgems.io/collection/EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7/EQf_tg_gift_______________________8BeU3lAAK_kjFn). Model=Birthday Cake, Backdrop=Feldgrau; policy=available.
- SOLD counts 1h/6h/24h=6/17/84; latest SOLD age=1021.098961s; trend=UNKNOWN; distinct comps A/C/D/E=1/2/2/117, sample minimum=3; window=165552s.
- Selected-tier reference=4; collection reference=4 TON; selected discount=0; collection discount=0. Lower-tier references retain lower specificity.
- Collection offers: count=4, best buyer-paid=3.66, best seller-net=3.5868 TON. NFT offers: count=0, best buyer-paid=unknown, best seller-net=unknown. Missing means unknown; no fill assumed.
- Observed exact-cohort competing listings=0, cheaper=0; complete market inventory=unknown. Current listing fee status=VERIFIED; buyer-paid=4, seller-net=3.92, fee=0.08, royalty=0 TON. Offer-net minus ask=-0.4132 TON. Future exit net/profit=unknown.

### 9. Chill Flames: ask 4.16 TON; FALLING_OR_UNKNOWN_PRICE_TREND
- NFT `EQf_tg_gift_______________________8BeU3lAATJl3Gd`; collection `EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7`; T=2026-10-20T10:31:57.430671+00:00; [сохранённая точная Getgems ссылка](https://getgems.io/collection/EQBlBJ4n01pmYez5VPd8Wo598s8agbQCyVOjucXKxLDAi9r7/EQf_tg_gift_______________________8BeU3lAATJl3Gd). Model=Lego, Backdrop=Grape; policy=available.
- SOLD counts 1h/6h/24h=6/17/84; latest SOLD age=1154.430671s; trend=UNKNOWN; distinct comps A/C/D/E=0/2/1/118, sample minimum=3; window=165552s.
- Selected-tier reference=4; collection reference=4 TON; selected discount=-0.04; collection discount=-0.04. Lower-tier references retain lower specificity.
- Collection offers: count=5, best buyer-paid=3.67, best seller-net=3.5966 TON. NFT offers: count=0, best buyer-paid=unknown, best seller-net=unknown. Missing means unknown; no fill assumed.
- Observed exact-cohort competing listings=0, cheaper=0; complete market inventory=unknown. Current listing fee status=VERIFIED; buyer-paid=4.16, seller-net=4.0768, fee=0.0832, royalty=0 TON. Offer-net minus ask=-0.5634 TON. Future exit net/profit=unknown.

Из 1 153 source-valid observations 192 имеют ask ниже collection median, но это **не 192 выгодных сделок**. У части есть sparse/неспецифичные SOLD references и отсутствует policy/почасовой спрос. В calibrated cohort только четыре **дошедших** до economic gate решения отвергнуты по цене; независимый diagnostic price predicate нарушен у 238/242. Нельзя переносить этот calibrated guard на остальные коллекции или объявлять все 1 158 экономически плохими. Среди всех 242 calibrated observations нет кандидата, проходящего остальные gates при исключении только comparables. Ни одного otherwise-valid сигнала, потерянного controls/exact-combo selector, не обнаружено.

## Bot / runtime
GET health: 8000 product_mode=getgems_only, workers=getgems/getgems_evidence; 8001 workers=getgems_liquidity, collectors_started=false, learning_enabled=false; 8002 bot ONLINE, product_mode=getgems_liquidity, sent_today=0, sent24h=0, watch_today=0, delivery_failures=0. Legacy performance counters в status не являются новой native WATCH активностью.

Проверены single listeners: 8000 PID25948, 8001 PID26828, 8002 PID30968. Процессы не перезапускались. 8001 стартовал 12:55:50, metrics.py modified 19.10; service.py mtime 13:04:12 позже старта worker. Поэтому проверка не выдаёт текущий disk source за dump загруженного bytecode: version/context markers и 242/242 as-of first-fail replays подтверждают наблюдаемый путь; невыполненные WATCH branches не считаются live-exercised. Current source явно не gates controls и поддерживает C/D/E; реальная cycle воронка независимо подтверждает C/D/E. Бот сейчас правильно ничего не отправляет: eligible before output cap=0 во всех 66 cycles, а не только ноль сохранённых alert intents.

## Ответы на 15 вопросов
1. WATCH=0 прежде всего из-за policy coverage (1/123) и UNKNOWN trend; у дошедших до цены guard не выполнен. Доказательства полного отсутствия выгодных рыночных возможностей нет.
2. Top5: EMPIRICAL_POLICY_NOT_CALIBRATED=911; FALLING_OR_UNKNOWN_PRICE_TREND=188 (все UNKNOWN); STALE_OR_FUTURE_LISTING=34; INSUFFICIENT_COLLECTION_LIQUIDITY=11; COMPETITION_UNKNOWN=5.
3. 911/1 158 =78.67% сохранённых решений. В полном повторном cycle cohort 62 972/74 431=84.60% source-valid evaluations без policy. Знаменатели различны.
4. Controls: нет зарегистрированного блокирования; eligible до matching=0. Source поддерживает обе control branches; естественного сигнала для live delivery branch проверки нет.
5. Exact Model+Backdrop: не hard gate comparables; A→C→D→E реально используются. Отдельный competition guard требует observed exact peers и может дать UNKNOWN — это отмеченное ограничение, не скрытый обязательный A-comparable.
6. 62 rejected decision observations (36 уникальных NFT) имеют >=3 distinct Model comps; 59 с policy, 3 без policy — descriptive only.
7. 1 122 rejected observations (904 уникальных NFT) имеют >=3 collection comps; 242 с policy, 880 без policy — descriptive only.
8. В calibrated cohort 0 проходят все остальные gates при исключении только comparables. Для 911 без policy число не определено без выдумывания guards. Fallback уже существует.
9. Реальных first-fail economic rejections=4, все выше collection guard. Independently 238/242 calibrated observations нарушают collection discount predicate; это пересекающиеся diagnostic failures, не 238 дополнительно дошедших до economics. Общерыночный profit неизвестен.
10. Offers: sequential direct rejects=0/197 reached. Наличие active offer — значимый calibration blocker (114/123 collections, 105 active uncalibrated); это UNKNOWN context, не доказанное отсутствие offers. Независимо missing applicable offers=8/1 153.
11. Falling momentum: 0 actual rejections с FALLING; UNKNOWN trend отверг 188. Поэтому проблема не доказанное отрицательное momentum.
12. Да, для большинства наблюдаемого рынка design/coverage сейчас структурно жёсткие: 121/123 ниже p25 hourly>=2, 122 без policy при 114 SOLD-active. Нельзя обещать, что простое ожидание исправит почасовую плотность или missing current quote/offer context.
13. Да. Native eligible=0 ещё до output cap; bot ONLINE и native-only, exact URL required. Подтверждённого native WATCH, потерянного доставкой, за окно нет.
14. Аудитом не изменено ни одного threshold, policy artifact, collector или runtime flag. Исторические automatic hourly calibration версии учтены как существовавшие в T.
15. Синтетические WATCH не создавались и не отправлялись.

## Изменения и проверки
Production code, .env, DB, scheduler, collectors, bot, calibration и thresholds не менялись; restart не выполнялся. Исправления A/B не требуются: controls уже decoupled и hierarchical comparator fallback действует. Созданы только локальные audit scripts и отчёт/evidence. Pytest/Ruff/Mypy **не запускались**, согласно заданию при отсутствии изменения production code; это не PASS tests. Выполнены реальные read-only PostgreSQL SQL counts, полное чтение interval решений, детерминированный as-of replay всех 242 policy decisions и local health/status GET.

Следующий обоснованный шаг — отдельно согласованный пересмотр структуры policy/calibration coverage с chronological validation, а не автоматическое ослабление guards ради WATCH. Текущего аудита недостаточно, чтобы обещать прибыль или признать любую из низких asks пригодной к покупке.

**WATCH_ZERO_POLICY_BOTTLENECK: 122/123 collections without policy; UNKNOWN hourly trend in admitted cohort; observed late-stage asks fail existing price guards.**

NATURAL_WATCH_COUNT=0

PAPER ONLY. NO AUTOBUY. NO LIVE TRADING.
