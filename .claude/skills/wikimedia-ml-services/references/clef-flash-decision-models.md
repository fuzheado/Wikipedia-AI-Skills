# Decision models on Lift Wing — `llm-clef-flash` (`:predict` only) and `llm-clef-omni` (`/openai/v1/systemone` only)

The LLM chat route is not the only LLM-shaped service on the platform. Wikitech now
documents a third kind of deployment, *"Public — Task Specific models (public API, not in
Studio)"* (Wikitech `Machine Learning/LiftWing/Large Language Models`, rev 2466734,
2026-10-13), whose first member is a **decision model**: you send a state plus a set of
**typed questions** and get back one probability (or expected value) per question — no free
text to parse.

**The trap this reference exists for:** decision models are *not* OpenAI-compatible. Point an
OpenAI client at `llm-clef-flash` and you get an HTTP 404, not a chat completion.

## Endpoint and contract

```
POST https://api.wikimedia.org/service/lw/inference/v1/models/llm-clef-flash:predict
Content-Type: application/json        # no API key required
```

```json
{
  "model": "llm-clef-flash",
  "state": "any string or JSON value",          // required
  "questions": {
    "face_visible": {"type": "noul",  "instructions": "Is a face clearly visible?"},
    "quality":      {"type": "score", "instructions": "Photo quality",
                     "criteria": ["unusable", "poor", "acceptable", "good", "excellent"]},
    "pose":         {"type": "choice", "instructions": "Framing?",
                     "criteria": {"head_shoulders": "Head and shoulders", "group": "Group"}}
  },
  "images": ["<base64>"]                        // optional, max 4
}
```

Response (`usage.output_tokens` is always `0` — the head scores, it does not generate):

```json
{"model": "llm-clef-flash",
 "answers": {
   "face_visible": {"type": "noul", "noul": 0.6352},
   "quality": {"type": "score", "score": 2.2936, "confidence": 0.5188,
               "legend": {"0": "unusable", "2": "acceptable", "4": "excellent"},
               "probabilities": {"0": 0.0275, "1": 0.08, "2": 0.5188}},
   "pose": {"type": "choice", "choice": "head_shoulders", "confidence": 0.71,
            "probabilities": {"head_shoulders": 0.71, "group": 0.29}}},
 "usage": {"input_tokens": 155, "output_tokens": 0}}
```

Answer fields by type: `noul` → `noul` (probability); `choice` → `choice` + `confidence` +
`probabilities`; `score` → `score` (expected value over the criteria order, echoed in
`legend`) + `confidence` + `probabilities`.

### Route reality check (verified live 2026-10-16)

| Call | Result |
|---|---|
| `…/models/llm-clef-flash:predict` | **HTTP 200**, 0.14–0.16 s warm |
| `…/models/llm-clef-flash/openai/v1/chat/completions` | **HTTP 404** `{"detail":"Not Found"}` |
| same chat route on `llm-qwen3-14b` | HTTP 200 (control) |

`llm-clef-flash` is also absent from `https://api.wikimedia.org/service/lw/specs/openapi.yaml`
and does not appear in LiftWing Studio. Wikitech places it in the public API tier only.

## Image input: the two clef servers are incompatible (measured 2026-12-19)

Sending an image is where the two decision models are **not interchangeable** — and where neither
the Wikitech page nor Phabricator T446314 says anything. Same bytes, two encodings, and each
endpoint refuses the other's:

| | `llm-clef-flash` (Wikimedia's custom model server) | `llm-clef-omni` (native vLLM `/v1/systemone`) |
|---|---|---|
| accepts | **bare base64 string**: `"images": ["iVBORw0KGgo…"]` | **URL or data URL**: `"images": ["data:image/jpeg;base64,iVBORw0KGgo…"]` |
| rejects the other | data URL → `400 Image at index 0 is not valid base64: Only base64 data is allowed` | bare base64 → `400 media: The URL must be either a HTTP, data or file URL.` |

Not "opposite" in any logical sense — omni's contract is the **wider** one (it also takes real
`http(s)` and `file` URLs). The data URL is the same base64 with a `data:<mime>;base64,` prefix: no
change to the bytes, ~22 extra characters.

- **The field must be `images`.** `media` is accepted with HTTP 200 but **silently ignored**: you get
  the text-only answer and `usage.input_tokens` falls back to the no-image baseline (175 vs 1,166 for
  one 640 px JPEG + 7 questions). A silent drop, not an error.
- **A wrong MIME type in the data URL is tolerated** (`image/png` on a JPEG still worked, same token
  count), so vLLM sniffs the bytes rather than trusting the label. Use the honest type anyway.
- **Assert the image arrived.** Because a dropped image is otherwise indistinguishable from a low
  score (a text-only `face_visible` of 0.59–0.93 is not unusual), check `usage.input_tokens`: ~1,166
  with a 640 px photo, ~175 without.

**Why it is this way.** Flash's server (`src/models/decision_models/clef/model.py` in
`machinelearning-liftwing-inference-services`) was written 2026-10-07, before vLLM supported decision
models (vllm-project/vllm#61064 merged 2026-10-12, released in vLLM v0.32.0 on 2026-10-18), against
Cloudflare's *Python* API where `images` are PIL images — its own code says "images are base64 strings
rather than PIL images, because this arrives over HTTP". vLLM's endpoint is the generic one, so it
takes URL-shaped media; its docs list "media URLs or data URLs" for Clef-2, Clef-Flash, Clef-Omni,
Decision 3.0, DiffusionGemma, Kanana-2-v-decide, Liquid d1 and multimodal NextTokenStrategy models
such as Qwen3.5. Cloudflare's own clef-omni API example also sends a data URL.

**Migration risk.** Native Clef-Flash needs vLLM ≥0.33 (LiftWing's image is 0.32, per T446314). When
flash moves to native vLLM its image contract becomes the URL/data-URL one, so a client that posts
bare base64 today — as `wikiportraits-eval` does — will start getting 400s. Branch on the model now.

Limits on the vLLM route (docs + probe): **64 questions per request**, 26 options per `choice`,
10 levels per `score`; 65 questions → `400 questions: at most 64 for this model`.

## Guard rails (verbatim HTTP 400 bodies, re-verified 2026-10-16)

- `{"error":"Invalid payload format. Must contain a 'state' field."}`
- `{"error":"'questions' must be a non-empty mapping of id to question."}` — a JSON **list** is rejected
- `{"error":"33 questions exceeds the maximum of 32."}` — server cap, tighter than the vendor's 64
- `{"error":"5 images exceeds the maximum of 4."}`
- `{"error":"'videos' is not supported by this server."}`
- `{"error":"Image at index 0 is not valid base64: Only base64 data is allowed"}` — remote image URLs are refused
- `{"error":"Question 'a' is a choice and needs 'criteria' as a mapping of at least two options."}`

A web request for "no `state`" can transiently return `503 upstream connect error …` (observed
once, 2026-10-16). Treat it as a payload problem only after the wait below — the deterministic
answer for a missing `state` is the **400** `Invalid payload format. Must contain a 'state'
field.` (re-probed 2026-12-19).

**On any 5xx, pause for at least 15 minutes** — Wikimedia's
[robot policy](https://wikitech.wikimedia.org/wiki/Robot_policy), *Rules for other resources*:
"Pause crawling for at least 15 minutes if you receive a 5xx status code." That section is
addressed to crawlers of other resources rather than to the API rules, so applying it here is a
conservative reading; it supersedes the earlier "retry once after a 503" advice in this file.

## Measured behaviour

- **Fast and deterministic.** Warm text calls 0.137–0.161 s; two identical replicates returned
  byte-identical JSON (2026-10-16). Earlier image runs: 0.387–0.413 s warm, n=3 identical.
- **First call at a new input shape is slow:** 2.7–7.2 s (a one-off compile in the serving pod),
  then fast — image batching should warm up per shape.
- **The question set changes the numbers.** The head scores all questions jointly, so the same
  input scored with 2 questions gave `face_visible` 0.6352 vs 0.6105 with 1 question
  (2026-10-16); an earlier 2-vs-5-question comparison gave 0.923 vs 0.9274 (2026-10-12).
  **Only compare runs that used an identical schema**, and version the schema with your results.
- **Images are downscaled to 640 px wide server-side** before the encoder, and capped at 8 MiB
  base64 per image — sending larger files costs upload bandwidth for no gain. Source: the
  serving code sets `DEFAULT_MAX_IMAGE_WIDTH = 640` (downscale-only, LANCZOS; the
  `MAX_IMAGE_WIDTH` env var can override it) — <!-- doc-vs-script: allow (LiftWing serving env var, not read by this skill's scripts) -->
  [`clef/model.py`](https://github.com/wikimedia/machinelearning-liftwing-inference-services/blob/main/src/models/decision_models/clef/model.py).
  Confirmed against the live service 2026-12-15: `usage.input_tokens` rises with width
  (320→215, 480→295, 600→373) then plateaus at **405** for every width from 630 up to 4000
  (630 / 640 / 700 / 800 / 960 / 1280 / 1600 / 2400 / 4000 all 405) — the server is resizing;
  the vision tiling quantizes the exact threshold, so the 640 comes from the source, not the tokens.
- **Token cost is set by aspect ratio, not file size:** every 3:2 file billed 905 input tokens
  whether the original was 5472×3648 or 12000×8000; every 2:3 file 1245 (2026-10-12).
- **Rate limiting on `:predict` is real, and `Retry-After` is authoritative.** There is no
  `x-wmf-ratelimit-class` header (the chat route sends `unauthed-bot`), but an exhausted budget
  answers **HTTP 429** with `x-envoy-ratelimited: true` and a `retry-after` in **seconds**. Observed
  values: **1347** (2026-11-02) and **~800** (2026-10-20, after ~200 calls in ~80 min). Treat it as a
  budget reset, not a transient hiccup.

### Observed rate-limit behaviour (2026-10-20, 2026-11-02)

| observation | value |
|---|---|
| 429 after ~200 calls in ~80 min | `retry-after: ~800` s |
| 429 on the first call of a session, budget already spent by earlier runs | `retry-after: 1347` s |
| headers present on 429 | `x-envoy-ratelimited: true`, `retry-after`, `x-client-ip`, `x-request-id` |
| body | `You are making too many requests to the API … contact bot-traffic@wikimedia.org` |

Both observations came from shared egress IPs on modest runs (~200 and 1 call respectively), so the
budget is per-IP and can be spent by anything else behind the same address. Planning figure:
**~2.5 calls/min sustained**. Size a job against that before promising a runtime — 122,000 calls
(one deployment's 2,000 hours of video at 50 calls per hour) is weeks of wall clock, not hours.

**The trap this cost us.** A client that honoured `Retry-After` but capped it at 1200 s retried
**147 s early** on the 1347 s header and re-entered the wall; the retry looked like intermittent
flakiness, and the cap converted a correct wait into a guaranteed failure. If a runaway ceiling is
needed, **refuse the call and report the wait** — never shorten it silently.

## Why it looks like this (serving internals)

**Backend changed on 2026-12-18: now vLLM, no longer Hugging Face `transformers`.**
Deployment-charts commit `51e556bd6` — "ml-services: update llm-clef-flash isvc to model-server
that uses vLLM 0.32" — so the 640 px image cap, the timings (0.14–0.16 s warm) and the
question/image caps above were all measured on the **pre-move** backend and should be re-checked
before being quoted as current. The values file still describes the split as "vLLM runs the Qwen
backbone; the clef joint schema head runs in torch."

What has **not** changed: it is still `:predict`-only (no OpenAI route — chat still 404 on
2026-12-19), still the 16,384-token truncation via `encode_record`, and it still refuses a
`state` longer than 60,000 characters. Wikitech's old wording ("At the moment is using HF
backend (no vllm) … Only supports `:predict` endpoint for now") is superseded. Deployment trail:
Phabricator T440223 (2026-10-07 / 2026-10-09), commit `51e556bd6` (2026-12-18).

**Sibling model: `llm-clef-omni`** (Wikitech rev 2495017, 2026-12-17) — a second public
decision model, 65,536-token context, text + images, served natively by vLLM 0.32, and reachable
**only** on `POST …/models/llm-clef-omni/openai/v1/systemone` (fields `model`, `state`,
`questions`). No chat completions, and `:predict` → 404 (probed 2026-12-19). Caps: at most 64
questions per request, 26 options per `choice`, 10 levels per `score`; above them the server
returns 400 before inference.
Note that `systemone` is generic to the LLMInferenceService class, not exclusive to this model: a real call on 2026-12-19 returned a `structured_decision` from `llm-qwen3-14b` too. Use the route, and verify the answer semantics on your own data.

## Using decision models well

- Right for **fixed-schema batch classification** where you want numbers and confidence, not
  prose (image triage, policy/quality bucketing, candidate screening). Wrong for anything needing
  explanation, free text, or follow-up turns — use the chat models for that, and read their output
  as a draft.
- Keep the schema **stable and versioned**; store it alongside the answers, because the
  probabilities are only meaningful relative to it.
- Treat a single score as **evidence, not a verdict**: calibrate any threshold on your own
  examples before automating an action.
- Batch politely: no published rate-limit tier for this route, and the shared platform has no SLA.

## Known unknowns

- The exact window the 429 budget resets on, and whether `:predict` shares the anonymous
  100 req/hour budget with the chat route. Observed waits (~800 s, 1347 s) are consistent with an
  hourly per-IP budget but do not prove it.
- No published task-quality numbers for this model (vendor Decision Index covers text/structured
  usage only) — validate on your own examples.
- Whether more task-specific models will follow this pattern; check the Wikitech "Public — Task
  Specific models" table before assuming the chat route is the only public LLM surface.

See also: `lift-wing-llm.md` for the chat models, rate-limit tiers, and serving benchmarks.
