# Setting up dictation

The code is in `.plans/VOICE_SPEC.md` (X4a, X4b) and `AI_PROVIDERS_SPEC.md` 4e. The assistant composer can
turn a short recording into text. In this release the platform has **no** speech-to-text account:
dictation works only through a workspace's own OpenAI or OpenAI-compatible provider. Audio is sent to
that provider and kept by nobody else: script.sh stores neither the recording nor the text, and writes
neither to a log.

## Per workspace (an admin does this once)

1. **Settings -> AI -> Providers**: add an `openai` provider (or `openai_compatible` with a server that
   offers `POST {base_url}/audio/transcriptions`, such as a Whisper server).
2. Assign the **Dictation** (`transcribe`) purpose: `PUT /api/v1/workspaces/{id}/ai/assignments/transcribe
   {provider_id, model, usd_per_minute}`. A model such as `gpt-4o-mini-transcribe` is a placeholder; use
   what the provider offers. `usd_per_minute` is the workspace's own measure of what the provider
   charges per audio minute (OpenAI bills some transcription models in tokens; enter the equivalent).
   Saving sends one second of silence to the provider, which costs a fraction of a cent and is recorded
   as a `test` usage row.
3. With a **budget** set, the assignment needs `usd_per_minute`; without it a call is `402
   ai_cost_unknown`.

Each dictation reserves `ceil(length in seconds) x usd_per_minute / 60` before the provider sees a byte,
where the length is **measured by the server** from the audio, never taken from the client.

## Settings (environment, `api` service only)

| Variable | Default | |
|---|---|---|
| `ASSISTANT_DICTATION` | `true` | the kill switch: `false` answers `503 transcription_unavailable` and hides the microphone without touching any assignment |
| `PLATFORM_TRANSCRIBE_PROVIDER` | `disabled` | `fake` answers an offline sentence naming the length, for local runs and tests; `openrouter` transcribes for everyone through `GENERATION_BASE_URL` (only when its host is `openrouter.ai`) with the generation key, billed to the free daily allowance |
| `PLATFORM_TRANSCRIBE_MODEL` | `elevenlabs/scribe-v2` | the OpenRouter model for `openrouter`. ElevenLabs Scribe v2 keeps mixed Russian and English ("установи утилиту ripgrep") where Whisper large-v3 forces one language; `openai/whisper-large-v3`, `openai/gpt-4o-transcribe` and `openai/gpt-4o-mini-transcribe` also answer. None is in OpenRouter's `/models` list, so a model is verified by calling `POST /audio/transcriptions`. Scribe tags non-speech sounds as `[tone]`; such bracketed tags are removed from the transcript |
| `PLATFORM_TRANSCRIBE_USD_PER_MINUTE` | `0.005` | what one audio minute costs the allowance; OpenRouter's own report (`usage.cost`, about $0.0037 a minute for Scribe v2 and $0.00045 for Whisper in November 2026) is billed instead when it is larger, and `usage.seconds` when it is longer |
| `ASSISTANT_DICTATIONS_PER_MINUTE` | `6` | per person |
| `DICTATION_CONCURRENCY` | `2` | dictations held per API process; each may hold 30 MiB, so raising it means redoing the memory sum against `mem_limit: 768m` (2 slots x 2 processes = 120 MiB beside two 64 MiB blob caches) |
| `DICTATION_UPLOAD_SECONDS` | `30` | the recording must finish uploading within this, else `408` |
| `DICTATION_PROVIDER_TIMEOUT_SECONDS` | `45` | the provider call; the browser's 90 s deadline is derived from it |

## Limits

WebM/Opus without lacing (what `MediaRecorder` produces in current Chrome and Firefox), at most 10 MiB
and 2 minutes, at least half a second. MP4/AAC (Safari) is a later release.

## Checking it locally

`PLATFORM_TRANSCRIBE_PROVIDER=fake` in `.env`, restart `api`, then
`curl -H "Authorization: Bearer <access token>" -F 'audio=@clip.webm;type=audio/webm'
"http://localhost:8000/api/v1/assistant/transcribe?workspace_id=<id>"`.

## Rolling back

Without a deploy: `ASSISTANT_DICTATION=false` and restart `api`. To roll the image back, first delete
`transcribe` rows from `ai_assignments` and `ai_reservations` (the previous image cannot read them); see
`AI_PROVIDERS_SPEC.md` AP41.
