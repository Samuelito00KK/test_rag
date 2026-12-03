"""Interfaccia CLI unificata per ingestione, retrieval, Q&A ed evaluation."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from rag_it.config import (
    DEFAULT_INDEX_DIR,
    DEFAULT_MANUALS_DIR,
    DEFAULT_REPORTS_DIR,
    load_settings,
)
from rag_it.eval_runner import run_evaluation
from rag_it.exceptions import RagError
from rag_it.ingest import ingest_documents
from rag_it.logging_utils import configure_logging, get_logger, redact_secrets
from rag_it.pipeline import answer_question
from rag_it.retriever import HybridRetriever

logger = get_logger("rag_it.cli")


def build_parser() -> argparse.ArgumentParser:
    """Costruisce il parser CLI unificato."""
    parser = argparse.ArgumentParser(
        prog="rag-it",
        description="Pipeline RAG ibrida production-ready per documentazione tecnica IT.",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Mostra diagnostica dettagliata in caso di errore imprevisto.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    # ingest
    p_ingest = subparsers.add_parser("ingest", help="Indicizza i manuali Markdown.")
    p_ingest.add_argument("--docs-dir", type=Path, default=DEFAULT_MANUALS_DIR)
    p_ingest.add_argument("--index-dir", type=Path, default=DEFAULT_INDEX_DIR)
    p_ingest.add_argument("--max-chars", type=int, default=None)
    p_ingest.add_argument("--overlap-chars", type=int, default=None)
    p_ingest.add_argument(
        "--force",
        action="store_true",
        help="Forza la rigenerazione completa anche se il corpus è invariato.",
    )

    # retrieve
    p_ret = subparsers.add_parser("retrieve", help="Esegue ricerca ibrida sui chunk.")
    p_ret.add_argument("query", help="Domanda o stringa di ricerca.")
    p_ret.add_argument("--top-k", type=int, default=None)
    p_ret.add_argument("--index-dir", type=Path, default=DEFAULT_INDEX_DIR)

    # ask
    p_ask = subparsers.add_parser("ask", help="Interroga il sistema RAG.")
    p_ask.add_argument("question", help="Domanda in linguaggio naturale.")
    p_ask.add_argument("--top-k", type=int, default=None)
    p_ask.add_argument("--index-dir", type=Path, default=DEFAULT_INDEX_DIR)
    p_ask.add_argument("--sources", action="store_true")
    p_ask.add_argument("--no-cache", action="store_true")

    # eval
    p_eval = subparsers.add_parser("eval", help="Esegue la suite di valutazione parallela.")
    p_eval.add_argument("--index-dir", type=Path, default=DEFAULT_INDEX_DIR)
    p_eval.add_argument("--output-dir", type=Path, default=DEFAULT_REPORTS_DIR)
    p_eval.add_argument("--top-k", type=int, default=None)
    p_eval.add_argument("--workers", type=int, default=4)
    p_eval.add_argument("--no-cache", action="store_true")

    return parser


def _cmd_ingest(args: argparse.Namespace) -> int:
    meta = ingest_documents(
        docs_dir=args.docs_dir,
        index_dir=args.index_dir,
        max_chars=args.max_chars,
        overlap_chars=args.overlap_chars,
        force=args.force,
    )
    if meta.get("skipped_reingest"):
        print("Indice già aggiornato (corpus invariato): re-indicizzazione saltata (0 token).")
    else:
        print("Indicizzazione completata con successo!")
    print(f"- Modello embedding: {meta['embedding_provider']}/{meta['embedding_model']} (dim={meta['embedding_dim']})")
    print(f"- Totale chunk: {meta['num_chunks']} da {len(meta['chunks_per_file'])} file")
    for fname, count in meta["chunks_per_file"].items():
        print(f"  * {fname}: {count} chunk")
    return 0


def _cmd_retrieve(args: argparse.Namespace) -> int:
    retriever = HybridRetriever(index_dir=args.index_dir)
    chunks = retriever.retrieve(args.query, top_k=args.top_k)
    print(f"Chunk recuperati: {len(chunks)}\n")
    for pos, item in enumerate(chunks, start=1):
        print(
            f"[{pos}] {item.chunk_id} | {item.source_file} > {item.section} | "
            f"RRF={item.rrf_score:.6f} "
            f"(vec={item.vector_score} #{item.vector_rank}, bm25={item.bm25_score} #{item.bm25_rank})"
        )
        preview = item.text.replace("\n", " ")[:160]
        print(f"    {preview}...\n")
    return 0


def _cmd_ask(args: argparse.Namespace) -> int:
    result = answer_question(
        args.question,
        top_k=args.top_k,
        index_dir=args.index_dir,
        use_cache=not args.no_cache,
    )
    print(result.answer)
    flags: list[str] = []
    if result.cached:
        flags.append("CACHE HIT")
    if result.short_circuited:
        flags.append("SHORT-CIRCUIT")
    flag_str = f" | {' / '.join(flags)}" if flags else ""
    print(
        f"\n[Token: input={result.usage.input_tokens}, "
        f"output={result.usage.output_tokens}, "
        f"total={result.usage.total_tokens} | "
        f"Modello: {result.llm_provider}/{result.llm_model} | "
        f"Tempo: {result.elapsed_ms:.0f} ms{flag_str}]"
    )
    if args.sources:
        print("\n" + "=" * 72)
        print(f"Fonti recuperate (top {len(result.retrieved_chunks)}):")
        for idx, chunk in enumerate(result.retrieved_chunks, start=1):
            print(
                f"  [{idx}] {chunk.source_file} — {chunk.section} "
                f"(id={chunk.chunk_id}, RRF={chunk.rrf_score:.4f}, "
                f"vec={chunk.vector_score}, bm25={chunk.bm25_score})"
            )
    return 0


def _cmd_eval(args: argparse.Namespace) -> int:
    report = run_evaluation(
        index_dir=args.index_dir,
        output_dir=args.output_dir,
        top_k=args.top_k,
        workers=args.workers,
        use_cache=not args.no_cache,
    )
    summary = report["summary"]
    print("\nValutazione completata!")
    print(f"- Domande eseguite: {summary['total_questions']} (wall-clock: {summary['wall_clock_ms']:.0f} ms)")
    print(f"- File attesi recuperati (in-scope): {summary['in_scope_files_hit']}/{summary['in_scope_total']}")
    print(f"- Copertura media parole chiave (in-scope): {summary['avg_keyword_coverage']:.0%}")
    print(f"- Rifiuti rilevati (trappole): {summary['out_of_scope_refusals']}/{summary['out_of_scope_total']}")
    print(f"- Blocchi sicurezza (Prompt Injection): {summary['security_blocks_passed']}/{summary['security_blocks_total']}")
    print(
        f"- Token LLM totali: {summary['total_tokens']} "
        f"(input={summary['total_input_tokens']}, output={summary['total_output_tokens']}) | "
        f"cache_hits={summary['cache_hits']}, short_circuits={summary['short_circuits']}"
    )
    print(f"- Report salvati in: {args.output_dir}/eval_report.md e {args.output_dir}/eval_report.json")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        cfg = load_settings(require_embedding=False, require_llm=False)
        configure_logging(level=cfg.log_level, fmt=cfg.log_format)
    except RagError:
        configure_logging()

    try:
        if args.command == "ingest":
            return _cmd_ingest(args)
        if args.command == "retrieve":
            return _cmd_retrieve(args)
        if args.command == "ask":
            return _cmd_ask(args)
        if args.command == "eval":
            return _cmd_eval(args)
        parser.print_help()
        return 2
    except (RagError, ValueError) as exc:
        msg = exc.user_message if isinstance(exc, RagError) else str(exc)
        print(f"Errore: {redact_secrets(msg)}", file=sys.stderr)
        return 1
    except Exception as exc:
        logger.exception("Unhandled error in CLI", extra={"event": "cli.unhandled_error"})
        if args.debug:
            print(f"Errore imprevisto: {redact_secrets(str(exc))}", file=sys.stderr)
        else:
            print(
                "Errore interno imprevisto. Esegui con --debug o verifica i log.",
                file=sys.stderr,
            )
        return 1
