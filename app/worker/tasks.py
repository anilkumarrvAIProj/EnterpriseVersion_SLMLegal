"""
app/worker/tasks.py
────────────────────
Stage 9: L1-L6 + L8 + L9 full pipeline.
Fully synchronous — uses psycopg2 via app/worker/db.py.
"""
from datetime import datetime, timezone

from celery.utils.log import get_task_logger

from app.worker.celery_app import celery_app

logger = get_task_logger(__name__)


# H7: Only retry on network/infra errors — not logic/data errors
_RETRIABLE_ERRORS = (ConnectionError, TimeoutError, OSError)
try:
    import httpx as _httpx
    _RETRIABLE_ERRORS = _RETRIABLE_ERRORS + (_httpx.TimeoutException, _httpx.ConnectError)
except ImportError:
    pass


@celery_app.task(
    bind=True,
    name="app.worker.tasks.analyse_document",
    max_retries=2,
    default_retry_delay=15,
)
def analyse_document(self, job_id: str, document_id: str, domain: str) -> dict:
    logger.info(f"[Job {job_id}] Starting analysis — domain={domain}")
    try:
        result = _run_analysis(job_id, document_id, domain)
        logger.info(f"[Job {job_id}] Complete — risk={result.get('risk_score')}")
        return result
    except _RETRIABLE_ERRORS as exc:
        logger.warning(f"[Job {job_id}] Retriable error ({type(exc).__name__}): {exc}")
        _mark_failed(job_id, f"Transient error (retrying): {exc}")
        raise self.retry(exc=exc)
    except Exception as exc:
        # Logic / data error — retrying won't help
        logger.error(f"[Job {job_id}] Non-retriable failure: {exc}", exc_info=True)
        _mark_failed(job_id, str(exc))
        raise


def _run_analysis(job_id: str, document_id: str, domain: str) -> dict:
    from app.worker.db import get_sync_db
    from app.models.job import Job, JobStatus
    from app.models.document import Document
    from app.models.clause_result import ClauseResult
    from app.models.obligation import Obligation
    from app.models.anomaly_flag import AnomalyFlag
    from app.services.document_parser import parse_document
    from app.services.clause_detector import load_domain_config
    from app.services.clause_detector_sync import detect_clauses_sync
    from app.services.extractor_sync import extract_clause, build_page_map
    from app.services.risk_scorer_sync import score_clauses
    from app.services.playbook_comparator_sync import compare_clauses
    from app.services.redliner_sync import generate_redlines
    from app.services.obligation_extractor_sync import extract_obligations
    from app.services.anomaly_detector_sync import detect_anomalies
    from app.services.negotiation_intel_sync import build_negotiation_strategy
    import uuid

    with get_sync_db() as db:

        job = db.query(Job).filter(Job.id == job_id).first()
        if not job:
            raise ValueError(f"Job {job_id} not found")
        doc = db.query(Document).filter(Document.id == document_id).first()
        if not doc:
            raise ValueError(f"Document {document_id} not found")

        job.status = JobStatus.processing
        job.started_at = datetime.now(timezone.utc)
        job.current_layer = "parsing"
        job.progress_pct = 5
        db.commit()

        logger.info(f"[Job {job_id}] Parsing: {doc.file_path}")
        parsed = parse_document(doc.file_path)
        logger.info(
            f"[Job {job_id}] Parsed: {parsed.word_count} words, "
            f"{len(parsed.chunks)} chunks"
        )

        config   = load_domain_config(domain)
        model    = job.model_id or config.get("default_model", "qwen2.5:1.5b")
        page_map = parsed.page_map or build_page_map(
            parsed.full_text, parsed.page_count
        )

        def update_progress(pct: int, layer: str):
            job.progress_pct = pct
            job.current_layer = layer
            db.commit()

        # ═══════════════════════════════════════════
        # LAYER 1 — Clause Detection
        # ═══════════════════════════════════════════
        update_progress(8, "L1_detection")
        logger.info(f"[Job {job_id}] L1: clause detection")
        summary = detect_clauses_sync(
            parsed_doc=parsed, domain=domain, model=model,
            job_id=job_id, progress_callback=update_progress,
        )

        # ═══════════════════════════════════════════
        # LAYER 2 — Clause Extraction (parallel)
        # ═══════════════════════════════════════════
        from concurrent.futures import ThreadPoolExecutor, as_completed as _as_completed
        found_clauses = [c for c in summary.clauses if c.found]
        update_progress(72, "L2_extraction")
        logger.info(f"[Job {job_id}] L2: extracting {len(found_clauses)} clauses (parallel)")
        extractions = {}

        def _extract_one(clause):
            return clause.clause_id, extract_clause(
                clause_id=clause.clause_id,
                clause_name=clause.clause_name,
                full_text=parsed.full_text,
                model=model,
                page_map=page_map,
            )

        with ThreadPoolExecutor(max_workers=4) as _pool:
            _futures = {_pool.submit(_extract_one, c): c for c in found_clauses}
            for _i, _f in enumerate(_as_completed(_futures)):
                try:
                    cid, extraction = _f.result()
                    extractions[cid] = extraction
                    logger.info(f"[Job {job_id}] L2 {_i+1}/{len(found_clauses)} {cid}: {extraction['extraction_status']}")
                except Exception as _e:
                    logger.warning(f"[Job {job_id}] L2 extract failed: {_e}")

        successful_extractions = sum(
            1 for e in extractions.values()
            if e.get("extraction_status") == "success"
        )

        # ═══════════════════════════════════════════
        # LAYER 3 — Risk Scoring
        # ═══════════════════════════════════════════
        update_progress(79, "L3_risk_scoring")
        logger.info(f"[Job {job_id}] L3: risk scoring")
        scores, executive_summary = score_clauses(
            clauses=summary.clauses, extractions=extractions,
            domain=domain, model=model, job_id=job_id,
            progress_callback=update_progress,
        )
        scores_by_id = {s["clause_id"]: s for s in scores}

        # ═══════════════════════════════════════════
        # LAYER 4 — Playbook Comparison
        # ═══════════════════════════════════════════
        update_progress(84, "L4_playbook")
        logger.info(f"[Job {job_id}] L4: playbook comparison")
        comparisons, negotiation_summary = compare_clauses(
            clauses=summary.clauses, extractions=extractions,
            domain=domain, model=model, job_id=job_id,
            progress_callback=update_progress,
        )
        comparisons_by_id  = {c["clause_id"]: c for c in comparisons}
        unfavourable_count = sum(
            1 for c in comparisons if c["playbook_verdict"] == "UNFAVOURABLE"
        )
        missing_count = sum(
            1 for c in comparisons if c["playbook_verdict"] == "MISSING"
        )

        # ═══════════════════════════════════════════
        # LAYER 5 — Automated Redlining
        # ═══════════════════════════════════════════
        update_progress(88, "L5_redlining")
        logger.info(f"[Job {job_id}] L5: automated redlining")
        redlines, redline_summary = generate_redlines(
            clauses=summary.clauses, comparisons=comparisons,
            extractions=extractions, domain=domain, model=model,
            job_id=job_id, progress_callback=update_progress,
        )
        redlines_by_id  = {r["clause_id"]: r for r in redlines}
        suggested_count = sum(
            1 for r in redlines if r["redline_status"] == "SUGGESTED"
        )

        # ═══════════════════════════════════════════
        # LAYER 6 — Obligation Extraction
        # ═══════════════════════════════════════════
        update_progress(91, "L6_obligations")
        logger.info(f"[Job {job_id}] L6: obligation extraction")
        obligations_raw = extract_obligations(
            parsed_doc=parsed, model=model,
            job_id=job_id, progress_callback=update_progress,
        )

        # ═══════════════════════════════════════════
        # LAYER 8 — Anomaly Detection
        # ═══════════════════════════════════════════
        update_progress(94, "L8_anomalies")
        logger.info(f"[Job {job_id}] L8: anomaly detection")
        anomaly_results = detect_anomalies(
            clauses=summary.clauses, model=model,
            job_id=job_id, progress_callback=update_progress,
        )
        logger.info(
            f"[Job {job_id}] L8 complete: {len(anomaly_results)} anomalies"
        )

        # ═══════════════════════════════════════════
        # LAYER 9 — Negotiation Intelligence
        # ═══════════════════════════════════════════
        update_progress(96, "L9_negotiation")
        logger.info(f"[Job {job_id}] L9: negotiation strategy")
        strategy_obj, strategy_json = build_negotiation_strategy(
            clauses=summary.clauses,
            comparisons=comparisons,
            anomaly_results=anomaly_results,
            risk_score=summary.risk_score or 0.0,
            model=model,
            job_id=job_id,
            progress_callback=update_progress,
        )
        logger.info(
            f"[Job {job_id}] L9 complete: {strategy_obj.overall_stance} strategy, "
            f"{len(strategy_obj.positions)} positions"
        )

        # ── Persist clause results (L1-L5) ──────────────────
        update_progress(98, "saving")
        for clause in summary.clauses:
            ext  = extractions.get(clause.clause_id, {})
            sc   = scores_by_id.get(clause.clause_id, {})
            comp = comparisons_by_id.get(clause.clause_id, {})
            redl = redlines_by_id.get(clause.clause_id, {})

            db.add(ClauseResult(
                job_id=job.id,
                document_id=doc.id,
                tenant_id=job.tenant_id,
                clause_id=clause.clause_id,
                clause_name=clause.clause_name,
                category=clause.category,
                risk_weight=clause.risk_weight,
                found=clause.found,
                confidence=clause.confidence,
                chunks_checked=clause.chunks_checked,
                chunks_confirmed=clause.chunks_confirmed,
                risk_contribution=clause.risk_contribution,
                raw_response=clause.raw_response,
                extracted_text=ext.get("extracted_text"),
                section_reference=ext.get("section_reference"),
                page_number=ext.get("page_number"),
                char_start=ext.get("char_start"),
                char_end=ext.get("char_end"),
                risk_score=sc.get("risk_score"),
                risk_rationale=sc.get("risk_rationale"),
                exposure_amount=sc.get("exposure_amount"),
                playbook_verdict=comp.get("playbook_verdict"),
                deviation_summary=comp.get("deviation_summary"),
                negotiation_priority=comp.get("negotiation_priority"),
                suggested_text=redl.get("suggested_text"),
                redline_instruction=redl.get("redline_instruction"),
                redline_status=redl.get("redline_status"),
            ))

        # Persist obligations (L6)
        for ob in obligations_raw:
            db.add(Obligation(
                id=uuid.uuid4(),
                job_id=job.id,
                document_id=doc.id,
                tenant_id=job.tenant_id,
                obligation_text=ob["obligation_text"],
                obligation_type=ob["obligation_type"],
                obligated_party=ob["obligated_party"],
                due_date=ob.get("due_date"),
                trigger_condition=ob.get("trigger_condition"),
                severity=ob["severity"],
                is_recurring=ob.get("is_recurring", False),
            ))

        # Persist anomaly flags (L8)
        for anomaly in anomaly_results:
            db.add(AnomalyFlag(
                id=uuid.uuid4(),
                job_id=job.id,
                document_id=doc.id,
                tenant_id=job.tenant_id,
                anomaly_type=anomaly.anomaly_type,
                severity=anomaly.severity,
                title=anomaly.title,
                description=anomaly.description,
                affected_clauses=anomaly.affected_clauses,
                recommendation=anomaly.recommendation,
            ))

        # Finalise job
        job.status = JobStatus.completed
        job.progress_pct = 100
        job.current_layer = None
        job.completed_at = datetime.now(timezone.utc)
        job.risk_score = summary.risk_score
        job.clauses_found = summary.clauses_found
        job.clauses_missing = summary.clauses_missing
        job.obligations_count = len(obligations_raw)
        job.anomalies_count = len(anomaly_results)
        job.executive_summary = executive_summary
        job.negotiation_summary = negotiation_summary
        job.redline_summary = redline_summary
        job.negotiation_strategy = strategy_json
        db.commit()

        return {
            "job_id":                 job_id,
            "status":                 "completed",
            "risk_score":             summary.risk_score,
            "risk_level":             summary.risk_level,
            "clauses_found":          summary.clauses_found,
            "clauses_missing":        summary.clauses_missing,
            "extractions_successful": successful_extractions,
            "unfavourable_count":     unfavourable_count,
            "missing_count":          missing_count,
            "redlines_suggested":     suggested_count,
            "obligations_count":      len(obligations_raw),
            "anomalies_count":        len(anomaly_results),
            "negotiation_stance":     strategy_obj.overall_stance,
            "negotiation_positions":  len(strategy_obj.positions),
        }


def _mark_failed(job_id: str, error: str) -> None:
    try:
        from app.worker.db import get_sync_db
        from app.models.job import Job, JobStatus
        with get_sync_db() as db:
            job = db.query(Job).filter(Job.id == job_id).first()
            if job:
                job.status = JobStatus.failed
                job.error_message = error[:1000]
                job.completed_at = datetime.now(timezone.utc)
                db.commit()
    except Exception as e:
        logger.error(f"Failed to mark job {job_id} failed: {e}")
