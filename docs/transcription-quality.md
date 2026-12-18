# Improving transcription quality

**Status:** investigation, not yet acted on. Opened 2026-08-30.

**The complaint:** local Parakeet output trails the Deepgram profile on the
author's own speech. Working hypothesis is accent — non-native English is
underrepresented in Parakeet's training mix relative to Deepgram's. Plausible,
but unproven, and there are three cheaper explanations sitting in our own
config that have to be ruled out first.

**About the accent, precisely.** It is *mixed* — diverged from a canonical
Indian accent, not squarely inside any labelled accent group. This is not a
footnote; it shapes the whole plan. Public accent corpora are organised by
recognisable accent categories, so an idiolect that sits between them is
poorly served by all of them. The practical consequence: **public data is
useful here for diagnosis and ballast, never as the primary training signal.**
Only the target speaker's own recordings actually describe the target. Everything in §3 and
§4 follows from that.

**Scope — two projects, one boundary.** Model training is a separate
experimental/learning project; it does not live in this repo and its
dependencies never enter tape's. What lands *here* is only: the eval harness,
config changes (§2), and eventually a finished checkpoint. Corollary for
§4 — dataset licensing is not a concern for the experiments, because nothing
ships. It becomes a real question at exactly one moment: **when a fine-tuned
checkpoint is proposed for tape's default profile.** Whatever a model was
trained on follows it across that boundary, so keep a record of what went
into any checkpoint that might make the trip.

This doc is ordered cheapest-first on purpose. Steps 0–2 might close the gap
without training anything.

---

## 0. Measure before you train

Nothing below means anything without evaluation. There are two pieces, and
the cheap one comes first.

### 0a. The free pre-check: Svarah

[Svarah](https://huggingface.co/datasets/ai4bharat/Svarah) (AI4Bharat) is 9.6
hours of Indian-accented English, 117 speakers across 65 districts and 19
states, read and spontaneous, already transcribed. Run Parakeet v2, Parakeet
v3, and Deepgram over it and compare. An hour's work, no labelling.

**Read the result asymmetrically** — this matters, because the accent is
mixed and Svarah samples canonical Indian accents:

- **Parakeet's gap to Deepgram on Svarah is large** → Parakeet is confirmed
  accent-sensitive as a *mechanism*, and the expensive half of this plan is
  worth pursuing. Bonus: a public benchmark to track progress against.
- **Parakeet does fine on Svarah** → this does **not** clear accent as the
  cause. A mixed idiolect can be badly served by a model that handles
  canonical Indian English well. It only means Svarah is the wrong proxy, and
  you fall through to 0b with no information gained.

So Svarah can confirm, but cannot refute. Worth an hour anyway on those
odds — it is the cheapest thing in the document.

### 0b. The gold set (not optional)

Because of the asymmetry above, a personal evaluation set is required
regardless of what Svarah says.

- **30–60 minutes of target-speaker speech, hand-corrected.** Not machine-labeled.
  This is the only thing in the whole plan that can distinguish improvement
  from overfitting, and the only artifact that actually describes the target
  accent.
- **Score with `jiwer`** (WER + CER) against a text-normalized form, so
  punctuation and casing differences don't dominate the number.
- **Hold it out.** It never enters any training set, ever.

### 0c. WER is not the same as readability

Deepgram nova-3 ships punctuation, casing, and inverted text normalization —
dates, currency, phone numbers rendered as `$50` and not `fifty dollars`. A
transcript can *feel* dramatically better while having near-identical WER.

Score two things separately:

1. Raw WER on normalized text — is the acoustic model actually worse?
2. Readability of the formatted output — is it a formatting gap?

If (1) is close and (2) isn't, the fix is a post-processing pass, not a new
acoustic model. **This measurement is the highest-value hour in this
document.** Everything downstream branches on its answer.

---

## 1. What we ship today

`tape/engine/config.py` (`DEFAULT_MODEL`):

```python
DEFAULT_MODEL = "mlx-community/parakeet-tdt-0.6b-v3"
```

`tape/backends/local.py` (`ParakeetBackend.transcribe_file`):

```python
result = self._model.transcribe(wav)   # every keyword arg left at default
```

Which resolves to:

| Setting | Value | Note |
|---|---|---|
| model | `parakeet-tdt-0.6b-v3` | the **multilingual** 25-language model |
| decoding | `Greedy()` | `parakeet_mlx.parakeet` also exports `Beam` |
| `chunk_duration` | `None` | each input wav in one forward pass; normal finalize inputs are ≤30 s spool segments |
| `overlap_duration` | `15.0` | unused while chunking is off |
| dtype | `bfloat16` | not quantized — ~2.3 GB on disk, so quantization is not a suspect |

Both `v2` and `v3` are already in the local HF cache, so the A/B in §2a costs
no download.

---

## 2. Free levers (an afternoon, no GPU)

### 2a. v3 → v2 for English

v3 buys 25 European languages at a measurable English cost:

| Model | Open ASR Leaderboard avg WER |
|---|---|
| `parakeet-tdt-0.6b-v2` (English-only) | **6.05%** |
| `parakeet-tdt-0.6b-v3` (25 languages) | 6.32–6.34% |

~4–5% relative, one config line. If tape is English-only in practice, v3 is
paying multilingual rent we don't use.

**Decision needed:** is multilingual capture a real requirement, or
aspirational? If real, this becomes a per-profile choice rather than a
default change. Note this interacts with the profiles design — "English" and
"multilingual" as two local profiles is the natural shape.

### 2b. Beam search instead of greedy

`parakeet_mlx.parakeet` exports a `Beam` decoding strategy; we use the
default `Greedy()`. Deepgram decodes with beam search plus a language model.
This is plausibly a real share of the gap and costs only latency — which tape
can afford, because transcription is a post-meeting batch step, not live. Of
everything in this doc, this has the best effort-to-payoff ratio.

### 2c. Chunking for long meetings

The normal local finalize path sends individual spool segments, capped by the
Segmenter at 480,000 frames (30 s at 16 kHz), so a 90-minute recording is not
fed to Parakeet as one sequence today. `chunk_duration=None` is still an
untuned default: it would matter if the local backend gains stitched-channel
transcription, and already matters for ad-hoc `tape transcribe` on a long wav.
Those paths should test an explicit `chunk_duration` and overlap before they
are treated as safe for long inputs; otherwise quality and memory use can
degrade with sequence length.

### 2d. Word boosting — not available to us today

The usual fast fix for proper nouns and jargon is contextual biasing at
decode time. **`parakeet-mlx` does not expose this**, so it would mean a
custom decoder hook, moving to NeMo for inference, or handling it in a
post-corrector (§6.7). Flagged here because it's the standard answer to "the
model gets names wrong" and it's worth knowing why we can't just reach for it.

---

## 3. A personal adaptation corpus, with Deepgram as teacher

Transcribe our own recordings with Deepgram, then fine-tune Parakeet on that
output. Textbook speaker adaptation, and tape is unusually well-suited to it.

Given the mixed accent, this is not merely the best lever — it is close to the
*only* one that targets the actual problem. No public corpus contains this
voice.

### Why tape specifically

**We already have channel separation.** Bot-free capture with echo
cancellation gives a `me` channel that is only the local speaker's voice. Most people
building a personal ASR corpus have to diarize first and inherit the
diarization errors. We get a clean single-speaker corpus as a side effect of
a design decision made for entirely different reasons.

**And the `them` channel is the ballast** (see §4c) — real, in-domain,
diverse-speaker audio from the same capture chain, free.

### Privacy: this cuts against local-first

Building the corpus means sending a large archive of past meeting audio to
Deepgram — including meetings recorded under a local-only profile, whose
audio was never meant to leave the machine. That is a deliberate exception to
the project's central promise and **needs an explicit decision, not a
default.** Options: restrict the corpus to meetings already transcribed
through a Deepgram profile; or use a second *local* teacher (Whisper
large-v3, Canary) and keep the whole loop on-device at some quality cost.

Note the retention policy interacts here: `retention_days = 7` means the wavs
for anything older are already gone. Corpus building has to start
accumulating *forward* from a decision date, or retention has to change
first. Worth resolving before anything else in this section.

### Teacher labels are not ground truth

Deepgram will make errors, and correlated ones — the words it mishears on a
given accent are plausibly the same words Parakeet mishears. Train naively
and we bake in the teacher's blind spots.

Mitigations:

- **Two teachers, keep the agreement.** Deepgram + Whisper large-v3 (or
  Canary), normalize both, keep only segments where they agree.
- **Disagreement is the labeling queue.** Segments where teachers differ are
  where the models are uncertain, which is exactly where hand-labeling buys
  the most.
- **Confidence filtering** on the teacher output as a cheaper first pass.
- NVIDIA published the filtering pipeline they used to build Granary at
  million-hour scale (NeMo Speech Data Processor) — read it before
  hand-rolling this. See §4a.

### Data prep

- **Match the target's text conventions.** Parakeet v2/v3 predict punctuation
  and casing natively. Feeding lowercase-unpunctuated transcripts actively
  trains that capability *out*. If Deepgram's formatting differs from
  Parakeet's, pick one deliberately.
- NeMo manifest JSONL: `audio_filepath`, `duration`, `text`.
- Cap `max_duration` around 16s and bucket by duration.

### Volume and method

- **5–20 hours** of single-speaker audio is plenty; 1–2 hours with a low-rank
  adapter already moves the needle.
- **LoRA / NeMo adapters, not a full fine-tune.** With narrow single-speaker
  data, full fine-tuning overfits and degrades general robustness — which we
  would notice the moment anyone else speaks, and this is a *meeting*
  recorder where the other side matters. Low rank is the right call precisely
  because the dataset is narrow.
- Mix 10–30% other-speaker audio back in to blunt catastrophic forgetting
  (§4c covers what that should be).

### Hardware and the round trip

Train on a single consumer GPU (e.g. RTX 3060, 12 GB): workable for adapters on
0.6B with bf16, short utterances, duration bucketing, and `fused_batch_size`
set. Full fine-tuning at 12 GB will fight the TDT joint tensor — it
materializes `[B, T, U, V]` and OOMs unpredictably ([known NeMo
issue](https://github.com/NVIDIA-NeMo/NeMo/issues/15037)).

**The step that will actually cost time:** NeMo trains on Linux and produces
a `.nemo` checkpoint; tape consumes MLX. That conversion is the risky part of
the plan, not the training. Prove the conversion path works on an *unmodified*
checkpoint before training anything — a round-trip of stock v2 through the
converter, scoring identically to the mlx-community build, de-risks the whole
project for an hour's work.

Training entry point:

```bash
python NeMo/examples/asr/speech_to_text_finetune.py \
  --config-path=<dir> --config-name=config.yaml \
  +init_from_pretrained_model="nvidia/parakeet-tdt-0.6b-v2"
```

---

## 4. Open training data: what exists, and what it's actually good for

### 4a. NVIDIA Granary — and why we should not train on it

Granary is the training set for Parakeet v3 and Canary v2, published
alongside the weights: ~1M hours (650k ASR + 350k speech translation), 25
European languages including English, CC-BY-4.0.

**Training on it buys us nothing.** Parakeet has already seen it. Its English
subsets are LibriLight, VoxPopuli, and YouTube-Commons — the exact
distribution the model was fit to. Re-feeding a model its own training data
does not move WER. This is the general trap with open ASR data: the corpora
big enough to matter are the corpora the open models already consumed.

**What is worth taking from Granary is the pipeline, not the audio.** NVIDIA
open-sourced the NeMo Speech Data Processor recipe that turns raw unlabeled
audio into training-grade pseudo-labels, including the filtering heuristics,
validated at million-hour scale. That is precisely the loop §3 needs. Read it
before hand-rolling the filtering.

### 4b. The rest of the landscape

For completeness, and because one entry is more relevant than it looks:

| Dataset | Size | Note |
|---|---|---|
| Granary (NVIDIA) | 1M h | Parakeet v3's own training set — see above |
| Common Voice | ~20k h | **Carries an `accents` metadata field** |
| YODAS | ~500k h | YouTube-scraped, noisy labels |
| People's Speech | 30k h | Large, US-heavy |
| **AMI / ICSI** | ~100 h | **Meeting corpora** — far-field, multi-speaker, spontaneous. The closest public match to what tape actually records. |
| NPTEL2020 (AI4Bharat) | 8,740 h | Indian-accented English lectures, 332 speakers, with native-region metadata. STEM lecture register, monologue. |
| Svarah (AI4Bharat) | 9.6 h | A *benchmark*, not training data — see §0a |

Licensing is deliberately omitted: per the scope note, none of this ships.
It matters only if a checkpoint crosses back into tape.

### 4c. Ballast: what the 10–30% mixback should be

§3 calls for mixing non-target audio into the fine-tune to prevent
catastrophic forgetting. The obvious move — "use accent-matched public data"
— is **wrong here**, and the mixed accent is why: NPTEL and Common
Voice's Indian-English slice would pull the model toward *canonical* Indian
English, which is a different place from where we want it. That is drift
dressed up as regularization.

Better, in order:

1. **The `them` channel of our own meetings.** Real speakers, real
   acoustics, same capture chain, already teacher-labeled by the same
   pipeline. In-domain in every way that matters, and free.
2. **AMI/ICSI**, if more is needed — meeting-domain, and accent-diverse
   rather than accent-directional.
3. **Broad, deliberately mixed public data** as a last resort. The goal of
   ballast is "don't forget everything else," so breadth beats resemblance.

The principle worth remembering: **ballast should be diverse, not similar.**
Similarity is the job of the target data, and we have that covered.

### 4d. What public data cannot do here

A mixed idiolect is, by construction, absent from corpora organised by accent
label. Training on the nearest labelled group moves the model toward an
average speaker of that group, not toward this speaker — and can move it
*away* on the features where the idiolect diverges. 5–20 hours of personal data from
tape beat 8,740 hours of NPTEL for this problem. Public data earns its place
in **evaluation (§0a) and ballast (§4c)**, and nowhere else.

---

## 5. Should we switch models?

Constraints that matter: local, on-device, Apple Silicon, meeting-length
audio, battery.

| Model | Avg WER | Verdict |
|---|---|---|
| Canary-Qwen-2.5B | ~5.63% | Tops the leaderboard. FastConformer + Qwen3-1.7B decoder. 2.5B, ~6.5× slower than Parakeet, no mature MLX path. |
| Granite Speech 4.1 2B (IBM) | ~5.33% | Near the top. Same size/speed objection. |
| Cohere Transcribe | ~5.42% | Strong, newer. |
| Whisper large-v3 | ~7.4% | Worse WER, but by far the easiest to fine-tune (HF Transformers + PEFT). Better accent robustness out of the box. Hallucinates on silence. |
| **Parakeet-TDT-0.6b-v2** | **6.05%** | Where we should be. Nothing close on RTFx. |

**Recommendation: don't switch.** Parakeet was chosen for throughput and
local-first, and nothing in the accuracy column justifies giving up a ~6×
speed advantage in a menu-bar app transcribing hour-long meetings on battery.
The felt gap is more likely decoding config plus accent mismatch than model
capacity, and both are fixable in place.

One genuine alternative if §3 stalls: **Whisper large-v3 fine-tuned on the
personal corpus.** It starts more accent-robust and its adaptation tooling is
far friendlier. It loses badly on speed, so it is a fallback, not a plan.
(AI4Bharat's IndicWhisper is *not* the shortcut it looks like — it is tuned
toward canonical Indian English, which is the drift described in §4c.)

### Audio-LLMs: the trend, and why not yet

Recorded so this doesn't get re-evaluated from scratch each time one ships.

A second family is converging on speech from the language-model side: an
audio encoder feeding an LLM decoder, transcribing and *understanding* in one
pass. Canary-Qwen-2.5B in the table above is already this shape
(FastConformer + Qwen3-1.7B). Thinking Machines' **Inkling** (2026-07,
Apache 2.0) is the same bet at maximum volume: 975B total / 41B active MoE,
plus Inkling-Small at 276B / 12B active, text + image + audio in.

Why it doesn't apply to tape:

- **Scale.** MoE routing keeps *all* experts resident, so the active-param
  figure is not the memory figure. Inkling-Small at 4-bit is still >100 GB.
  Nothing here runs on a Mac. The practical ceiling for this architecture on
  our hardware is ~2.5B, which is Canary-Qwen, not Inkling.
- **The benchmarks measure something else.** Inkling's speech claims are
  VoiceBench (91.4%) and MMAU (77.2%) — spoken instruction-following and
  audio reasoning. **No WER on standard ASR sets appears to be published**,
  which for a model billed as a speech frontier is itself the datapoint.
  Audio-LLMs characteristically trail dedicated ASR on raw WER while beating
  it on understanding. This is exactly the §0c distinction: they optimise
  readability-adjacent qualities, we are chasing WER.

**Why it still matters eventually.** One audio-LLM pass could do
transcription *plus* summarisation *plus* speaker attribution — which is most
of tape's pipeline, including the diarization we currently punt on with
`room:` lines. That is a real architectural fork, not hype. The trigger to
revisit is a ~2-3B audio-LLM with a published competitive WER and an MLX
path. **Canary-Qwen is the one to watch; Inkling is the research preview of
where it goes.**

---

## 6. The ladder

Ordered so each rung builds the instrument the next one needs.

1. **Svarah pre-check** (§0a). One hour, no labelling. Can confirm accent
   sensitivity; cannot refute it.
2. **Build the eval harness.** `jiwer`, the hand-corrected gold set, one
   command that scores any backend or profile. Boring, and it is the entire
   project.
3. **Grid the free knobs.** v2 vs v3 × greedy vs beam × chunk sizes. Produce
   a table. Expect to recover a meaningful share of the gap here.
4. **Error analysis on the target voice.** Align Parakeet vs Deepgram vs
   corrections. Ask *what* breaks: vowels, proper nouns, technical
   vocabulary, fast speech, code-switching? This decides whether the fix is
   acoustic or lexical.
5. **Lexical fixes if step 4 says so** — see §2d for why boosting isn't free
   here.
6. **LoRA fine-tune Whisper-small** on the corpus. Not to ship: the HF+PEFT
   path is forgiving, and it teaches the whole loop (manifests, augmentation,
   overfitting, forgetting) on easy mode before betting on the NeMo one.
   (Thinking Machines' **Tinker** is a friendlier venue for learning the
   mechanics — hosted LoRA, distributed scheduling handled, knobs still
   exposed, worked recipes in its cookbook. But its model list is LLMs, not
   ASR encoders: **it cannot fine-tune Parakeet.** A parallel learning track,
   never a shortcut to step 7.)
7. **NeMo adapters on Parakeet v2.** The one that ships, if steps 1–5 didn't
   already close it.
8. **Optional: an LLM post-corrector** over the N-best. Small local model,
   fixes names and jargon, never touches the acoustic model. Cheap to retune,
   no risk of regressing general speech, and it slots in behind the existing
   `Backend` protocol as a post-processing stage.

Steps 1–5 may well be enough, and they're a day's work.

---

## Open decisions

- [ ] Is multilingual capture a real requirement, or can English (v2) be the
      default? (§2a)
- [ ] Is sending archived local-profile audio to Deepgram acceptable for
      corpus building, or does the teacher have to stay on-device? (§3)
- [ ] Does `retention_days = 7` need to change to accumulate a corpus, and
      from what date? (§3)
- [ ] Should `tape eval` become a real subcommand, or stay a scratch script?
- [ ] If a fine-tuned checkpoint is ever proposed as tape's default, what
      does it need to carry with it — training-data provenance, license,
      reproducibility? (scope note)

## Sources

- [parakeet-tdt-0.6b-v3](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3) ·
  [parakeet-tdt-0.6b-v2](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2)
- [NVIDIA Granary dataset](https://huggingface.co/datasets/nvidia/Granary)
- [NeMo ASR fine-tuning docs](https://docs.nvidia.com/nemo/speech/nightly/asr/fine_tuning.html)
- [Canary-1B-v2 & Parakeet-TDT-0.6B-v3 paper](https://arxiv.org/pdf/2509.14128)
- [Open ASR Leaderboard trends](https://huggingface.co/blog/open-asr-leaderboard)
- [TDT fine-tuning OOM issue](https://github.com/NVIDIA-NeMo/NeMo/issues/15037)
- [Svarah: evaluating English ASR on Indian accents](https://arxiv.org/pdf/2305.15760)
- [NPTEL2020 Indian English speech dataset](https://github.com/AI4Bharat/NPTEL2020-Indian-English-Speech-Dataset)
- [Pseudo-label data selection for ASR domain adaptation](https://arxiv.org/html/2506.03681)
- [DUST: uncertainty-driven self-training](https://arxiv.org/pdf/2011.13439)
- [Inkling (Thinking Machines)](https://thinkingmachines.ai/inkling/) ·
  [Tinker](https://thinkingmachines.ai/tinker/)
