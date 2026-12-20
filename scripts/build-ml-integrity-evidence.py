"""Bounded architecture manifest. Distinguish code tests, live proof and blocked data."""

import hashlib
import importlib.metadata
import json
from pathlib import Path

from app.domain import utcnow
from app.learning.features import FEATURE_NAMES
from app.learning.integrity import FAMILIES, VERSION
from app.learning.models import EXECUTION_POLICY, FEATURE_SET, LABEL_POLICY, LearningPolicy

root=Path("docs/evidence")
before=json.loads((root/"ml-architecture-before.json").read_text(encoding="utf-8"))
policy=LearningPolicy().model_dump(mode="json")
matrix={
    "temporal_feature_extraction":{"existing":True,"implementation":"immutable snapshot and attribute clocks; mapping created_at; frozen frames"},
    "frozen_forecasts":{"existing":True,"implementation":"append-only learning_artifacts; recorded clock eligibility"},
    "label_maturity":{"existing":True,"implementation":"as-of target quote; actual recorded evaluation clock; missing unavailable"},
    "purged_validation":{"existing":True,"implementation":"expanding chronological windows; labels known before next boundary; 2 folds"},
    "baseline_comparison":{"existing":True,"implementation":"same held-out rows; time-block macro metrics; persistence"},
    "model_registry":{"existing":True,"strengthened":"versions, code/data digests, family IDs and manifest"},
    "calibration":{"existing":True,"status":"PARTIAL","implementation":"sale research held-out isotonic; ask quantile coverage; not execution probability"},
    "uncertainty":{"existing":True,"status":"PARTIAL","implementation":"P10/50/90 research outputs; empirically gated; no validated certainty"},
    "feature_ablation":{"existing":False,"status":"CODE_READY_DATA_GATED","implementation":"numeric ridge family removal; identical held-out rows; not CatBoost ablation"},
    "drift_detection":{"existing":True,"status":"PARTIAL","implementation":"paired forecast error vs baseline; other drift dimensions unavailable without comparable windows"},
    "champion_challenger":{"existing":False,"status":"EXPLICIT_TRANSITION_HELPER_READY","implementation":"six states; no automatic champion; challenger diagnostics do not change live model selection"},
    "execution_evidence":{"existing":True,"implementation":"provider claims separated from native execution receipts"},
    "tonapi":{"existing":False,"status":"CODE_READY_NOT_CONFIGURED","implementation":"typed httpx REST allowlist; existing evidence/checkpoints; separate shadow task"},
    "execution_deduplication":{"existing":True,"implementation":"logical network/NFT/tx ID; content receipts dedupe; shadow creates zero labels"},
    "provenance":{"existing":True,"strengthened":"normalized raw transaction digests, trace IDs, identity knowledge time"},
    "reproducibility":{"existing":True,"strengthened":"feature/label/code/fold digests; deterministic seed and IDs"},
}

def write(name,data):
    path=root/(name+'.json')
    if path.exists():path=path.with_stem(path.stem+'-'+utcnow().strftime('%Y%m%dT%H%M%SZ'))
    path.write_text(json.dumps({"recorded_at":utcnow().isoformat(),**data},indent=2)+'\n',encoding='utf-8')
    return str(path)

paths=[]
paths.append(write('ml-causal-feature-audit',{"feature_set":FEATURE_SET,"feature_names":FEATURE_NAMES,
    "knowledge_rule":"max(observed_at,ingested_at,identity_mapping_known_at)<=prediction_time",
    "future_onchain_receipts_used_in_ask_features":False,"historical_identity_from_current_projection":False,
    "frame_provenance":"snapshot_ids, excluded_snapshot_ids, run_ids, sources, as_of, version, quality",
    "unsupported_features":"transaction liquidity, executed prices, owner-change features, future metadata"}))
paths.append(write('ml-target-audit',{"ask_target":"future_robust_unique_gift_cohort_ask_median_proxy",
    "label_policy":LABEL_POLICY,"execution_policy":EXECUTION_POLICY,
    "execution_probability":"INSUFFICIENT_EXECUTION_LABELS",
    "sale_research_target":"official newly reported sale transitions conditional on coverage; not observed listing execution",
    "survival":"existing right-censored research; informative censoring limitation; no fabricated time-to-sale",
    "unavailable_or_censored_is_negative":False,"tonapi_labels_eligible":False}))
paths.append(write('ml-model-registry-audit',{"matrix":matrix,"registry_version":VERSION,
    "feature_set":FEATURE_SET,"families":["persistence","CatBoost CPU MultiQuantile","fixed L2 numeric linear research"],
    "hyperparameters":"fixed, recorded, no tuning on validation; CatBoost seed42",
    "production_forecast_selection":"existing validated shadow then experimental; no new automatic promotion"}))
paths.append(write('ml-baseline-challenger-audit',{"same_validation_rows":True,
    "comparison":"log MAE, pinball, quantile coverage, macro per UTC tick",
    "gate_policy":policy,"additional_challenger":"fixed L2 log-return coordinate descent, training-only scaling",
    "research_fit_cap":5000,"cap_semantics":"explicit refusal, not silent sample removal",
    "economic_superiority_proven":False}))
paths.append(write('ml-validation-integrity',{"chronological":True,"random_split":False,
    "purge":"training feature time AND label knowledge before validation start",
    "fold_windows_overlap":False,"minimum_folds":2,"train_ticks":100,"validation_ticks":24,
    "train_calendar_seconds":604800,"validation_calendar_seconds":172800,
    "tests":"tests/test_learning.py, tests/test_learning_integrity.py, tests/test_learning_integrity_postgres.py"}))
paths.append(write('ml-calibration-readiness',{"status":"PARTIAL",
    "ask":"quantile coverage measured out of sample, no fitted held-out conformal correction",
    "official_sale_transition":"existing train/calibration/validation isotonic and finite-bin support",
    "execution_probability":"NOT_READY_STRONG_EXECUTION_LABELS_REQUIRED"}))
paths.append(write('ml-feature-ablation-readiness',{"status":"CODE_READY_DATA_GATED",
    "families":FAMILIES,"scope":"numeric linear research; CatBoost feature importance not claimed",
    "out_of_sample_gain_proven":False,"execution":"only after unchanged fold quality gates and resource cap"}))
paths.append(write('ml-drift-readiness',{"status":"PARTIAL","performance":"paired mature errors, >=48 independent UTC ticks",
    "feature_prediction_target_calibration_drift":"UNAVAILABLE_without_supported_comparable_windows",
    "causal_regimes":"observed IQR/median and gift sample-size regimes; not market regime or sales activity",
    "automatic_aggressive_retraining":False}))
paths.append(write('ml-paper-evaluation-readiness',{"status":"PARTIAL","existing":"immutable paper orders/positions/ask-proxy backtest",
    "fees_unknown_not_zero":True,"realized_profit":None,"ml_driven_automatic_paper_strategy_added":False,
    "limitation":"No execution probability or verified net expected value; asks remain hypothetical exits"}))
paths.append(write('tonapi-integration-before',{"integration_existed":False,
    "evidence":"pre-change code search empty and before /tonapi/status HTTP404",
    "key_present":before['tonapi_configured']}))
paths.append(write('tonapi-installation',{"method":"direct typed REST using existing dependency",
    "dependency":"httpx","installed_version":importlib.metadata.version('httpx'),
    "dependency_policy":">=0.28,<1","new_dependencies":[],"contract_version":"tonapi-rest-v2-2026-10-15",
    "reason":"reuse existing async runtime, strict GET allowlist; SDK adds no required functionality",
    "official_spec_sha256":hashlib.sha256(Path('.local-runtime/tonapi-openapi.json').read_bytes()).hexdigest(),
    "sources":["https://raw.githubusercontent.com/tonkeeper/opentonapi/master/api/openapi.json",
                "https://docs.tonapi.io/tonapi/rest-api"]}))
paths.append(write('tonapi-security-audit',{"key_hardcoded":False,"key_logged":False,"key_in_evidence":False,
    "dotenv_gitignored":'.env' in Path('.gitignore').read_text(),
    "methods":"GET only, no redirect, fixed configured network origin",
    "secrets":"SecretStr repr excluded, finite error codes, no HTTP error payload retention",
    "wallet_keys":False,"writes":False}))
paths.append(write('tonapi-verification-policy',{"version":"tonapi-shadow-evidence-v1",
    "execution":"provider SOLD candidate + confirmed canonical NFT + matching provider tx in trace + successful TEP62 NFT transfer and state change + prior sale-contract NFT binding + linked buyer payment and successful seller receipt",
    "actions":"optional counterparty hints; never sufficient; missing hint leaves weaker transfer status",
    "price":"attached TON is not effective price; native execution amount unavailable until a separate settlement decoder proves it",
    "execution_prices_automatically_confirmed":False,
    "raw":"bounded normalized transaction refs, raw content SHA256, response digest",
    "trusted_indexer_limitation":"independent from marketplace, not full cryptographic block/liteserver proof",
    "knowledge":"receipt and identity knowledge must be ingested by cutoff; no consumer promotes shadow receipt to label",
    "missing_evidence":"unavailable, never sale=false",
    "sources":["https://docs.tonapi.io/tonapi/rest-api/events","https://docs.tonapi.io/tonapi/rest-api/traces",
                "https://github.com/ton-blockchain/TEPs/blob/master/text/0062-nft-standard.md"]}))
paths.append(write('tonapi-verification-sample',{"sample_basis":"10 real recent provider SOLD rows, no TONAPI request without key",
    "provider_rows":before.get('candidate_sample',[]),"verified_executions":0,"verified_prices":0,
    "blockers":["TONAPI_CONFIGURATION","COVERAGE"],
    "synthetic_happy_path":"tests/test_tonapi.py; NOT live execution proof"}))
paths.append(write('tonapi-rate-limit-observability',{"independent_of_telegram":True,
    "default_rps":0.2,"default_hourly_request_budget":30,"budget_includes_retries":True,
    "durable_pre_invocation_reservations":True,"retry_after_cooldown_restored":True,
    "bounds":{"candidates_per_cycle":5,"lookback_days":2,"trace_transactions":128,"body_bytes":2000000},
    "requests_without_key":0,"global_timeout_increased":False,
    "metrics":"requests_total, successful_requests, 429_total, 5xx_total, timeouts_total, retry_total, latency_milliseconds_total, last_success_epoch",
    "candidate_queue":"confirmed identities prioritized; due markers allow late resolution; permanent offchain unavailable is terminal"}))
print(json.dumps({"written":len(paths),"artifacts":paths}))
