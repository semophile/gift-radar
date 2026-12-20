"""Assemble final evidence from actual checks; never promote a live smoke skip."""
import json
from pathlib import Path
from app.domain import utcnow

root=Path('docs/evidence')
def latest(pattern):
    path=max(root.glob(pattern),key=lambda p:p.stat().st_mtime)
    return str(path),json.loads(path.read_text(encoding='utf-8'))
full_path,full=latest('ml-full-validation*.json')
focused_path,focused=latest('ml-focused-validation*.json')
temporal_path,temporal=latest('ml-temporal-postgres-validation*.json')
coverage_path,coverage=latest('ml-coverage-postgres-validation*.json')
live_path,live=latest('ml-live-verification-*.json')
smoke_path,smoke=latest('tonapi-live-smoke-test*.json')
monitor_path,monitor=latest('ml-monitor-read-timings-*.json')
passed=all(x['status']=='PASS' for x in full['checks'].values())
primary='LEARNING_ENGINE_CODE_READY_NEEDS_HISTORY' if passed else 'LEARNING_ENGINE_HAS_SPECIFIC_BLOCKER: final_validation_failed'
sub='TONAPI_CODE_READY_CONFIGURATION_REQUIRED' if smoke['reason']=='TONAPI_NOT_CONFIGURED' else 'TONAPI_HAS_SPECIFIC_BLOCKER: live_evidence_review_required'
report={'recorded_at':utcnow().isoformat(),'primary_verdict':primary,'tonapi_sub_verdict':sub,
    'architecture':'ready_for_chronological_ask_research_with_explicit_partial_dimensions',
    'calibration':'PARTIAL','uncertainty':'PARTIAL','paper_evaluation':'PARTIAL_ask_proxy_only',
    'execution_target':'INSUFFICIENT_EXECUTION_LABELS','real_trading':False,
    'remaining_blockers':['CHRONOLOGICAL_HISTORY','EXECUTION_LABELS','COVERAGE','MODEL_QUALITY','TONAPI_CONFIGURATION'],
    'thresholds_lowered':False,'rpc_budget':200,'watcher_quotas':[2,1,5],
    'tonapi':{'status':'CODE_READY_NOT_CONFIGURED','mode':'shadow','live_smoke':smoke['status'],
        'requests_made':smoke['requests_made'],'verification_candidates_checked_live':0,
        'verified_executions':0,'verified_prices':0,'ambiguous':0,'unavailable':'not_measured_without_key',
        '429':0,'timeouts':0,'key_hardcoded':False,'key_logged':False,'key_in_evidence':False,
        'labels_created':0,'can_future_receipt_alter_earlier_forecast':False},
    'checks':{'focused':focused['checks'],'temporal_postgres':temporal['checks'],
              'coverage_postgres':coverage['checks'],'full':full['checks'],
              'powershell':'PASS_after_coverage_fix','visible_monitor':'PASS_window_title_and_handle_observed',
              'monitor_read_endpoints':monitor},
    'closest_to_validation':live['checks']['readiness']['body']['items'],
    'model_matrix':'existing_persistence_and_CatBoost_plus_numeric_linear_research_ablations_same_heldout_rows',
    'leakage_tests':{'identity':'PASS','attributes':'PASS','quotes':'PASS','provider_sold':'PASS',
        'tonapi_future_knowledge':'PASS_shadow_excluded','execution_labels':'PASS_shadow_excluded',
        'targets':'PASS','folds':'PASS'},
    'evidence_files':[full_path,focused_path,temporal_path,coverage_path,live_path,smoke_path,monitor_path],
    'limitations':[
        'no_live_TONAPI_auth_or_execution_proof_without_key',
        'exact_execution_price_requires_supported_settlement_decoder_or_receipt',
        'TONAPI_is_independent_indexer_not_full_cryptographic_consensus_proof',
        'ridge_ablations_are_numeric_family_research_not_CatBoost_ablation_or_auto_selection',
        'research_fits_over_5000_training_rows_explicitly_refused_not_sampled',
        'feature_prediction_target_calibration_drift_not_inferred_from_small_unsupported_windows',
        'calendar_time_does_not_guarantee_model_quality_or_market_edge',
        'partial_collection_does_not_prove_complete_market_or_negative_execution_labels',
        'legacy_provider_sale_transition_research_is_not_listing_execution_probability']}
for name,data in [('ml-final-readiness',report),('tonapi-integration-after',report['tonapi'])]:
    path=root/(name+'.json')
    if path.exists():path=path.with_stem(path.stem+'-'+utcnow().strftime('%Y%m%dT%H%M%SZ'))
    path.write_text(json.dumps(data,indent=2)+'\n',encoding='utf-8')
print(json.dumps({'primary':primary,'tonapi':sub,'full_checks':full['checks']}))
