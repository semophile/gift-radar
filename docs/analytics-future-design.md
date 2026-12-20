# Архив будущего design: sales analytics и simulation

Этот документ сохраняет исходный design для этапов после PHASE 3. Реализованный
ask-proxy слой описан в [analytics.md](analytics.md). Формулы ниже не реализованы
и не относятся к текущему scope.

## Текущие метрики

Для уникальных наблюдавшихся listings одной collection/source/currency сортируются цены p₁≤…≤pₙ. Floor=p₁; median_top_k=median первых min(k,n) цен, k=5/10; listed_count=n. Depth(q)=число pᵢ≤floor×(1+q/100), q=1,2,5,10. Это глубина предложений около floor, не ликвидность исполнения. Пустая выборка: floor=NULL, count=0. Incomplete batch обязательно сохраняет complete=false. Неизвестные sales/volume/offers отсутствуют в JSON, а не подменяются нулями.

## Fair value: будущий design по подтверждённым sales

Comparables используют только подтверждённые продажи, известные системе на decision time T, в сопоставимой валюте: A=collection/model/backdrop/symbol, B=collection/model/backdrop, C=collection/model/symbol, D=collection/model, E=collection. Порядок fallback фиксирован; minimum effective sample size, recency horizon и confidence penalty должны быть versioned configuration. Listing asks не замещают sale observations.

Вес продажи возраста a: w=exp(-ln(2)×a/H). H — half-life в согласованных единицах времени. Никакое численное H сейчас не назначено: выбирать на walk-forward train folds по ошибке прогноза и stability, не на полном будущем датасете. Weighted median — первая цена, cumulative weight которой достигает половины суммы. Effective sample size=(Σw)²/Σw² помогает отличить множество старых records от достаточной свежей выборки.

Фильтрация MAD/IQR задаёт calibrated threshold; при MAD=0 нужен явный fallback, а не деление на ноль. Сохранять raw estimate, filtered estimate, rejected event IDs, counts и reason. Любые wash-trade flags не уничтожают исходную sale. Confidence и интервалы калибруются на out-of-sample errors; rarity/номер учитываются только при устойчивом доказанном premium, иначе adjustment=1 с явным объяснением.

Концепция FV=comparable estimate×momentum adjustment×liquidity adjustment×market adjustment. Не применять одновременно одинаковый эффект в comp selection и нескольких adjustment: отслеживать attribution. Output: fair_value_ton, bounds, confidence, comparable_count/level, parameters/version/cutoff. При отсутствии FX нельзя выдавать XTR estimate как TON.

## Liquidity и momentum: будущий design по подтверждённым sales

Liquidity features: verified sales velocity/volume, active inventory, depth, spread, bids, time-to-sale, churn, concentration при легитимно доступных ownership data. Нормализация — empirical CDF/rank относительно исторической reference cohort, сформированной строго до T. Итоговый 0–100 score и class boundaries калибруются на наблюдаемое время выхода; до такой калибровки публиковать features/uncertainty, не произвольный score. Unsold listings — censored observations, не исключать из time-to-sale dataset. Missing bid/feed уменьшает confidence, не означает нулевой спрос.

Momentum учитывает изменения и ускорения floor/sales/volume, inventory depletion, offer growth, spread/depth. Signs, horizons и нормализация должны быть конфигурируемыми, fitted на прошлой reference cohort. Rising floor при падающих sales/растущих listings — отдельный suspicious regime. Score в [-100,100] и regime label не являются вероятностью; confidence требует coverage и устойчивости по нескольким признакам.

## Opportunity и simulation: будущий контракт

Expected net exit = conservative exit price − exit fee − transfer cost − expected slippage. Expected net profit = expected net exit − purchase price − entry fee − explicit risk reserve; ROI = profit / полный entry cost. Fees/currency/date должны иметь provenance. Любой риск reserve должен объяснять конкретное предположение и не дублировать уже учтённый slippage. Score связывается с калиброванной utility/вероятностью успешного выхода, с additive attribution в выбранной шкале; нельзя складывать случайные несопоставимые показатели.

Paper fills требуют доступного listing/liquidity, задержки, вероятности исполнения и ограниченного объёма; market high выше target не гарантирует exit. Stop/take/trailing/fair-value/momentum/holding exits — отдельные события state machine. Сохранять assumptions, fees и execution evidence. Затем walk-forward validation, parameter stability и полный fee/slippage stress test. Backtests должны учитывать observed_at **и** ingested_at<=T, survival/censoring и недоступные/исчезнувшие коллекции. Реализованный listings_as_of — фундамент, не готовый backtester.
