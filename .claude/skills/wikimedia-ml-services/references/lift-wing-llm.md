# Lift Wing LLM Endpoints — Session Reference

Captured 2026-08-14; refreshed against Wikitech and the live public API **2026-10-16** (Wikitech
rev 2466734, 2026-10-13). Lift Wing now serves open-weight LLMs (up to ~30B params) on AMD MI300X
GPUs (eqiad `ml-serve` nodes). The **chat** models run on vLLM and, unusually for Wikimedia, expose
an **OpenAI-compatible** interface (`/openai/v1/chat/completions`) rather than the KServe `:predict`
envelope — but not every `llm-*` model does: the task-specific decision model is `:predict`-only
(see `clef-flash-decision-models.md`).

Canonical docs (both were `{{Draft}}` at first capture; the main page is now the primary reference):
- https://wikitech.wikimedia.org/wiki/Machine_Learning/LiftWing/Large_Language_Models
- https://wikitech.wikimedia.org/wiki/Machine_Learning/LiftWing/Large_Language_Models/Wikimania_2026
  — frozen hackathon quickstart (last edited 2026-08-12). **Its capability table is stale:** it
  still lists "Tool / function calling" under *Not available yet* and knows only two models. Follow
  the main page, not this one, for anything current.

## Models

Wikitech groups them in three tiers (rev 2466734): public general-purpose (API + Studio), public
task-specific (API, **not** in Studio), and internal (neither).

### Public — general-purpose (chat route + Studio)
| Model ID | Base | Precision | Context | GPUs | Notes |
|---|---|---|---|---|---|
| `llm-qwen3-14b` | Qwen3-14B-FP8 | FP8 + FP8 KV | 16,384 | 1 | Default general-purpose chat model |
| `llm-qwen36-27b` | Qwen3.6-27B-FP8 | FP8 + FP8 KV | 32,768 | 1 | Still served; text-only (multimodal disabled) |
| `llm-qwen38-27b` | Qwen3.8-27B-FP8 | FP8 + FP8 KV | **262,144** | 1 | Wikitech raised the context length to 262,144 on **2026-11-27** (ISarantopoulos-WMF). The 2026-10-16 measurement (`32,769`-token prompt → `VLLMValidationError … maximum context length is 32768`) described the earlier serving config and is superseded; this skill has not re-probed the larger window |
| `llm-gpt-oss-safeguard-20b` | gpt-oss-safeguard-20b, ~20B MoE | MXFP4 | 16,384 | 2 (TP) | Public safeguard/policy-violation classifier. **Chat route is the live one** (HTTP 200, re-probed 2026-12-19); `:predict` on this model now answers 404 per the LLMInferenceService move (Wikitech rev 2495017, 2026-12-17). Always reasons (harmony format) — set effort with `reasoning_effort` |

### Public — task-specific (API, NOT in Studio)
| Model ID | Type | Precision | Context | GPUs | Notes |
|---|---|---|---|---|---|
| `llm-clef-flash` | Decision model — [clef-flash](https://huggingface.co/Cloudflare/clef-flash) 9B multimodal | BF16 | 16,384 | 1 | **`:predict` only** — no OpenAI route (404), not in Studio. On vLLM since 2026-12-18 (deployment commit `51e556bd6`, model-server image using vLLM 0.32) — the backend moved off HF transformers, so treat the timings below as pre-move. Typed `questions` in, one probability/expected value per question out. Full contract, caps, timings: `clef-flash-decision-models.md` |
| `llm-clef-omni` | Decision model — [clef-omni](https://huggingface.co/Cloudflare/clef-omni), Qwen3-Omni-30B-A3B backbone (MoE ~35B total / ~3B active) | multimodal: text + images, no audio | **65,536** | 1 | **Structured-decisions endpoint only** — `/openai/v1/systemone`; no chat completions, `:predict` 404 (probed 2026-12-19). Served natively by vLLM 0.32. Caps: **≤64 questions per request**, 26 options per `choice`, 10 levels per `score` — above them the server returns 400 before inference. Added by Wikitech rev 2495017 (2026-12-17) |

### Internal (NOT public, NOT in Studio)

| Model ID | Type | Precision | Purpose |
|---|---|---|---|
| `cope-b-a4b` | Zentropi CoPE-B, 26B MoE / ~4B active | bf16 | policy-violation detection |
| `cope-a-9b` | Zentropi CoPE-A, 9B (Gemma-2-9b LoRA) | bf16 | policy-violation (experimental ns) |
| ~~`qwen3-embedding`~~ | Qwen3-Embedding-0.6B | fp16 | **removed from the deployment 2026-12-01** (deployment-charts commit `5081dc61b` "remove qwen3-embedding model"); Wikitech still lists it (stale). Public `:predict` 404 either way — internal models are not publicly routed |
| `jina-embedding` | jina-embeddings-v5-text-nano 0.2B | bf16 | text embeddings (not a chat model) |

## Endpoint

```
POST https://api.wikimedia.org/service/lw/inference/v1/models/{model}/openai/v1/chat/completions
```
Body: `{"model": "...", "messages": [...]}`. Streaming (server-sent events) supported. Only `llm-*` names are routed by the REST gateway. The URL path model and JSON body `model` must match; newly documented model IDs should get a 1-token smoke test before use.

Python (any OpenAI SDK — set `base_url`, `api_key="none"`):
```python
from openai import OpenAI
client = OpenAI(
    base_url="https://api.wikimedia.org/service/lw/inference/v1/models/llm-qwen3-14b/openai/v1",
    api_key="none",
)
resp = client.chat.completions.create(
    model="llm-qwen3-14b",
    messages=[{"role": "user", "content": "Explain vLLM in one sentence."}],
)
```

Note: the LiftWing OpenAPI spec (`/service/lw/specs/openapi.yaml`) now includes the generic LLM chat-completions path, but model availability still comes from Wikitech plus a live smoke test. It does **not** list the decision-model route.

### Which route does this model use?

**The `:predict` route is gone for the LLM chat models** (Wikitech rev 2495017, 2026-12-17:
*"`:predict` is removed for the general-purpose and safeguard LLMs … Since the move to
LLMInferenceService, `llm-qwen3-14b`, `llm-qwen36-27b`, `llm-qwen38-27b` and
`llm-gpt-oss-safeguard-20b` return `404` for `:predict`. Use the OpenAI endpoints."*). Probed
2026-12-19: all four `:predict` calls → 404, chat route → 200/405. This also breaks the old
"does the model exist" probe: **POST `:predict` with `{}` no longer tells you anything about a
chat model.** Use a route-specific test instead (GET a route: 405 = route exists, 404 = absent).

| Model | `/openai/v1/chat/completions` | `/openai/v1/systemone` | KServe `:predict` |
|---|---|---|---|
| `llm-qwen3-14b`, `llm-qwen36-27b`, `llm-qwen38-27b` | ✅ live (200) | ❌ | ❌ 404 since the LLMInferenceService move |
| `llm-gpt-oss-safeguard-20b` | ✅ live (200, re-probed 2026-12-19) | ❌ | ❌ 404 |
| `llm-clef-flash` | ❌ 404 | ❌ (it uses `:predict`) | ✅ the only route — needs a `state` field (400 without) |
| `llm-clef-omni` | ❌ 404 | ✅ the only route | ❌ 404 |

**Images are encoded differently on the two clef models** (measured 2026-12-19): `llm-clef-flash`
takes a bare base64 string, `llm-clef-omni` takes a URL or data URL, and each returns 400 for the
other's form. The field is `images` — `media` is silently ignored (200, text-only answer). Details,
the reason, and the migration risk: `clef-flash-decision-models.md`.

**`systemone` is not a decision-model marker.** It answers for every model on the LLMInferenceService class: an empty POST returns 400 (validation) for the Qwen models and `llm-gpt-oss-safeguard-20b` as well, and a real call on 2026-12-19 returned HTTP 200 with a `structured_decision` from **`llm-qwen3-14b`** too. Only Wikitech's per-model table says which model is *documented* for structured decisions. Probe routes with an empty POST (404 = absent); a GET returning 405 proves nothing, because the gateway 405s every `/openai/v1/*` path on these models.

Internal clients and deployment charts should use the in-cluster KServe endpoint
`https://inference.svc.eqiad.wmnet:30443/v1/models/<model>:predict` with its `Host` header —
**eqiad, not `inference.discovery.wmnet`**, which can resolve to codfw and 404 (Wikitech
§"KServe Predict Endpoint").

### Reasoning controls (documented 2026-12-17, Wikitech rev 2495017)

An earlier note here said thinking controls were undocumented and possibly ignored. They are documented now:

- **Qwen models: thinking is off by default.** Enable it with `"chat_template_kwargs": {"enable_thinking": true}`.
- **`llm-gpt-oss-safeguard-20b` always reasons** (harmony format); control the depth with `reasoning_effort`.
- The reasoning comes back in a **separate `reasoning` field of the message, not in `content`** — do not parse it out of the answer text, and do not assume `content` is empty because `reasoning` is present.

## Batch copies (`llm-batch` namespace)

Some models have a batch copy whose flags are **not** identical to the serving copy. From
`helmfile.d/ml-services/llm-batch/values-ml-serve-eqiad.yaml` (read 2026-12-19): the batch copy
of `llm-qwen38-27b` sets **`--max-model-len 32768`** while the serving copy sets 262,144 — do
not carry the 262,144 figure into a batch job. The `clef-omni` batch copy keeps 65,536.

## Rate limits (policy `LiftWingLLM`, phab T426749)
| Client class | Limit | Who |
|---|---|---|
| Public / anonymous | **100 req/hour** | shared per-client across ALL `llm-*` models; HTTP 429 past it |
| WMCS (Cloud VPS + Toolforge) | effectively unlimited | `x-trusted-request: A` |
| Known client | effectively unlimited | `x-trusted-request: B` |
| Approved bot | effectively unlimited | JWT auth |

LiftWing Studio runs on Cloud VPS, so it rides the unlimited tier (the gateway sees Studio as one WMCS client).

## When you get a 5xx

Wikimedia's [robot policy](https://wikitech.wikimedia.org/wiki/Robot_policy) says, under
*Rules for other resources*: **"Pause crawling for at least 15 minutes if you receive a 5xx
status code."** That section is written for crawlers of other resources, not for the API
rules, so applying it to LiftWing is a conservative reading — do it anyway: pause the worker
for ≥15 minutes instead of retrying immediately. (This replaces the earlier "one retry after a
503" advice in the clef-flash reference.)

## Capabilities vs limitations
| Works today | Not yet |
|---|---|
| OpenAI-compatible chat & text completions | web search / browsing |
| streaming (SSE) | RAG (server-side) — but DIY by stuffing context into prompt |
| up to 32K context (`llm-qwen36-27b`); 262,144 claimed for `llm-qwen38-27b` (Wikitech 2026-11-27, unprobed here) | vision / multimodal |
| tool / function calling for general-purpose public models | |
| multilingual input | |
| horizontal scaling of single-GPU models | multi-GPU (tensor parallel) for public Qwen models |

- `<think>…</think>` may wrap chain-of-thought at the start of a Qwen response — strip it if you only want the final answer.
- Experimental, **no availability SLA**; FP8 quantized → small differences vs full precision; model set / endpoints may change without notice.
- Fixed training cutoff, no live data unless you wire tools → do NOT trust for time-sensitive facts; retrieve current content yourself, include it as context, or run a tool-calling loop.
- Wikitech documents hosted tools (`current_date`, `wikipedia_semantic_search`) and an MCP/tool-calling loop example; the model alone will not fetch current data.

### Tool calling: who runs the tool

The model-server never executes a tool. It returns a structured request and your client runs it,
then sends the result back as a `role: "tool"` message — the standard OpenAI tool-calling loop
(several requests per answer). Wikitech documents two loops: **option 1, client-owned** (supported
today) and **option 2, orchestrator-owned** (planned).

LiftWing also hosts a shared **tool-server** (FastAPI, T436892, live since 2026-09-14) that serves
the same tools over REST (`/v1/tools/<tool-name>`, OpenAPI at `/openapi.json`) and MCP (`/mcp`,
via FastMCP). It is **internal-only** — `tool-server.discovery.wmnet:31443`, not exposed on
`api.wikimedia.org` — so from outside the production network you must supply your own tools.
Source: `src/models/tool_server` in
`wikimedia/machinelearning-liftwing-inference-services` (that repo also ships a runnable
`tool_calling_loop.py` example client).

### Observability

vLLM Prometheus metrics are emitted by every LLM service (T431136). GPU/VRAM and per-service
dashboards: `https://grafana.wikimedia.org/d/dpzzsnh/ml-infra` (WIP; tracked in T429597).

## Benchmarks (llm-qwen36-27b FP8, internal endpoint, single replica, 2026-07-17)
| Concurrency | Req/s | Output tok/s | TTFT p50 (ms) | TTFT p99 (ms) | E2EL p50 (ms) | E2EL p99 (ms) |
|---|---|---|---|---|---|---|
| 1 | 0.37 | 35 | 197 | 435 | 3,614 | 3,650 |
| 8 | 1.90 | 179 | 255 | 1,225 | 5,270 | 6,270 |
| 32 | 3.63 | 349 | 730 | 4,798 | 10,342 | 12,393 |
| 64 | 4.24 | 413 | 3,729 | 9,401 | 18,125 | 19,845 |

- Single stream: ~197 ms to first token, ~35 tok/s, ~3.6 s for a 128-token reply.
- Throughput saturates ~410 output tok/s around concurrency 64; scaling is sub-linear past ~8–16. Add capacity by scaling OUT replicas, not pushing one GPU.

## Data & privacy
- **API:** persists nothing — prompts/responses not logged, not retained, not used for training. Each request is independent (send full context each time).
- **LiftWing Studio:** saves chats to its DB by default (and they can be shared). Use a "temporary chat" to avoid persistence.

## LiftWing Studio internals

Studio is three Docker services on a Cloud VPS instance: **Open WebUI** (front end — chat history,
document uploads, model picker), a **LiteLLM** shim that presents the LiftWing models in OpenAI
format, and an **nginx shim** that strips the `Authorization` header and adds the required
`Api-User-Agent` header. Only `llm-*` general-purpose models appear — internal models and the
decision model are absent, and a "model" added to the Studio config is just a `litellm-config.yaml`
entry. Because it runs on Cloud VPS, Studio rides the unlimited rate-limit tier (the gateway sees
it as one WMCS client), so any per-user limits are Studio's own.

## Word-on-the-street caveats
- WMF publishes **serving-performance benchmarks only, NOT task quality** — validate on your own examples.
- No Wikimedia-specific task benchmarks (summarization, factual QA, multilingual) yet.
- Quality generally stronger for high-resource languages.

## Get help / report issues
- Phabricator tag `machine-learning-team`; IRC `#wikimedia-ml` (Libera); email ml@wikimedia.org.
- Studio source: https://gitlab.wikimedia.org/repos/machine-learning/liftwing-studio
- Related phab: T426749 (rate limits), T431136 (vLLM metrics), T431554/T431851 (benchmarking/load-testing), T421461 (safeguard model pinning).

## Live tests

- **2026-12-19 (routing re-probe after the LLMInferenceService move):** `:predict` with `{}` → **404** for `llm-qwen3-14b`, `llm-qwen36-27b`, `llm-qwen38-27b` and `llm-gpt-oss-safeguard-20b`; `llm-gpt-oss-safeguard-20b/openai/v1/chat/completions` → **200**; `llm-clef-flash:predict` → **400** `Invalid payload format. Must contain a 'state' field.` (alive, still `:predict`-only); `llm-clef-flash` chat → 404; `llm-clef-omni/openai/v1/systemone` GET → **405** (route exists, wrong method), `llm-clef-omni` chat and `:predict` → 404. Deployment values (`helmfile.d/ml-services/llm/values-ml-serve-eqiad.yaml`) carry `--max-model-len`: `llm-qwen3-14b` 16384, `llm-qwen36-27b` 32768, `llm-qwen38-27b` **262144**, `llm-gpt-oss-safeguard-20b` 16384, `llm-clef-omni` 65536 — the 262,144 figure now has a deployment-settings source beside the Wikitech table, still with no long-prompt probe.
- 2026-08-14: `llm-qwen3-14b` answered a simple one-sentence prompt in ~1.1 s, returning clean OpenAI-format JSON (`id`, `choices[].message.content`, `usage` with token counts). No API key was used.
- 2026-10-07: 1-token public API smoke tests: `llm-qwen36-27b` → HTTP 200, `llm-qwen38-27b` → HTTP 200, `llm-gpt-oss-safeguard-20b` → HTTP 404 (`{"detail":"Not Found"}`).
- 2026-10-07 quick 3-prompt comparison (non-streaming, `max_tokens=32`, same prompts): `llm-qwen36-27b` returned 3/3 HTTP 200 with median 0.653 s (range 0.205–0.753 s); `llm-qwen38-27b` returned 3/3 HTTP 200 with median 0.610 s (range 0.244–0.994 s). Both were responsive; no 429/5xx observed.
- 2026-10-07 feature smoke test: both `llm-qwen36-27b` and `llm-qwen38-27b` produced OpenAI-style `tool_calls` with `tool_choice: "auto"`; both returned the same HTTP 400 for named/required `tool_choice` (`tool_choice must be "auto" or "none"; "required" and named functions are not supported`). Both accepted `reasoning_effort: "low"` and `chat_template_kwargs: {"enable_thinking": false}` on a simple arithmetic prompt and returned the same final answer, but Wikitech does not document a public "thinking level" control — only the possibility of `<think>…</think>` tags — so treat thinking controls as unverified/possibly ignored.
- **2026-11-27 (docs-only, not re-probed):** Wikitech raised `llm-qwen38-27b`'s context length from 32,768 to **262,144**. Recorded here from the source table, not from a live long-prompt test — the 2026-10-16 32K ceiling measurement below described the *then-current* serving config and must not be quoted as today's limit.
- 2026-10-16 (refresh for Wikitech rev 2466734): `llm-qwen38-27b` chat 200; a 32,769-token prompt returned HTTP 500 `VLLMValidationError … maximum context length is 32768` → 32K ceiling confirmed for the new model; `llm-clef-flash:predict` 200 in 0.137–0.161 s with typed `answers` and `usage.output_tokens == 0`; `llm-clef-flash` chat route **404** (control `llm-qwen3-14b` 200); `llm-gpt-oss-safeguard-20b` chat route 404 but `:predict` with `{"messages": […]}` **200** in 1.4–2.2 s returning `{"reasoning", "verdict"}`; `llm-qwen38-27b:predict` rejects `messages` (400 `Expected a 'prompt' field (string)`) and accepts `{"prompt": …}` → 200.

## Task benchmark — llm-qwen36-27b (2026-08-18)

Reusable battery: an 8-task harness over live enwiki data with JSON output. The
harness was run ad hoc and is **not shipped** in this repo — the task set below
is the reproducible part (~12 LLM calls for a full pass, `--quick` for a smoke test).

| Task | Latency | Result | Verdict |
|---|---|---|---|
| T1 Wikidata statement extraction (prose→JSON) | 14.1s | Valid JSON, **13 statements**, correct P-IDs (P31/P19/P569/P20/P570/P509/P106/P27/P166), qualifiers handled (P585 on awards) | ✅ Excellent; 1 label slip (P1412 mislabeled) |
| T2 Article quality grading (FA/GA/B/C/Start/Stub), lead-only | 0.25s | B vs GA · B vs FA · Stub vs C — all wrong | ❌ Use dedicated `articlequality` model |
| T3 NPP notability triage | 1.7s | Clean verdict+rationale; judged a real surviving article DELETE | ⚠️ Pre-filter only; needs full context + human review |
| T4 Short description generation | 0.3s | All ≤40 chars, semantically right; often more precise than live ("Landlocked country in South Asia") | ✅ Strong |
| T5 CS1 citation generation | 2.9s | `{{cite journal}}` all fields correct, valid wikitext | ✅ Flawless |
| T6 Talk page summarization | 5.1s | Accurate consensus framing + position counts on real dispute | ✅ Excellent |
| T7 NPOV audit (Trump lead) | 0.4s | "No significant NPOV issues" | ⚠️ Too lenient as sole arbiter; triage only |
| T8 Full-article digest (14K chars in) | 11.4s | Correct facts, clean structured format | ✅ 32K window pays off |

**Recommended uses (benchmark-backed):** prose→Wikidata statements (SDC, infobox data, property suggestions); short-description generation (millions of articles lack them); CS1 citation construction; RfC/noticeboard consensus summarization; cross-wiki gap analysis (two language versions in one 32K prompt → list missing sections/claims).

**Avoid:** article-quality grading (statistical model strictly better); NPOV as final call; live-data tasks without pre-fetching context or a tool-calling loop. Long structured outputs are where latency lives (531 completion tokens ≈ 14s).

**Latency profile:** short tasks 0.2–0.4s; medium (verdict+rationale, citation, talk summary) 1.7–5s; long (14K-char digest) 11s; heavy structured JSON 14s.

## Few-shot short-description generation (2026-08-18)

Method (harness not shipped) — use existing short descriptions from
same-type articles as in-context examples. Type is detected via Wikidata (P106 occupation
for people, P31 instance-of otherwise); same-type examples are pulled from the article's
own enwiki categories (real `prop=description` values, not Wikidata descriptions, so the
model imitates the exact artifact — including its conventions like "YYYY film by Director").
~8 examples fit comfortably in the window.

| Case | Zero-shot (baseline) | Few-shot (8 same-type examples) | Live ground truth |
|---|---|---|---|
| Maribor (city) | "Slovenian city and second-largest urban centre" | **"City in Styria, Slovenia"** | "City in Styria, Slovenia" |
| Lise Meitner (nuclear physicist) | "Austrian-Swedish nuclear physicist" | "Austrian-Swedish nuclear physicist" | "Austrian-Swedish nuclear physicist (1878–1968)" |
| Inception (film) | "2010 American sci-fi film directed by Christopher Nolan" | **"2010 film by Christopher Nolan"** | "2010 film by Christopher Nolan" |

The few-shot prompt consistently converges on the *conventions* of the type (nationality+role
for people, "City/Town in X, Country" for places, "YYYY film by Director" for films) and
matched live descriptions exactly in 2 of 3 cases, while zero-shot drifted to wordy
non-conventional phrasing. Use `temperature=0.3` for a little variety while staying on-pattern.
Variants worth trying: more examples (up to ~16), examples filtered to the same country/year,
and the target article's own categories re-ranked by type-word match.

## Adaptive example-count selection (2026-08-18)

Fixed example counts are wrong: 16 examples from a heterogeneous category *regressed*
Inception ("American" leaked in from 3 of 16 noisy members) while 8 was exact. Homogeneous
categories (Maribor coverage 0.69, DSOTM 0.88) absorb 16 fine. Rule implemented in
`adaptive_select()` — measure **pattern coverage** (share of candidates sharing the dominant
token skeleton, zero extra LLM calls): coverage ≥0.6 → keep 16; 0.4–0.6 → 10; <0.4 → 7, and
score-rank examples by pattern support (penalizing index/list/series/parenthetical entries).

| Article | Coverage | Patterns | Adaptive count | Result |
|---|---|---|---|---|
| Inception (mixed pool) | 0.38 | 5 | → 7 ex | "American" leak fixed |
| Nile (wrong category) | 0.31 | 8 | → 7 ex | semantic (category is root problem) |
| Maribor / Meitner / DSOTM | 0.62–0.88 | 2–3 | → 16 ex | exact preserved |

## Constitutional guidance + examples (2026-08-18) — two-layer design

Architecture: **system-prompt guidance (policy) + few-shot examples (house style)**. The
guidance is distilled from real policy: [Wikipedia:Short description](https://en.wikipedia.org/wiki/Wikipedia:Short_description)
(Content, Format, Inclusion of dates sections) and [Wikidata Help:Description](https://www.wikidata.org/wiki/Help:Description).
Layers:
1. **General rules** — max 40 chars, no leading article, no terminal period, no markup,
   no subjective/time-specific adjectives, avoid duplicating title info.
2. **Date rules** — the John Smith case: common names need dates to disambiguate.
   Deceased: `(birthyear–deathyear)`; living (BLP): `(born year)` only if sourced;
   `(died year)` / `(c. yyyy–yyyy)` variants. **Without this, zero-shot produced
   "American composer and conductor" for John Williams — ambiguous with hundreds of
   same-named people. With guidance: "American composer and conductor (born 1932)" = exact live.**
3. **Type-specific** (keyed by P31/P106 QID) — films "YYYY film by Director", albums
   "YYYY studio album by Artist", cities "City/Town in X, Country", countries
   "Country in [region]", rivers "River in X".

Full regression suite with guidance + adaptive count (all live-compared):

| Article | Result | Live | Verdict |
|---|---|---|---|
| John Williams (conductor) | American composer and conductor (born 1932) | American composer and conductor (born 1932) | ✅ exact — date rule fired |
| Lise Meitner | Austrian-Swedish nuclear physicist (1878–1968) | Austrian-Swedish nuclear physicist (1878–1968) | ✅ exact — date rule fired |
| Inception | 2010 film by Christopher Nolan | 2010 film by Christopher Nolan | ✅ exact — film convention fixed "directed by" |
| Nile | Major river in northeast Africa | Major river in northeast Africa | ✅ exact — "major" rule fired |
| Maribor | City in Styria, Slovenia | City in Styria, Slovenia | ✅ exact |
| Dark Side of the Moon | 1973 studio album by Pink Floyd | 1973 studio album by Pink Floyd | ✅ exact |
| Nepal | Landlocked country in South Asia | Country in South Asia | ⚠️ valid variant (landlocked is arguably more precise) |

6/7 exact, 1 defensible variant. The two signals can conflict (Nepal's "landlocked" came from
guidance over the "Country in South Asia" example majority) — currently the prompt makes
guidance authoritative ("follow examples unless the guidance overrides"), which is the right
default for policy-critical cases like dates/BLP.
