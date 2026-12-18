"""Transcription execution: ad-hoc wavs, per-segment spool, and stitched cloud channels."""

from __future__ import annotations

import os
import tempfile
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import soundfile as sf

from . import spool, stt
from .cache import (
    cache_slug,
    read_cache,
    stitched_fingerprint,
    transcribe_segment_cached,
    write_cache,
)
from .note import MeetingNote, Utterance
from .stt import Backend, BackendManifest


def transcribe_channel(
    backend: Backend,
    wav: Path,
    channel: str,
    offset: float = 0.0,
) -> list[Utterance]:
    return [
        Utterance(
            channel=channel,
            start=offset + seg.start,
            end=offset + seg.end,
            text=seg.text,
            speaker=seg.speaker,
        )
        for seg in backend.transcribe_file(wav)
    ]


def transcribe_meeting(
    backend: Backend,
    channel_wavs: dict[str, Path],
    title: str,
    source: str = "manual",
    profile: str = "local",
    started: datetime | None = None,
) -> MeetingNote:
    utterances: list[Utterance] = []
    duration = 0.0
    for channel, wav in channel_wavs.items():
        utterances.extend(transcribe_channel(backend, wav, channel))
        info = sf.info(wav)
        duration = max(duration, info.frames / info.samplerate)

    started = started or (datetime.now().astimezone() - timedelta(seconds=duration))
    return MeetingNote(
        title=title,
        started=started,
        ended=started + timedelta(seconds=duration),
        utterances=utterances,
        source=source,
        profile=profile,
        stt_model=backend.model_id,
    )


def transcribe_spool(
    backend: Backend,
    manifest: BackendManifest | dict,
    meeting_dir: Path,
    *,
    use_clean: bool = True,
    diagnostics: dict | None = None,
    log: Callable[[str], None] = print,
) -> tuple[list[Utterance], float]:
    """Transcribe every spooled segment: cached, parallel where the backend
    allows, and failure-tolerant — one bad segment becomes a marked gap in
    the transcript, not a lost meeting (a 58-minute recording died to a
    single HTTP 408 on 2026-08-25). use_clean=False forces the raw mic even
    when an earlier run produced echo-cancelled audio."""
    items = list(spool.segments(meeting_dir, raw=not use_clean))
    last_end = 0.0
    for _, offset, wav in items:
        info = sf.info(wav)
        if manifest.get("stitch") and info.samplerate != stt.SAMPLE_RATE:
            raise ValueError(f"{wav.name}: expected {stt.SAMPLE_RATE} Hz, got {info.samplerate}")
        last_end = max(last_end, offset + info.frames / info.samplerate)

    workers = max(1, int(manifest.get("concurrency", 1)))
    diag_lock = threading.Lock()
    if diagnostics is not None:
        diagnostics["mode"] = "stitched" if manifest.get("stitch") else "per-segment"
        diagnostics["cache"] = {channel: "hit" for channel, _, _ in items}
        diagnostics["failures"] = 0
        diagnostics["real_utterances"] = 0

    if manifest.get("stitch"):
        utterances, failures = _transcribe_stitched(
            backend,
            meeting_dir,
            items,
            workers=workers,
            diagnostics=diagnostics,
            diag_lock=diag_lock,
            log=log,
        )
        if diagnostics is not None:
            diagnostics["failures"] = failures
        return utterances, last_end

    if workers == 1:
        utterances, failures = _per_segment(
            backend,
            items,
            diagnostics=diagnostics,
            diag_lock=diag_lock,
            log=log,
        )
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            utterances, failures = _per_segment(
                backend,
                items,
                pool=pool,
                diagnostics=diagnostics,
                diag_lock=diag_lock,
                log=log,
            )

    if failures:
        log(
            f"{failures} of {len(items)} segments not transcribed — "
            "rerun `tape finalize` to retry them (cached segments are free)"
        )
    if diagnostics is not None:
        diagnostics["failures"] = failures
    return utterances, last_end


def _mark_cache_miss(
    diagnostics: dict | None,
    diag_lock: threading.Lock,
    channel: str,
) -> None:
    if diagnostics is None:
        return
    with diag_lock:
        diagnostics["cache"][channel] = "miss"


def _record_real_utterances(
    diagnostics: dict | None,
    diag_lock: threading.Lock,
    count: int,
) -> None:
    if diagnostics is None or count <= 0:
        return
    with diag_lock:
        diagnostics["real_utterances"] = int(diagnostics.get("real_utterances", 0)) + count


def _transcribe_stitched(
    backend: Backend,
    meeting_dir: Path,
    items: list[tuple[str, float, Path]],
    *,
    workers: int = 1,
    diagnostics: dict | None = None,
    diag_lock: threading.Lock | None = None,
    log: Callable[[str], None] = print,
) -> tuple[list[Utterance], int]:
    """One request per channel: concatenate its segments (gaps removed) and
    map returned timestamps back to the meeting clock through the segment
    boundaries. Cached per channel+model in the spool; on failure the channel
    falls back to per-segment transcription (retries + gap markers)."""
    lock = diag_lock or threading.Lock()
    by_channel: dict[str, list[tuple[float, Path]]] = {}
    for channel, offset, wav in items:
        by_channel.setdefault(channel, []).append((offset, wav))

    def one_channel(channel: str, fallback_pool: ThreadPoolExecutor) -> tuple[list[Utterance], int]:
        segments = by_channel[channel]
        source = segments[0][1].parent.name  # me vs me.clean: different audio, different cache
        cache = meeting_dir / f"{source}.stitched.{cache_slug(backend)}.json"
        fingerprint = stitched_fingerprint(segments)
        utterances = read_cache(cache, "utterances", Utterance, fingerprint)
        if utterances is not None:
            _record_real_utterances(diagnostics, lock, len(utterances))
            return utterances, 0
        _mark_cache_miss(diagnostics, lock, channel)

        # Build the stitched wav + boundary map: (stitched_start, stitched_end, meeting_offset)
        chunks, bounds, cursor = [], [], 0.0
        for offset, wav in segments:
            data, rate = sf.read(wav, dtype="float32")
            if rate != stt.SAMPLE_RATE:
                raise ValueError(f"{wav.name}: expected {stt.SAMPLE_RATE} Hz, got {rate}")
            if data.ndim > 1:
                data = data.mean(axis=1)
            length = len(data) / rate
            chunks.append(data)
            bounds.append((cursor, cursor + length, offset))
            cursor += length

        fd, stitched_name = tempfile.mkstemp(
            dir=meeting_dir,
            prefix=f".{channel}.stitched.{os.getpid()}-",
            suffix=".wav",
        )
        os.close(fd)
        stitched = Path(stitched_name)

        def to_meeting(t: float, is_end: bool = False) -> float:
            """Stitched time → meeting clock. A start sitting exactly on a
            seam belongs to the segment that begins there; an end sitting on
            a seam belongs to the segment that finishes there."""
            for start, end, offset in bounds:
                inside = (start < t <= end) if is_end else (start <= t < end)
                if inside:
                    return offset + (t - start)
            if bounds and t >= bounds[-1][1]:
                start, _, offset = bounds[-1]
                return offset + (t - start)
            return (bounds[0][2] + t) if bounds else t

        try:
            sf.write(
                stitched,
                np.concatenate(chunks) if chunks else np.zeros(0, dtype="float32"),
                stt.SAMPLE_RATE,
            )
            result = backend.transcribe_file(stitched)
        except Exception as e:  # noqa: BLE001
            log(f"{channel}: stitched upload failed ({e}); falling back to per-segment")
            return _per_segment(
                backend,
                [(channel, o, w) for o, w in segments],
                pool=fallback_pool,
                diagnostics=diagnostics,
                diag_lock=lock,
                log=log,
            )
        finally:
            stitched.unlink(missing_ok=True)

        utterances = [
            Utterance(
                channel=channel,
                start=to_meeting(s.start),
                end=to_meeting(s.end, is_end=True),
                text=s.text,
                speaker=s.speaker,
            )
            for s in result
        ]
        write_cache(
            cache,
            {"fingerprint": fingerprint, "utterances": [asdict(u) for u in utterances]},
        )
        _record_real_utterances(diagnostics, lock, len(utterances))
        return utterances, 0

    with ThreadPoolExecutor(max_workers=workers) as fallback_pool:
        with ThreadPoolExecutor(max_workers=max(1, len(by_channel))) as channel_pool:
            results = list(
                channel_pool.map(
                    lambda channel: one_channel(channel, fallback_pool),
                    list(by_channel),
                )
            )
    return [u for group, _ in results for u in group], sum(failed for _, failed in results)


def _per_segment(
    backend: Backend,
    items: list[tuple[str, float, Path]],
    *,
    pool: ThreadPoolExecutor | None = None,
    diagnostics: dict | None = None,
    diag_lock: threading.Lock | None = None,
    log: Callable[[str], None] = print,
) -> tuple[list[Utterance], int]:
    lock = diag_lock or threading.Lock()

    def one(item: tuple[str, float, Path]) -> tuple[list[Utterance], int]:
        channel, offset, wav = item
        cache_state: list[str] = []
        try:
            segs = transcribe_segment_cached(backend, wav, cache_state)
        except Exception as e:  # noqa: BLE001 — any backend failure is a gap, not an abort
            _mark_cache_miss(diagnostics, lock, channel)
            log(f"segment {wav.name} failed after retries: {e}")
            return [
                Utterance(
                    channel=channel,
                    start=offset,
                    end=offset,
                    text=f"[{channel} audio not transcribed: {e}]",
                )
            ], 1
        if cache_state == ["miss"]:
            _mark_cache_miss(diagnostics, lock, channel)
        utts = [
            Utterance(
                channel=channel,
                start=offset + s.start,
                end=offset + s.end,
                text=s.text,
                speaker=s.speaker,
            )
            for s in segs
        ]
        _record_real_utterances(diagnostics, lock, len(utts))
        return utts, 0

    if pool is None:
        results = list(map(one, items))
    else:
        results = list(pool.map(one, items))
    return [u for group, _ in results for u in group], sum(failed for _, failed in results)
